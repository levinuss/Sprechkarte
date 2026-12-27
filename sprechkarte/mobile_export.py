"""Offline Jürgen Pocket TTS synthesis, FFmpeg MP3 compression, and AnkiMobile .apkg builder."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import select
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import wave
from typing import Callable

if __package__:
    from .mobile_extract import CardSnapshot, DeckSelection
else:
    from mobile_extract import CardSnapshot, DeckSelection

ROOT = Path(__file__).resolve().parent
WORKER_SCRIPT = ROOT / "pocket_worker.py"

DEFAULT_PREFIX = "Sprechkarte Mobil"
DEFAULT_BITRATE_KBPS = 48
DEFAULT_VOICE = "juergen-onnx4-int8-backbone"


def cache_voice(python_path):
    return DEFAULT_VOICE


DEFAULT_LANG = "german"
INTER_SENTENCE_PAUSE_MS = 220

# Stable notetype schema IDs so repeat exports update in place without spawning
# duplicate "Sprechkarte Mobil+" note types on Anki Desktop / AnkiMobile.
MODEL_NAME = "Sprechkarte Mobil"
MODEL_ID = 1735800001001
MODEL_MTIME = 1735800000
FIELD_DEFS = (
    ("CardKey", 1735800010001),
    ("Front", 1735800010002),
    ("Back", 1735800010003),
    ("FrontAudio", 1735800010004),
    ("BackAudio", 1735800010005),
    ("Meta", 1735800010006),
)
TEMPLATE_NAME = "Hörkarte"
TEMPLATE_ID = 1735800020001

QUEUE_LABELS = {
    "learning": "Lernen",
    "review": "Wiederholung",
    "new": "Neu",
}

FRONT_TEMPLATE = """<div class="sk-card sk-front">
  <div class="sk-meta">{{Meta}}</div>
  <div class="sk-content">{{Front}}</div>
  <div class="sk-audio">{{FrontAudio}}</div>
</div>"""

BACK_TEMPLATE = """<div class="sk-card sk-back">
  <div class="sk-meta">{{Meta}}</div>
  <div class="sk-content">{{Back}}</div>
  <div class="sk-audio">{{BackAudio}}</div>
