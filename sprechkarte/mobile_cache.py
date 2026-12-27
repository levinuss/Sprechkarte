"""Rolling MP3 audio cache backend for Sprechkarte Mobile / AnkiMobile.

Generates speed-1.0, 48 kbps mono MP3 clips using Pocket TTS (Jürgen) and FFmpeg,
stores them under strictly owned content-addressed filenames in an Anki media
directory, and atomically publishes a UTF-8 `_sprechkarte_index.js` manifest
for the card template player without depending on Anki objects or triggering sync.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import threading
import time
from typing import Any

if __package__:
    from .mobile_export import (
        cache_voice,
        DEFAULT_LANG,
        DEFAULT_VOICE,
        ExportCancelled,
        PocketSynthesizer,
        _check_cancel,
        _combine_wavs,
        _encode_mp3,
    )
else:
    from mobile_export import (
        cache_voice,
        DEFAULT_LANG,
        DEFAULT_VOICE,
        ExportCancelled,
        PocketSynthesizer,
        _check_cancel,
        _combine_wavs,
        _encode_mp3,
    )

INDEX_FILENAME = "_sprechkarte_index.js"
INDEX_PREFIX = "window.SprechkarteIndex="
INDEX_VERSION = 1
MAX_INDEX_BYTES = 16 * 1024 * 1024  # Refuse untrusted/oversized index files (> 16 MiB)
MAX_CARD_KEY_LEN = 512

# Strictly owned cache clip naming:
# - Leading underscore protects clips from Anki's "Check Media" unused-file cleanup.
# - Dedicated `_sprechkarte_c_` prefix + 24 lowercase hex chars + `.mp3` isolates
#   this rolling cache from user media, other add-ons, player assets, and mobile_export `skm_*.mp3`.
CLIP_PREFIX = "_sprechkarte_c_"
CLIP_HEX_LEN = 24
CLIP_NAME_RE = re.compile(r"^_sprechkarte_c_[0-9a-f]{24}\.mp3$")
TEMP_STAGE_PREFIX = "_sprechkarte_c_tmp_"

CACHE_BAKED_SPEED = 1.0
CACHE_BITRATE_KBPS = 48


def is_owned_clip_filename(name: Any) -> bool:
    """Return True iff `name` is strictly a flat basename owned by this cache."""
    return isinstance(name, str) and bool(CLIP_NAME_RE.fullmatch(name))


def clip_filename(lines: Sequence[str], voice: str = DEFAULT_VOICE) -> str:
    """Compute a deterministic, content-addressed owned MP3 filename (speed 1.0, 48 kbps)."""
    payload = json.dumps(
        ["skc-v1", DEFAULT_LANG, voice, CACHE_BAKED_SPEED, CACHE_BITRATE_KBPS, list(lines)],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:CLIP_HEX_LEN]
    return f"{CLIP_PREFIX}{digest}.mp3"


@dataclass(frozen=True)
class _CardEntry:
    q: str | None
    a: str | None
    parts: tuple[str | None, ...]
    steps: tuple[str | None, ...]

    def referenced_clips(self) -> tuple[str, ...]:
        seen: dict[str, None] = {}
        for fn in (self.q, self.a, *self.parts, *self.steps):
            if fn is not None:
                seen[fn] = None
        return tuple(seen.keys())

    def to_index_dict(self) -> dict[str, Any]:
        return {
            "q": self.q,
            "a": self.a,
            "parts": list(self.parts),
            "steps": list(self.steps),
        }


@dataclass(frozen=True)
class _PlannedCard:
    key: str
    q: str | None
    a: str | None
    parts: tuple[str | None, ...]
    steps: tuple[str | None, ...]

    def unique_clips(self) -> tuple[str, ...]:
        seen: dict[str, None] = {}
        for fn in (self.q, self.a, *self.parts, *self.steps):
            if fn is not None:
                seen[fn] = None
        return tuple(seen.keys())

    def resolve(self, empty_clips: set[str]) -> _CardEntry:
        def _keep(fn: str | None) -> str | None:
            return None if (fn is None or fn in empty_clips) else fn

        return _CardEntry(
            q=_keep(self.q),
            a=_keep(self.a),
            parts=tuple(_keep(fn) for fn in self.parts),
            steps=tuple(_keep(fn) for fn in self.steps),
        )


@dataclass
class _LoadedIndex:
    had_usable_index: bool
    cards: dict[str, _CardEntry]
    seen_at: dict[str, int]
    referenced_clips: set[str]


def _clean_lines(raw: Any) -> tuple[str, ...]:
    """Normalize a single clip's sentence list (must be None, list, or tuple of str)."""
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise TypeError(f"Expected list/tuple of sentences or None, got {type(raw).__name__}")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise TypeError(f"Expected sentence str, got {type(item).__name__}")
        text = item.strip()
        # Match pocket_worker.py: lines without alphanumerics always produce "empty".
        if text and any(ch.isalnum() for ch in text):
            out.append(text)
    return tuple(out)