</div>"""

CARD_CSS = """.card {
  font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Helvetica Neue", Arial, sans-serif;
  font-size: 19px;
  line-height: 1.55;
  text-align: left;
  color: #1c2430;
  background-color: #ffffff;
  margin: 0;
  padding: 16px 18px;
}
.sk-card {
  max-width: 720px;
  margin: 0 auto;
}
.sk-meta {
  font-size: 12px;
  letter-spacing: 0.02em;
  color: #5b6b7c;
  margin-bottom: 12px;
  padding-bottom: 6px;
  border-bottom: 1px solid #e5ebf0;
}
.sk-content {
  overflow-wrap: break-word;
}
.sk-content img {
  max-width: 100%;
  height: auto;
  border-radius: 6px;
}
.sk-audio {
  margin-top: 18px;
  text-align: center;
}
.cloze, .cloze-revealed {
  font-weight: 600;
  color: #0b6e61;
}
.cloze-inactive {
  font-weight: inherit;
  color: inherit;
}
hr#answer {
  border: 0;
  border-top: 1px solid #d7e0e8;
  margin: 16px 0;
}
.nightMode .card, .night_mode .card, .card.nightMode, .card.night_mode {
  color: #edf2f7;
  background-color: #181c22;
}
.nightMode .sk-meta, .night_mode .sk-meta {
  color: #9aa7b6;
  border-bottom-color: #2f3742;
}
.nightMode .cloze, .night_mode .cloze,
.nightMode .cloze-revealed, .night_mode .cloze-revealed {
  color: #62dfc6;
}
.nightMode hr#answer, .night_mode hr#answer {
  border-top-color: #36404d;
}
"""


class ExportCancelled(InterruptedError):
    """Raised when the user cancels a mobile export in progress."""


def practice_deck_name(source_deck_name: str, prefix: str = DEFAULT_PREFIX) -> str:
    clean_prefix = prefix.strip().strip(":") or DEFAULT_PREFIX
    clean_source = source_deck_name.strip().strip(":") or "Stapel"
    if clean_source == clean_prefix or clean_source.startswith(clean_prefix + "::"):
        return clean_source
    return f"{clean_prefix}::{clean_source}"


def stable_deck_id(deck_name: str) -> int:
    digest = hashlib.sha256(("sprechkarte-mobile-deck:" + deck_name).encode("utf-8")).digest()
    return 1735800100000 + (int.from_bytes(digest[:5], "big") % 900_000_000_000)


def stable_note_guid(source_guid: str, card_ord: int) -> str:
    digest = hashlib.sha256(f"{source_guid}:{int(card_ord)}".encode("utf-8")).hexdigest()
    return "skm_" + digest[:16]


def stable_media_name(
    lines: tuple[str, ...] | list[str],
    *,
    speed: float = 1.0,
    bitrate_kbps: int = DEFAULT_BITRATE_KBPS,
    voice: str = DEFAULT_VOICE,
    lang: str = DEFAULT_LANG,
) -> str:
    payload = json.dumps(
        ["v1", lang, voice, round(float(speed), 2), int(bitrate_kbps), list(lines)],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"skm_{digest[:16]}.mp3"


@dataclass(frozen=True)
class AudioClipSpec:
    filename: str
    lines: tuple[str, ...]


@dataclass(frozen=True)
class PreviewSummary:
    source_deck_name: str
    practice_deck: str
    selected_cards: int
    selected_review: int
    selected_new: int
    total_available_review: int
    total_available_new: int
    unique_clips: int
    cached_clips: int
    to_synthesize_clips: int
    estimated_mp3_kb: int
    estimated_seconds: int
    one_by_one_cards: int
    empty_audio_cards: int
    personal_ok: bool
    cloze_only: bool = True


@dataclass(frozen=True)
class ExportProgress:
    phase: str  # "loading" | "synthesizing" | "packaging" | "done" | "cancelled" | "error"
    current: int
    total: int
    message: str


@dataclass(frozen=True)
class ExportResult:
    output_path: Path
    practice_deck: str
    exported_cards: int
    review_cards: int
    new_cards: int
    total_clips: int
    synthesized_clips: int
    cached_clips: int
    bundled_images: int
    mp3_bytes: int
    apkg_bytes: int
    one_by_one_cards: int
    empty_audio_cards: int
    elapsed_seconds: float
    media_filenames: tuple[str, ...]


def plan_audio_clips(
    cards: tuple[CardSnapshot, ...],
    *,
    speed: float = 1.0,
    bitrate_kbps: int = DEFAULT_BITRATE_KBPS,
    python_path: str = "",
) -> tuple[list[AudioClipSpec], dict[tuple[int, str], str]]:
    """Compute deterministic deduplicated MP3 clip specs and (card_id, side) -> filename map."""
    unique: dict[str, AudioClipSpec] = {}
    mapping: dict[tuple[int, str], str] = {}
    voice = cache_voice(python_path)
    for card in cards:
        for side, lines in (("question", card.question_lines), ("answer", card.answer_lines)):
            if not lines:
                continue
            fname = stable_media_name(lines, speed=speed, bitrate_kbps=bitrate_kbps, voice=voice)
            mapping[(card.card_id, side)] = fname
            if fname not in unique:
                unique[fname] = AudioClipSpec(filename=fname, lines=lines)
    return list(unique.values()), mapping


def build_preview(
    selection: DeckSelection,
    *,
    speed: float = 1.0,
    bitrate_kbps: int = DEFAULT_BITRATE_KBPS,
    prefix: str = DEFAULT_PREFIX,
    cache_dir: Path | None = None,
    python_path: str = "",
) -> PreviewSummary:
    clips, _ = plan_audio_clips(selection.cards, speed=speed, bitrate_kbps=bitrate_kbps, python_path=python_path)
    cached = 0
    if cache_dir is not None and cache_dir.is_dir():
        for clip in clips:
            p = cache_dir / clip.filename
            if p.is_file() and p.stat().st_size > 0:
                cached += 1
    to_synth = len(clips) - cached
    # Rough estimate: ~13 chars/sec at 1.0x speech, ~0.8s Pocket+FFmpeg overhead per clip.
    total_chars = sum(sum(len(line) for line in clip.lines) for clip in clips)
    speech_secs = total_chars / max(6.0, 13.0 * max(0.5, min(2.0, float(speed))))
    est_mp3_kb = max(1, int(round(speech_secs * (bitrate_kbps / 8.0)))) if clips else 0
    est_seconds = int(round(3.0 + to_synth * 1.1)) if to_synth else (1 if clips else 0)
    return PreviewSummary(
        source_deck_name=selection.source_deck_name,
        practice_deck=practice_deck_name(selection.source_deck_name, prefix),
        selected_cards=len(selection.cards),
        selected_review=selection.selected_review,
        selected_new=selection.selected_new,
        total_available_review=selection.total_available_review,
        total_available_new=selection.total_available_new,
        unique_clips=len(clips),
        cached_clips=cached,
        to_synthesize_clips=to_synth,
        estimated_mp3_kb=est_mp3_kb,
        estimated_seconds=est_seconds,
        one_by_one_cards=selection.one_by_one_count,
        empty_audio_cards=selection.empty_audio_count,
        personal_ok=selection.personal_ok,
        cloze_only=selection.cloze_only,
    )


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ExportCancelled("Export abgebrochen.")


def _combine_wavs(wav_paths: list[Path], out_wav: Path, pause_ms: int = INTER_SENTENCE_PAUSE_MS) -> bool:
    """Concatenate mono 16-bit PCM WAV files with a short pause between sentences."""
    params = None
    chunks: list[bytes] = []
    for path in wav_paths:
        if not path.is_file():
            continue
        with wave.open(str(path), "rb") as src:
            if src.getnframes() <= 0:
                continue
            cur_params = (src.getnchannels(), src.getsampwidth(), src.getframerate())
            if params is None:
                params = cur_params
            elif cur_params != params:
                raise RuntimeError(f"Unterschiedliche WAV-Parameter: {cur_params} != {params}")
            chunks.append(src.readframes(src.getnframes()))
    if not chunks or params is None:
        return False
    nchannels, sampwidth, framerate = params
    silence = b"\x00" * (int(framerate * pause_ms / 1000) * nchannels * sampwidth)
    with wave.open(str(out_wav), "wb") as dst:
        dst.setparams((nchannels, sampwidth, framerate, 0, "NONE", ""))
        for i, pcm in enumerate(chunks):
            if i > 0 and silence:
                dst.writeframesraw(silence)
            dst.writeframesraw(pcm)
    return out_wav.is_file() and out_wav.stat().st_size > 44


def _encode_mp3(
    ffmpeg_path: str,
    source_wav: Path,
    target_mp3: Path,
    *,
    speed: float = 1.0,
    bitrate_kbps: int = DEFAULT_BITRATE_KBPS,
    cancel_event: threading.Event | None = None,
) -> None:
    if not 0.5 <= speed <= 2.0:
        raise ValueError(f"Ungültiges Tempo: {speed}")
    cmd = [
        str(ffmpeg_path),
        "-nostdin",
        "-v",
        "error",
        "-y",
        "-i",
        str(source_wav),
    ]
    if abs(speed - 1.0) >= 0.01:
        cmd.extend(["-af", f"atempo={speed:.2f}"])
    cmd.extend([
        "-ac",
        "1",
        "-c:a",
        "libmp3lame",
        "-b:a",
        f"{int(bitrate_kbps)}k",
        "-write_xing",
        "1",
        "-f",
        "mp3",
        str(target_mp3),
    ])
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
                target_mp3.unlink(missing_ok=True)
                raise ExportCancelled("Export abgebrochen.")
            time.sleep(0.05)
        stderr = (proc.stderr.read() if proc.stderr else b"").decode(errors="replace").strip()
        if proc.returncode != 0 or not target_mp3.is_file() or target_mp3.stat().st_size == 0:
            target_mp3.unlink(missing_ok=True)
            raise RuntimeError(f"FFmpeg MP3-Konvertierung fehlgeschlagen: {stderr or proc.returncode}")
    finally:
        if proc.stderr:
            proc.stderr.close()


class PocketSynthesizer:
    """Managed Pocket TTS worker process reusing sprechkarte/pocket_worker.py."""

    def __init__(self, python_path: str, work_dir: Path) -> None:
        self.python_path = str(python_path)
        self.work_dir = Path(work_dir)
        self.proc: subprocess.Popen[bytes] | None = None
        self.serial = 0

    def _readline_cancellable(
        self,
        *,
        timeout_s: float,
        cancel_event: threading.Event | None = None,
        cancel_file: Path | None = None,
    ) -> str:
        assert self.proc is not None and self.proc.stdout is not None
        fd = self.proc.stdout.fileno()
        buf = bytearray()
        deadline = time.monotonic() + timeout_s
        while True:
            if cancel_event is not None and cancel_event.is_set():
                if cancel_file is not None:
                    cancel_file.touch()
                self.close(force=True)
                raise ExportCancelled("Export abgebrochen.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.close(force=True)
                raise TimeoutError("Zeitlimit für Pocket TTS beim Mobil-Export erreicht.")
            ready, _, _ = select.select([fd], [], [], min(0.1, remaining))
            if not ready:
                if self.proc.poll() is not None:
                    break
                continue
            chunk = os.read(fd, 1)
            if not chunk:
                break
            buf.extend(chunk)
            if chunk == b"\n":
                return buf.decode("utf-8", errors="replace").strip()
        stderr = ""
        if self.proc.stderr is not None:
            try:
                stderr = self.proc.stderr.read().decode("utf-8", errors="replace").strip()
            except OSError:
                pass
        raise RuntimeError(
            "Pocket TTS wurde unerwartet beendet: " + (stderr[-300:] or f"Exit-Code {self.proc.poll()}")
        )

    def start(self, cancel_event: threading.Event | None = None, timeout_s: float = 120.0) -> None:
        _check_cancel(cancel_event)
        if not Path(self.python_path).is_file():
            raise FileNotFoundError(f"Pocket-Python nicht gefunden: {self.python_path}")
        self.proc = subprocess.Popen(
            [self.python_path, "-I", str(WORKER_SCRIPT), str(self.work_dir), "--notify-ready"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        line = self._readline_cancellable(timeout_s=timeout_s, cancel_event=cancel_event)
        if line != "ready":
            self.close(force=True)
            raise RuntimeError(f"Unerwartete Antwort beim Laden von Pocket TTS: {line!r}")

    def synthesize_line(
        self,
        text: str,
        *,
        cancel_event: threading.Event | None = None,
        timeout_s: float = 60.0,
    ) -> Path | None:
        _check_cancel(cancel_event)
        assert self.proc is not None and self.proc.stdin is not None
        self.serial += 1
        target = self.work_dir / f"{self.serial}.wav"
        cancel_file = target.with_suffix(".cancel")
        payload = (json.dumps([self.serial, text], ensure_ascii=False) + "\n").encode("utf-8")
        self.proc.stdin.write(payload)
        self.proc.stdin.flush()
        result = self._readline_cancellable(
            timeout_s=timeout_s,
            cancel_event=cancel_event,
            cancel_file=cancel_file,
        )
        if result == "empty":
            target.unlink(missing_ok=True)
            return None
        if result != "ok":
            target.unlink(missing_ok=True)
            raise RuntimeError(f"Pocket TTS Fehler: {result}")
        return target

    def close(self, *, force: bool = False) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        if proc.poll() is None:
            if force:
                proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
        for stream in (proc.stdout, proc.stderr):
            if stream:
                try:
                    stream.close()
                except OSError:
                    pass


def _unicase_cmp(a: str, b: str) -> int:
    al, bl = a.lower(), b.lower()
    return (al > bl) - (al < bl)


def _stabilize_schema_ids(col_path: Path, old_mid: int, deck_id_map: dict[int, int]) -> None:
    """Rewrite notetype, field, template, and deck IDs/mtimes in the temp export DB.

    This guarantees repeat exports share identical schema identity so Anki/AnkiMobile
    updates existing practice cards cleanly without creating "Sprechkarte Mobil+" copies.
    """
    con = sqlite3.connect(str(col_path))
    try:
        con.create_collation("unicase", _unicase_cmp)
        con.execute(
            "UPDATE notetypes SET id = ?, mtime_secs = ? WHERE id = ?",
            (MODEL_ID, MODEL_MTIME, old_mid),
        )
        con.execute("UPDATE fields SET ntid = ? WHERE ntid = ?", (MODEL_ID, old_mid))
        con.execute(
            "UPDATE templates SET ntid = ?, mtime_secs = ? WHERE ntid = ?",
            (MODEL_ID, MODEL_MTIME, old_mid),
        )
        # Reassign deck IDs in two steps to avoid any primary-key collision.
        for idx, old_did in enumerate(deck_id_map):
            con.execute("UPDATE decks SET id = ? WHERE id = ?", (-(idx + 10), old_did))
        for idx, (_old_did, new_did) in enumerate(deck_id_map.items()):
            con.execute(
                "UPDATE decks SET id = ?, mtime_secs = ? WHERE id = ?",
                (new_did, MODEL_MTIME, -(idx + 10)),
            )
        con.commit()
    finally:
        con.close()


def export_mobile_package(
    selection: DeckSelection,
    output_path: Path,
    *,
    python_path: str,
    ffmpeg_path: str,
    speed: float = 1.0,
    bitrate_kbps: int = DEFAULT_BITRATE_KBPS,
    prefix: str = DEFAULT_PREFIX,
    cache_dir: Path | None = None,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[ExportProgress], None] | None = None,
) -> ExportResult:
    """Synthesize MP3 audio and package a self-contained offline .apkg practice copy.

    Safe to call from a background worker thread: never accesses the user's source
    Anki Collection (operates exclusively on immutable CardSnapshot data and a fresh
    temporary Anki Collection).
    """
    started = time.monotonic()
    out_path = Path(output_path)
    speed = max(0.5, min(2.0, round(float(speed), 2)))
    target_deck = practice_deck_name(selection.source_deck_name, prefix)

    def emit(phase: str, current: int, total: int, message: str) -> None:
        if on_progress is not None:
            on_progress(ExportProgress(phase=phase, current=current, total=total, message=message))

    if not selection.cards:
        raise ValueError("Keine Karten für den Export ausgewählt.")
    if not Path(ffmpeg_path).is_file():
        raise FileNotFoundError(f"FFmpeg nicht gefunden: {ffmpeg_path}")

    clips, clip_map = plan_audio_clips(selection.cards, speed=speed, bitrate_kbps=bitrate_kbps, python_path=python_path)
    total_clips = len(clips)

    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)

    mp3_files: dict[str, Path] = {}
    cached_count = 0
    to_synth: list[AudioClipSpec] = []
    for clip in clips:
        if cache_dir is not None:
            cached_path = cache_dir / clip.filename
            if cached_path.is_file() and cached_path.stat().st_size > 0:
                mp3_files[clip.filename] = cached_path
                cached_count += 1
                continue
        to_synth.append(clip)

    with tempfile.TemporaryDirectory(prefix="sprechkarte-mobile-") as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        work_dir = tmp_root / "tts"
        work_dir.mkdir()
        mp3_tmp_dir = tmp_root / "mp3"
        mp3_tmp_dir.mkdir()

        synthesized_count = 0
        if to_synth:
            emit("loading", cached_count, total_clips, "Sprachmodell Jürgen wird offline geladen …")
            synth = PocketSynthesizer(python_path, work_dir)
            try:
                synth.start(cancel_event=cancel_event)
                for idx, clip in enumerate(to_synth, start=1):
                    _check_cancel(cancel_event)
                    done_so_far = cached_count + idx - 1
                    emit(
                        "synthesizing",
                        done_so_far,
                        total_clips,
                        f"Vertonung · {done_so_far + 1} / {total_clips} Audioclips …",
                    )
                    seg_wavs: list[Path] = []
                    for line in clip.lines:
                        wav_path = synth.synthesize_line(line, cancel_event=cancel_event)
                        if wav_path is not None:
                            seg_wavs.append(wav_path)
                    combined = work_dir / f"clip_{idx}.wav"
                    if not _combine_wavs(seg_wavs, combined):
                        for p in seg_wavs:
                            p.unlink(missing_ok=True)
                        continue
                    for p in seg_wavs:
                        p.unlink(missing_ok=True)

                    part_mp3 = mp3_tmp_dir / (clip.filename + ".part")
                    _encode_mp3(
                        ffmpeg_path,
                        combined,
                        part_mp3,
                        speed=speed,
                        bitrate_kbps=bitrate_kbps,
                        cancel_event=cancel_event,
                    )
                    combined.unlink(missing_ok=True)

                    if cache_dir is not None:
                        final_mp3 = cache_dir / clip.filename
                        os.replace(part_mp3, final_mp3)
                    else:
                        final_mp3 = mp3_tmp_dir / clip.filename
                        os.replace(part_mp3, final_mp3)
                    mp3_files[clip.filename] = final_mp3
                    synthesized_count += 1
            finally:
                synth.close()

        _check_cancel(cancel_event)
        emit("packaging", total_clips, total_clips, "Offline-Anki-Paket (.apkg) wird erstellt …")

        # Build an isolated disposable Anki Collection to create the .apkg.
        from anki.collection import Collection, DeckIdLimit, ExportAnkiPackageOptions

        export_col_path = tmp_root / "export.anki2"
        col = Collection(str(export_col_path))
        try:
            practice_did_raw = col.decks.id(target_deck)
            model = col.models.new(MODEL_NAME)
            model["css"] = CARD_CSS
            for fname, fid in FIELD_DEFS:
                fld = col.models.new_field(fname)
                fld["id"] = fid
                col.models.add_field(model, fld)
            tmpl = col.models.new_template(TEMPLATE_NAME)
            tmpl["id"] = TEMPLATE_ID
            tmpl["qfmt"] = FRONT_TEMPLATE
            tmpl["afmt"] = BACK_TEMPLATE
            col.models.add_template(model, tmpl)
            added_mid = col.models.add(model).id

            deck_id_map: dict[int, int] = {}
            for d in col.decks.all_names_and_ids():
                if int(d.id) == 1:
                    continue
                deck_id_map[int(d.id)] = stable_deck_id(str(d.name))
            target_did = deck_id_map[int(practice_did_raw)]
        finally:
            col.close()

        _stabilize_schema_ids(export_col_path, int(added_mid), deck_id_map)

        col = Collection(str(export_col_path))
        bundled_images = 0
        written_media: list[str] = []
        mp3_total_bytes = 0
        try:
            model = col.models.get(MODEL_ID)
            if model is None:
                raise RuntimeError("Stabilisiertes Notizmodell konnte nicht geladen werden.")

            copied_images: set[str] = set()
            written_mp3s: set[str] = set()

            for card in selection.cards:
                _check_cancel(cancel_event)
                note = col.new_note(model)
                note.guid = stable_note_guid(card.note_guid, card.card_ord)
                note["CardKey"] = f"{card.note_guid}:{card.card_ord}"
                note["Front"] = card.front_html
                note["Back"] = card.back_html

                q_name = clip_map.get((card.card_id, "question"))
                a_name = clip_map.get((card.card_id, "answer"))
                if q_name and q_name in mp3_files:
                    note["FrontAudio"] = f"[sound:{q_name}]"
                    if q_name not in written_mp3s:
                        data = mp3_files[q_name].read_bytes()
                        col.media.write_data(q_name, data)
                        written_mp3s.add(q_name)
                        written_media.append(q_name)
                        mp3_total_bytes += len(data)
                else:
                    note["FrontAudio"] = ""

                if a_name and a_name in mp3_files:
                    note["BackAudio"] = f"[sound:{a_name}]"
                    if a_name not in written_mp3s:
                        data = mp3_files[a_name].read_bytes()
                        col.media.write_data(a_name, data)
                        written_mp3s.add(a_name)
                        written_media.append(a_name)
                        mp3_total_bytes += len(data)
                else:
                    note["BackAudio"] = ""

                queue_label = QUEUE_LABELS.get(card.queue_kind, card.queue_kind)
                note["Meta"] = f"{card.deck_name} · {queue_label}"
                note.add_tag("sprechkarte_mobil")
                note.add_tag(f"sk_queue::{card.queue_kind}")
                col.add_note(note, target_did)

                # Copy referenced local images read-only so the practice copy is self-contained.
                if selection.source_media_dir is not None:
                    for img_name in card.media_files:
                        if img_name in copied_images:
                            continue
                        src_img = selection.source_media_dir / img_name
                        if not src_img.is_symlink() and src_img.is_file():
                            col.media.write_data(img_name, src_img.read_bytes())
                            copied_images.add(img_name)
                            written_media.append(img_name)
                            bundled_images += 1

            _check_cancel(cancel_event)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            part_apkg = tmp_root / "export.apkg"
            opts = ExportAnkiPackageOptions(
                with_scheduling=False,
                with_deck_configs=False,
                with_media=True,
                legacy=False,
            )
            exported_count = col.export_anki_package(
                out_path=str(part_apkg),
                options=opts,
                limit=DeckIdLimit(target_did),
            )
        finally:
            col.close()

        _check_cancel(cancel_event)
        # Move atomically to final destination (handling cross-device moves safely).
        with tempfile.NamedTemporaryFile(dir=out_path.parent, suffix=".part", delete=False) as stage:
            dest_part = Path(stage.name)
        try:
            shutil.copyfile(part_apkg, dest_part)
            _check_cancel(cancel_event)
            os.replace(dest_part, out_path)
        except Exception:
            dest_part.unlink(missing_ok=True)
            raise

    apkg_bytes = out_path.stat().st_size
    elapsed = round(time.monotonic() - started, 2)
    emit("done", total_clips, total_clips, "Fertig.")
    return ExportResult(
        output_path=out_path,
        practice_deck=target_deck,
        exported_cards=int(exported_count),
        review_cards=selection.selected_review,
        new_cards=selection.selected_new,
        total_clips=len(written_mp3s),
        synthesized_clips=synthesized_count,
        cached_clips=cached_count,
        bundled_images=bundled_images,
        mp3_bytes=mp3_total_bytes,
        apkg_bytes=apkg_bytes,
        one_by_one_cards=selection.one_by_one_count,
        empty_audio_cards=selection.empty_audio_count,
        elapsed_seconds=elapsed,
        media_filenames=tuple(sorted(written_media)),
    )