def _clean_list_of_lines(raw: Any) -> list[tuple[str, ...]]:
    """Normalize `parts` or `steps` (list of sentence lists), preserving slot indices."""
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise TypeError(f"Expected list/tuple of sentence lists or None, got {type(raw).__name__}")
    return [_clean_lines(group) for group in raw]


def _valid_owned_clip_size(media_dir: Path, name: Any) -> int | None:
    """Return file size if `name` is an owned non-symlink non-empty regular file in `media_dir`."""
    if not is_owned_clip_filename(name):
        return None
    target = media_dir / name
    if target.parent != media_dir:
        return None
    try:
        st = os.lstat(target)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
        return None
    return int(st.st_size)


def _safe_delete_owned_clip(media_dir: Path, name: Any) -> bool:
    """Strictly delete ONLY a verified owned non-symlink regular MP3 file inside `media_dir`."""
    if not is_owned_clip_filename(name):
        return False
    target = media_dir / name
    if target.parent != media_dir:
        return False
    try:
        st = os.lstat(target)
        if not stat.S_ISREG(st.st_mode):
            return False
        target.unlink()
        return True
    except OSError:
        return False


def _parse_timestamp(raw: Any, *, now: int) -> int | None:
    """Parse an untrusted timestamp safely, rejecting bool/NaN/Inf/negative and clamping future."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    if not math.isfinite(raw) or raw < 0:
        return None
    return min(int(raw), now)


def _load_existing_index(media_dir: Path, *, now: int) -> _LoadedIndex:
    """Defensively parse an existing `_sprechkarte_index.js` without trusting its contents."""
    empty = _LoadedIndex(had_usable_index=False, cards={}, seen_at={}, referenced_clips=set())
    index_path = media_dir / INDEX_FILENAME
    try:
        if index_path.is_symlink() or not index_path.is_file():
            return empty
        st = index_path.stat()
        if st.st_size <= 0 or st.st_size > MAX_INDEX_BYTES:
            return empty
        raw_text = index_path.read_bytes().decode("utf-8", errors="strict")
    except (OSError, UnicodeDecodeError):
        return empty

    text = raw_text.lstrip("\ufeff").strip()
    if not text.startswith("window.SprechkarteIndex"):
        return empty
    rest = text[len("window.SprechkarteIndex"):].lstrip()
    if not rest.startswith("="):
        return empty
    json_part = rest[1:].strip()
    if json_part.endswith(";"):
        json_part = json_part[:-1].strip()
    if not json_part.startswith("{"):
        return empty

    try:
        data = json.loads(json_part)
    except (ValueError, RecursionError):
        return empty

    if not isinstance(data, dict):
        return empty
    ver = data.get("version")
    if isinstance(ver, bool) or ver != INDEX_VERSION:
        return empty
    raw_cards = data.get("cards")
    if not isinstance(raw_cards, dict):
        return empty

    fallback_ts = _parse_timestamp(st.st_mtime, now=now)
    if fallback_ts is None:
        fallback_ts = now

    raw_meta = data.get("meta")
    meta_updated: int | None = None
    meta_cards: dict[str, Any] = {}
    if isinstance(raw_meta, dict):
        meta_updated = _parse_timestamp(raw_meta.get("updatedAt"), now=now)
        if isinstance(raw_meta.get("cards"), dict):
            meta_cards = raw_meta["cards"]

    default_seen = meta_updated if meta_updated is not None else fallback_ts

    def _validate_clip(val: Any) -> str | None:
        if _valid_owned_clip_size(media_dir, val) is not None:
            return str(val)
        return None

    def _validate_clip_list(val: Any) -> tuple[str | None, ...]:
        if not isinstance(val, list):
            return ()
        return tuple(_validate_clip(item) for item in val)

    cards: dict[str, _CardEntry] = {}
    seen_at: dict[str, int] = {}
    referenced: set[str] = set()

    for key, raw_entry in raw_cards.items():
        if not isinstance(key, str) or not key or len(key) > MAX_CARD_KEY_LEN:
            continue
        if not isinstance(raw_entry, dict):
            continue
        q_clip = _validate_clip(raw_entry.get("q"))
        a_clip = _validate_clip(raw_entry.get("a"))
        parts_clips = _validate_clip_list(raw_entry.get("parts"))
        steps_clips = _validate_clip_list(raw_entry.get("steps"))
        entry = _CardEntry(q=q_clip, a=a_clip, parts=parts_clips, steps=steps_clips)
        entry_clips = entry.referenced_clips()
        if not entry_clips:
            # Drop stale/broken or untrusted entries with no valid owned clips on disk.
            continue

        ts: int | None = None
        card_meta = meta_cards.get(key)
        if isinstance(card_meta, dict):
            ts = _parse_timestamp(card_meta.get("seenAt"), now=now)
        if ts is None:
            ts = _parse_timestamp(raw_entry.get("seenAt"), now=now)
        if ts is None:
            ts = default_seen

        cards[key] = entry
        seen_at[key] = ts
        referenced.update(entry_clips)

    return _LoadedIndex(
        had_usable_index=True,
        cards=cards,
        seen_at=seen_at,
        referenced_clips=referenced,
    )


def _serialize_index(
    *,
    speed: float,
    autoplay: bool,
    cloze_only: bool,
    cards_ordered: list[tuple[str, _CardEntry, int]],
    updated_at: int,
) -> str:
    """Serialize `_sprechkarte_index.js` as UTF-8 JS assignment without leaking card text."""
    cards_obj: dict[str, dict[str, Any]] = {}
    meta_cards: dict[str, dict[str, int]] = {}
    for key, entry, seen_at in cards_ordered:
        cards_obj[key] = entry.to_index_dict()
        meta_cards[key] = {"seenAt": int(seen_at)}

    payload_obj = {
        "version": INDEX_VERSION,
        "speed": speed,
        "autoplay": autoplay,
        "clozeOnly": cloze_only,
        "cards": cards_obj,
        "meta": {
            "updatedAt": int(updated_at),
            "cards": meta_cards,
        },
    }
    json_str = json.dumps(payload_obj, ensure_ascii=False, separators=(",", ":"))
    # Escape characters that could break JS/HTML script contexts while remaining valid JSON.
    json_str = (
        json_str.replace("</", "<\\/")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    return f"{INDEX_PREFIX}{json_str};"


def _atomic_write_bytes(media_dir: Path, filename: str, data: bytes) -> None:
    """Atomically write bytes to `media_dir / filename` using a same-directory temp file."""
    target = media_dir / filename
    if target.parent != media_dir:
        raise ValueError(f"Refusing path outside media_dir: {filename!r}")
    if target.is_symlink():
        raise ValueError(f"Refusing to overwrite symlink: {filename!r}")
    fd, tmp_name = tempfile.mkstemp(prefix=TEMP_STAGE_PREFIX, suffix=".tmp", dir=str(media_dir))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _atomic_install_owned_clip(source_mp3: Path, media_dir: Path, clip_name: str) -> int:
    """Atomically install an encoded MP3 under a validated owned clip filename."""
    if not is_owned_clip_filename(clip_name):
        raise ValueError(f"Refusing non-owned clip filename: {clip_name!r}")
    target = media_dir / clip_name
    if target.parent != media_dir:
        raise ValueError(f"Refusing path outside media_dir: {clip_name!r}")
    if target.is_symlink():
        raise ValueError(f"Refusing to overwrite symlinked clip: {clip_name!r}")
    fd, tmp_name = tempfile.mkstemp(prefix=TEMP_STAGE_PREFIX, suffix=".tmp", dir=str(media_dir))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copyfile(source_mp3, tmp_path)
        size = tmp_path.stat().st_size
        if size <= 0:
            raise RuntimeError(f"Leere MP3-Datei erzeugt: {clip_name}")
        os.replace(tmp_path, target)
        return int(size)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _measure_entries_bytes(
    entries: Sequence[tuple[str, _CardEntry, int]],
    size_lookup: Callable[[str], int | None],
) -> tuple[set[str], int]:
    """Return (unique_clips, total_mp3_bytes) across the given entries."""
    clips: set[str] = set()
    total = 0
    for _key, entry, _ts in entries:
        for fn in entry.referenced_clips():
            if fn not in clips:
                sz = size_lookup(fn)
                if sz is not None:
                    clips.add(fn)
                    total += sz
    return clips, total


def _measure_existing_total_bytes(media_dir: Path, loaded: _LoadedIndex) -> int:
    """Compute current owned bytes on disk for a preserved index."""
    total = 0
    index_path = media_dir / INDEX_FILENAME
    try:
        if loaded.had_usable_index and not index_path.is_symlink() and index_path.is_file():
            total += int(index_path.stat().st_size)
    except OSError:
        pass
    for fn in loaded.referenced_clips:
        sz = _valid_owned_clip_size(media_dir, fn)
        if sz is not None:
            total += sz
    return total


def _rollback_newly_written(
    media_dir: Path,
    newly_written: set[str],
    protected_clips: set[str],
) -> int:
    """Delete owned clips created during an aborted/failed run unless protected by old index."""
    deleted = 0
    for fn in sorted(newly_written):
        if fn in protected_clips:
            continue
        if _safe_delete_owned_clip(media_dir, fn):
            deleted += 1
    return deleted


def prepare_cache(
    media_dir: Path,
    cards: dict[str, dict],
    *,
    python_path: str,
    ffmpeg_path: str,
    max_mb: int = 100,
    retention_days: int = 14,
    speed: float = 1.0,
    autoplay: bool = True,
    cloze_only: bool = True,
    cancel: threading.Event | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Prepare and maintain the rolling MP3 cache and `_sprechkarte_index.js` in `media_dir`.

    - Synthesizes missing clips via `PocketSynthesizer` + WAV combiner + FFmpeg at
      baked speed 1.0 and 48 kbps mono MP3 (web player applies `speed`).
    - Both modes use individual parts until the last reveal. Full mode then uses a.
    - Reuses unchanged clips already on disk.
    - Retains previously prepared entries within `retention_days`, prioritizes current
      `cards`, and enforces the `max_mb` storage ceiling.
    - Cancels safely (publishing complete partial progress if any current card finished,
      or preserving the old index untouched if none finished).
    - Preserves any existing usable `_sprechkarte_index.js` and its clips on errors.
    - Strictly owns only `_sprechkarte_c_<24hex>.mp3` and `_sprechkarte_index.js`.
    """
    media_path = Path(media_dir)
    if media_path.exists():
        if not media_path.is_dir():
            raise NotADirectoryError(f"Kein gültiges Medienverzeichnis: {media_path}")
    else:
        media_path.mkdir(parents=True, exist_ok=True)
    media_path = media_path.resolve()

    index_path = media_path / INDEX_FILENAME
    if index_path.is_symlink():
        raise ValueError(f"Symlink für Indexdatei nicht erlaubt: {index_path}")

    if not isinstance(cards, Mapping):
        raise TypeError(f"cards must be a mapping, got {type(cards).__name__}")

    speed_val = round(max(0.5, min(2.0, float(speed))), 2)
    autoplay_val = bool(autoplay)
    cloze_only_val = bool(cloze_only)
    retention_days_val = max(0, int(retention_days))
    max_bytes = max(0, int(float(max_mb) * 1024 * 1024))
    now = int(time.time())

    def emit(done: int, total: int, message: str) -> None:
        if progress is not None:
            progress(int(done), int(total), str(message))

    loaded = _load_existing_index(media_path, now=now)

    # Plan deterministic clip names for all requested current cards (preserving priority order).
    planned_cards: list[_PlannedCard] = []
    clip_lines: dict[str, tuple[str, ...]] = {}

    voice = cache_voice(python_path)

    def _register(lines: tuple[str, ...]) -> str | None:
        if not lines:
            return None
        fn = clip_filename(lines, voice)
        if fn not in clip_lines:
            clip_lines[fn] = lines
        return fn

    for key, spec in cards.items():
        if not isinstance(key, str) or not key or len(key) > MAX_CARD_KEY_LEN:
            raise ValueError(f"Ungültiger Kartenschlüssel: {key!r}")
        if not isinstance(spec, Mapping):
            raise TypeError(f"Card entry for {key!r} must be a mapping, got {type(spec).__name__}")
        q_fn = _register(_clean_lines(spec.get("q")))
        a_fn = _register(_clean_lines(spec.get("a")))
        parts_fns = tuple(_register(grp) for grp in _clean_list_of_lines(spec.get("parts")))
        steps_fns: tuple[str | None, ...] = ()
        planned_cards.append(
            _PlannedCard(key=key, q=q_fn, a=a_fn, parts=parts_fns, steps=steps_fns)
        )

    total_unique_clips = len(clip_lines)

    # Fast exit if already cancelled before doing any work.
    if cancel is not None and cancel.is_set():
        emit(0, total_unique_clips, "Vorbereitung abgebrochen.")
        return {
            "requested_cards": len(planned_cards),
            "prepared_cards": 0,
            "retained_cards": len(loaded.cards),
            "total_cards": len(loaded.cards),
            "generated_clips": 0,
            "reused_clips": 0,
            "total_clips": len(loaded.referenced_clips),
            "expired_cards": 0,
            "evicted_cards": 0,
            "deleted_files": 0,
            "total_bytes": _measure_existing_total_bytes(media_path, loaded),
            "cancelled": True,
            "published": False,
            "index_path": str(index_path),
        }

    # Discover already-cached valid owned clips on disk.
    existing_sizes: dict[str, int] = {}
    for fn in clip_lines:
        sz = _valid_owned_clip_size(media_path, fn)
        if sz is not None:
            existing_sizes[fn] = sz
    known_sizes: dict[str, int] = dict(existing_sizes)

    def _size_lookup(fn: str) -> int | None:
        sz = known_sizes.get(fn)
        if sz is not None:
            return sz
        disk_sz = _valid_owned_clip_size(media_path, fn)
        if disk_sz is not None:
            known_sizes[fn] = disk_sz
        return disk_sz

    completed_current: list[tuple[str, _CardEntry]] = []
    current_clip_sizes: dict[str, int] = {}
    current_clip_bytes = 0
    newly_written_files: set[str] = set()
    generated_clip_names: set[str] = set()
    reused_clip_names: set[str] = set()
    empty_clip_names: set[str] = set()
    done_clips: set[str] = set()
    budget_exhausted_by_current = False
    overflow_current_cards = 0
    cancelled = False

    with tempfile.TemporaryDirectory(prefix="sprechkarte-cache-") as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        work_dir = tmp_root / "tts"
        work_dir.mkdir()
        mp3_tmp_dir = tmp_root / "mp3"
        mp3_tmp_dir.mkdir()

        synth: PocketSynthesizer | None = None
        clip_serial = 0

        try:
            for planned in planned_cards:
                _check_cancel(cancel)
                if budget_exhausted_by_current:
                    overflow_current_cards += 1
                    continue

                card_clips = planned.unique_clips()

                # Pre-check budget using already-known sizes before synthesizing anything.
                if card_clips:
                    if max_bytes == 0:
                        budget_exhausted_by_current = True
                        overflow_current_cards += 1
                        continue
                    known_delta = sum(
                        known_sizes[fn]
                        for fn in card_clips
                        if fn not in current_clip_sizes and fn in known_sizes
                    )
                    if known_delta > 0 and current_clip_bytes + known_delta > max_bytes:
                        budget_exhausted_by_current = True
                        overflow_current_cards += 1
                        continue

                card_overflowed = False
                card_incremental_bytes = 0
                card_counted_new: set[str] = set()

                for fn in card_clips:
                    _check_cancel(cancel)
                    if fn in empty_clip_names:
                        continue
                    if fn in known_sizes:
                        if fn not in done_clips:
                            done_clips.add(fn)
                            emit(
                                len(done_clips),
                                total_unique_clips,
                                f"Wiederverwendet · {len(done_clips)} / {total_unique_clips} Audioclips …",
                            )
                        if fn not in current_clip_sizes and fn not in card_counted_new:
                            card_counted_new.add(fn)
                            card_incremental_bytes += known_sizes[fn]
                        continue

                    # Need to synthesize this clip.
                    if synth is None:
                        if not Path(python_path).is_file():
                            raise FileNotFoundError(f"Pocket-Python nicht gefunden: {python_path}")
                        if not Path(ffmpeg_path).is_file():
                            raise FileNotFoundError(f"FFmpeg nicht gefunden: {ffmpeg_path}")
                        emit(
                            len(done_clips),
                            total_unique_clips,
                            "Sprachmodell Jürgen wird offline geladen …",
                        )
                        synth = PocketSynthesizer(python_path, work_dir)
                        synth.start(cancel_event=cancel)

                    emit(
                        len(done_clips),
                        total_unique_clips,
                        f"Vertonung · {len(done_clips) + 1} / {total_unique_clips} Audioclips …",
                    )

                    seg_wavs: list[Path] = []
                    try:
                        for line in clip_lines[fn]:
                            wav_path = synth.synthesize_line(line, cancel_event=cancel)
                            if wav_path is not None:
                                seg_wavs.append(wav_path)
                        clip_serial += 1
                        combined_wav = work_dir / f"clip_{clip_serial}.wav"
                        if not _combine_wavs(seg_wavs, combined_wav):
                            empty_clip_names.add(fn)
                            done_clips.add(fn)
                            continue
                    finally:
                        for seg in seg_wavs:
                            seg.unlink(missing_ok=True)

                    part_mp3 = mp3_tmp_dir / f"{fn}.part"
                    try:
                        _encode_mp3(
                            ffmpeg_path,
                            combined_wav,
                            part_mp3,
                            speed=CACHE_BAKED_SPEED,
                            bitrate_kbps=CACHE_BITRATE_KBPS,
                            cancel_event=cancel,
                        )
                    finally:
                        combined_wav.unlink(missing_ok=True)

                    try:
                        installed_size = _atomic_install_owned_clip(part_mp3, media_path, fn)
                    finally:
                        part_mp3.unlink(missing_ok=True)

                    known_sizes[fn] = installed_size
                    newly_written_files.add(fn)
                    generated_clip_names.add(fn)
                    done_clips.add(fn)
                    emit(
                        len(done_clips),
                        total_unique_clips,
                        f"Vertonung · {len(done_clips)} / {total_unique_clips} Audioclips …",
                    )

                    if fn not in current_clip_sizes and fn not in card_counted_new:
                        card_counted_new.add(fn)
                        card_incremental_bytes += installed_size
                        if current_clip_bytes + card_incremental_bytes > max_bytes:
                            card_overflowed = True
                            break

                if card_overflowed:
                    budget_exhausted_by_current = True
                    overflow_current_cards += 1
                    continue

                entry = planned.resolve(empty_clip_names)
                entry_clips = entry.referenced_clips()
                delta = sum(
                    known_sizes[fn]
                    for fn in entry_clips
                    if fn not in current_clip_sizes and fn in known_sizes
                )
                if delta > 0 and current_clip_bytes + delta > max_bytes:
                    budget_exhausted_by_current = True
                    overflow_current_cards += 1
                    continue

                completed_current.append((planned.key, entry))
                for fn in entry_clips:
                    if fn not in current_clip_sizes and fn in known_sizes:
                        current_clip_sizes[fn] = known_sizes[fn]
                        current_clip_bytes += known_sizes[fn]
                    if fn in existing_sizes:
                        reused_clip_names.add(fn)

        except ExportCancelled:
            cancelled = True
        except Exception:
            if synth is not None:
                synth.close(force=True)
                synth = None
            _rollback_newly_written(media_path, newly_written_files, loaded.referenced_clips)
            raise
        finally:
            if synth is not None:
                synth.close(force=cancelled)

    # Cancelled before any current card completed: preserve old index untouched and clean orphans.
    if cancelled and not completed_current:
        cleaned = _rollback_newly_written(media_path, newly_written_files, loaded.referenced_clips)
        emit(len(done_clips), total_unique_clips, "Vorbereitung abgebrochen.")
        return {
            "requested_cards": len(planned_cards),
            "prepared_cards": 0,
            "retained_cards": len(loaded.cards),
            "total_cards": len(loaded.cards),
            "generated_clips": len(generated_clip_names),
            "reused_clips": 0,
            "total_clips": len(loaded.referenced_clips),
            "expired_cards": 0,
            "evicted_cards": 0,
            "deleted_files": cleaned,
            "total_bytes": _measure_existing_total_bytes(media_path, loaded),
            "cancelled": True,
            "published": False,
            "index_path": str(index_path),
        }

    # Assemble final index entries: prioritize completed current cards, then rolling retention.
    kept_current: list[tuple[str, _CardEntry, int]] = [
        (key, entry, now) for key, entry in completed_current
    ]
    completed_keys = {key for key, _entry in completed_current}
    requested_keys = {planned.key for planned in planned_cards}

    expired_cards = 0
    evicted_cards = overflow_current_cards
    retention_seconds = retention_days_val * 86400

    previous_candidates: list[tuple[int, str, _CardEntry]] = []
    for old_key, old_entry in loaded.cards.items():
        if old_key in completed_keys:
            continue
        # If not cancelled and this card was in current batch (meaning it overflowed max_mb),
        # do not resurrect its stale entry under previous retention.
        if not cancelled and old_key in requested_keys:
            continue
        old_seen = loaded.seen_at.get(old_key, now)
        age = max(0, now - old_seen)
        if retention_days_val == 0 or age > retention_seconds:
            expired_cards += 1
            continue
        previous_candidates.append((old_seen, old_key, old_entry))

    # Most recently prepared entries first (tie-break by key for determinism).
    previous_candidates.sort(key=lambda item: (-item[0], item[1]))

    kept_previous: list[tuple[str, _CardEntry, int]] = []
    kept_clips, kept_clip_bytes = _measure_entries_bytes(kept_current, _size_lookup)

    if budget_exhausted_by_current:
        evicted_cards += len(previous_candidates)
    else:
        for old_seen, old_key, old_entry in previous_candidates:
            delta = 0
            new_clips: list[str] = []
            missing_clip = False
            for fn in old_entry.referenced_clips():
                if fn in kept_clips:
                    continue
                sz = _size_lookup(fn)
                if sz is None:
                    missing_clip = True
                    break
                delta += sz
                new_clips.append(fn)
            if missing_clip:
                evicted_cards += 1
                continue
            if kept_clip_bytes + delta <= max_bytes:
                kept_previous.append((old_key, old_entry, old_seen))
                kept_clips.update(new_clips)
                kept_clip_bytes += delta
            else:
                evicted_cards += 1

    # Reconcile exact serialized index size against `max_bytes` ceiling.
    while True:
        combined_entries = kept_current + kept_previous
        js_text = _serialize_index(
            speed=speed_val,
            autoplay=autoplay_val,
            cloze_only=cloze_only_val,
            cards_ordered=combined_entries,
            updated_at=now,
        )
        index_bytes = len(js_text.encode("utf-8"))
        kept_clips, kept_clip_bytes = _measure_entries_bytes(combined_entries, _size_lookup)
        if kept_clip_bytes + index_bytes <= max_bytes or not combined_entries:
            break
        if kept_previous:
            kept_previous.pop()
            evicted_cards += 1
        elif kept_current:
            kept_current.pop()
            evicted_cards += 1
        else:
            break

    # Atomically publish `_sprechkarte_index.js` LAST; on failure preserve old index & roll back.
    try:
        _atomic_write_bytes(media_path, INDEX_FILENAME, js_text.encode("utf-8"))
    except Exception:
        _rollback_newly_written(media_path, newly_written_files, loaded.referenced_clips)
        raise

    # Strictly delete ONLY unreferenced files owned by this cache (`_sprechkarte_c_<24hex>.mp3`).
    deleted_files = 0
    for child in media_path.iterdir():
        name = child.name
        if name in kept_clips:
            continue
        if not is_owned_clip_filename(name):
            continue
        if _safe_delete_owned_clip(media_path, name):
            deleted_files += 1

    # Recompute reused clips strictly over final kept current cards.
    final_current_clips = {
        fn
        for _k, entry, _ts in kept_current
        for fn in entry.referenced_clips()
    }
    final_reused_clips = len(final_current_clips & existing_sizes.keys())

    final_msg = "Teilweise vorbereitet (abgebrochen)." if cancelled else "Fertig."
    emit(len(done_clips), total_unique_clips, final_msg)

    return {
        "requested_cards": len(planned_cards),
        "prepared_cards": len(kept_current),
        "retained_cards": len(kept_previous),
        "total_cards": len(kept_current) + len(kept_previous),
        "generated_clips": len(generated_clip_names),
        "reused_clips": final_reused_clips,
        "total_clips": len(kept_clips),
        "expired_cards": expired_cards,
        "evicted_cards": evicted_cards,
        "deleted_files": deleted_files,
        "total_bytes": kept_clip_bytes + index_bytes,
        "cancelled": cancelled,
        "published": True,
        "index_path": str(index_path),
    }
