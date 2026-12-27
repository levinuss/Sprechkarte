"""Idempotent ProjektAnkiCloze template installer and card-key contract for Sprechkarte iOS.

Installs a minimal, single-quote-only loader inside ProjektAnkiCloze's
``CUSTOM SCRIPT INSERTION`` slots (front and back) and copies ``mobile_player.js``
to ``_sprechkarte_player.js`` in the collection media directory.

Design guarantees:
- Zero schema changes, zero note edits, zero ``notes.mod`` mutations.
- Preserves all existing user customizations inside and outside custom script slots.
- Strictly single-quoted inside custom script slots to survive Ankizin Notetypes'
  double-quote escaping bug on notetype updates.
- Writes a timestamped JSON backup of the original notetype before any modification.
- Strict no-op (no model save, no backup, no file write) when already up to date.
- Python ``card_key(raw_text, ordinal)`` matches ``SprechkartePlayer.cardKey`` in JS
  bit-for-bit across formatting, entities, hints, siblings, and One-by-One cards.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import unicodedata
import uuid

MODEL_NAME = "ProjektAnkiCloze"
PLAYER_MEDIA_FILENAME = "_sprechkarte_player.js"
INDEX_MEDIA_FILENAME = "_sprechkarte_index.js"
KEY_VERSION = "v1"
KEY_HEX_LEN = 16

SNIPPET_START = "<!-- sprechkarte-mobile:start -->"
SNIPPET_END = "<!-- sprechkarte-mobile:end -->"

_PLAYER_SOURCE_PATH = Path(__file__).resolve().parent / "mobile_player.js"

# Matches Ankizin Notetypes' custom_scripts_front / custom_scripts_back slot.
_SLOT_RE = re.compile(
    r"(<!-- ############ DO NOT DELETE ############# -->\r?\n"
    r"<!-- ~~~~~~~~~CUSTOM SCRIPT INSERTION~~~~~~~~ -->\r?\n)"
    r"([\s\S]*?)"
    r"(\r?\n<!-- ############ DO NOT DELETE ############# -->)"
)

_BLOCK_RE = re.compile(
    re.escape(SNIPPET_START) + r"[\s\S]*?" + re.escape(SNIPPET_END)
)

_SOUND_PLACEHOLDER_RE = re.compile(r"\[(?:sound|anki:play):[^\]]+\]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u2060]")
_WHITESPACE_RE = re.compile(r"[\s\u00a0]+")
_SKIP_TAGS = frozenset({"script", "style", "noscript", "template"})


@dataclass(frozen=True)
class TemplateOpResult:
    """Result summary for ``install_player`` and ``remove_player``."""

    changed: bool
    template_changed: bool
    player_changed: bool
    backup_path: Path | None
    player_path: Path


class _PlainTextExtractor(HTMLParser):
    """Extract textContent matching browser ``<template>.content`` text extraction."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_stack: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l in _SKIP_TAGS:
            self._skip_stack.append(tag_l)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        for idx in range(len(self._skip_stack) - 1, -1, -1):
            if self._skip_stack[idx] == tag_l:
                del self._skip_stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if not self._skip_stack and data:
            self._parts.append(data)

    def get_text(self) -> str:
        return "".join(self._parts)


def canonical_text(raw_text: str) -> str:
    """Convert raw Anki field HTML (``note['Text']``) to canonical plain text.

    Matches the exact DOM extraction performed on ``<template id='sk-text-src'>{{Text}}</template>``
    by ``sprechkarte/mobile_player.js``.
    """
    if not raw_text:
        return ""
    parser = _PlainTextExtractor()
    parser.feed(str(raw_text))
    parser.close()
    text = parser.get_text()
    text = _SOUND_PLACEHOLDER_RE.sub("", text)
    text = _ZERO_WIDTH_RE.sub("", text)
    text = unicodedata.normalize("NFC", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text


def card_key(raw_text: str, ordinal: int) -> str:
    """Compute the deterministic card lookup key from raw ``note['Text']`` and 0-based ``card.ord``.

    Args:
        raw_text: Raw HTML stored in ``note['Text']``.
        ordinal: Zero-based cloze card ordinal (``card.ord``, e.g. ``0`` for ``c1``).

    Returns:
        16-character lowercase hex SHA-256 prefix shared with ``mobile_player.js``.
    """
    if isinstance(ordinal, bool) or not isinstance(ordinal, int) or ordinal < 0:
        raise ValueError(f"ordinal must be a non-negative integer, got {ordinal!r}")
    canon = canonical_text(raw_text)
    payload = f"{KEY_VERSION}\x1f{ordinal}\x1f{canon}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:KEY_HEX_LEN]


def build_loader_snippet(side: str) -> str:
    """Build the single-quote-only template loader block for ``'q'`` (front) or ``'a'`` (back)."""
    if side not in ("q", "a"):
        raise ValueError(f"side must be 'q' or 'a', got {side!r}")
    # Strictly single quotes only (no double quotes) so Ankizin Notetypes'
    # LineEditSetting._set_setting_value (which escapes '"') never corrupts it.
    # Filenames are assembled via String.fromCharCode(95) ('_') to prevent Anki's
    # .apkg exporter from treating them as literal template media references.
    snippet = (
        f"{SNIPPET_START}\n"
        "<template id='sk-text-src' data-no-speech='true'>{{Text}}</template>\n"
        "<script id='sk-mobile-loader'>\n"
        "(function(){\n"
        "  var r=document.documentElement,b=document.body;\n"
        "  var cl=((r&&r.className)||'')+' '+((b&&b.className)||'');\n"
        "  if(!/\\b(?:iphone|ipad)\\b/i.test(cl)||/\\bandroid\\b/i.test(cl)||typeof window.pycmd!=='undefined'){return;}\n"
        "  var L=window.__skMobileLoader||(window.__skMobileLoader={gen:0,idx:0,pl:0,pending:null,advance:null});\n"
        "  var gen=++L.gen;\n"
        "  if(window.SprechkartePlayer&&typeof window.SprechkartePlayer.teardown==='function'){\n"
        "    try{window.SprechkartePlayer.teardown();}catch(e){}\n"
        "  }\n"
        "  var cs=document.currentScript;\n"
        "  var tpl=cs&&cs.previousElementSibling&&cs.previousElementSibling.tagName==='TEMPLATE'\n"
        "    ?cs.previousElementSibling:document.getElementById('sk-text-src');\n"
        f"  L.pending={{side:'{side}',gen:gen,tpl:tpl,ready:false,mounted:false}};\n"
        "  function loadJs(name,onOk,onErr){\n"
        "    var s=document.createElement('script');\n"
        "    s.async=true;\n"
        "    s.src=String.fromCharCode(95)+name;\n"
        "    s.onload=function(){if(s.parentNode){s.parentNode.removeChild(s);}onOk();};\n"
        "    s.onerror=function(){if(s.parentNode){s.parentNode.removeChild(s);}onErr();};\n"
        "    (document.head||document.documentElement).appendChild(s);\n"
        "  }\n"
        "  L.advance=function(){\n"
        "    var p=L.pending;\n"
        "    if(!p||p.gen!==L.gen){return;}\n"
        "    if(!window.SprechkarteIndex){\n"
        "      if(L.idx===0){\n"
        "        L.idx=1;\n"
        "        loadJs('sprechkarte_index.js',function(){L.idx=2;L.advance();},function(){L.idx=-1;});\n"
        "      }\n"
        "      return;\n"
        "    }\n"
        "    if(!window.SprechkartePlayer){\n"
        "      if(L.pl===0){\n"
        "        L.pl=1;\n"
        "        loadJs('sprechkarte_player.js',function(){L.pl=2;L.advance();},function(){L.pl=-1;});\n"
        "      }\n"
        "      return;\n"
        "    }\n"
        "    if(p.ready&&!p.mounted){\n"
        "      p.mounted=true;\n"
        "      try{window.SprechkartePlayer.mount(p);}catch(e){}\n"
        "    }\n"
        "  };\n"
        "  L.advance();\n"
        "  function markReady(){\n"
        "    if(L.gen!==gen){return;}\n"
        "    if(L.pending&&L.pending.gen===gen){L.pending.ready=true;}\n"
        "    L.advance();\n"
        "  }\n"
        "  if(document.readyState==='loading'){\n"
        "    document.addEventListener('DOMContentLoaded',function(){setTimeout(markReady,0);},{once:true});\n"
        "  }else{\n"
        "    setTimeout(markReady,0);\n"
        "  }\n"
        "})();\n"
        "</script>\n"
        f"{SNIPPET_END}"
    )
    assert '"' not in snippet, "Template snippet must not contain double quotes"
    return snippet


def _upsert_slot(template_html: str, snippet: str) -> str:
    match = _SLOT_RE.search(template_html)
    if match is None:
        raise ValueError(
            "Template does not contain Ankizin CUSTOM SCRIPT INSERTION markers."
        )
    prefix, body, suffix = match.group(1), match.group(2), match.group(3)
    if _BLOCK_RE.search(body):
        new_body = _BLOCK_RE.sub(lambda _: snippet, body, count=1)
    elif not body.strip():
        new_body = snippet
    else:
        sep = "" if body.endswith("\n") else ("\r\n" if "\r\n" in prefix else "\n")
        new_body = body + sep + snippet
    return template_html[: match.start()] + prefix + new_body + suffix + template_html[match.end() :]


def _remove_from_slot(template_html: str) -> str:
    match = _SLOT_RE.search(template_html)
    if match is None:
        if not _BLOCK_RE.search(template_html):
            return template_html
        return _BLOCK_RE.sub("", template_html)
    prefix, body, suffix = match.group(1), match.group(2), match.group(3)
    blk = _BLOCK_RE.search(body)
    if blk is None:
        return template_html
    before = body[: blk.start()]
    after = body[blk.end() :]
    if before and after:
        if before.endswith("\r\n") and after.startswith("\r\n"):
            new_body = before + after[2:]
        elif before.endswith("\n") and after.startswith("\n"):
            new_body = before + after[1:]
        else:
            new_body = before + after
    elif before:
        if before.endswith("\r\n"):
            new_body = before[:-2]
        elif before.endswith("\n"):
            new_body = before[:-1]
        else:
            new_body = before
    elif after:
        if after.startswith("\r\n"):
            new_body = after[2:]
        elif after.startswith("\n"):
            new_body = after[1:]
        else:
            new_body = after
    else:
        new_body = "\n"
    if not new_body.strip():
        new_body = "\r\n" if "\r\n" in prefix else "\n"
    return template_html[: match.start()] + prefix + new_body + suffix + template_html[match.end() :]


def _default_backup_dir(col, media_dir: Path) -> Path:
    col_path = getattr(col, "path", None)
    if col_path:
        return Path(col_path).resolve().parent / "sprechkarte_backups"
    return Path(media_dir).resolve().parent / "sprechkarte_backups"


def _write_backup(model: dict, action: str, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", str(model.get("name", MODEL_NAME)))
    filename = f"{safe_name}_{action}_{ts}_{uuid.uuid4().hex[:6]}.json"
    out_path = backup_dir / filename
    payload = {
        "action": action,
        "timestamp_utc": ts,
        "model_name": model.get("name"),
        "model_id": model.get("id"),
        "model": model,
    }
    encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    tmp_path = backup_dir / f".{filename}.tmp"
    tmp_path.write_bytes(encoded)
    os.replace(tmp_path, out_path)
    return out_path


def _write_atomic(dst: Path, data: bytes) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.parent / f".{dst.name}.{uuid.uuid4().hex[:6]}.tmp"
    tmp.write_bytes(data)
    os.replace(tmp, dst)


def install_player(
    col,
    media_dir: Path,
    *,
    model_name: str = MODEL_NAME,
    backup_dir: Path | None = None,
) -> TemplateOpResult:
    """Idempotently install the Sprechkarte iOS loader on ``ProjektAnkiCloze``.

    - Edits only the front/back ``CUSTOM SCRIPT INSERTION`` slots using single quotes.
    - Preserves all existing customizations, fields, CSS, and note records.
    - Creates a JSON backup of the original notetype before writing any template change.
    - Copies ``sprechkarte/mobile_player.js`` to ``media_dir / '_sprechkarte_player.js'``.
    - Strict no-op if template and player file are already identical.
    """
    media_path = Path(media_dir)
    model = col.models.by_name(model_name)
    if model is None:
        raise LookupError(f"Notetype {model_name!r} not found in collection.")
    tmpls = model.get("tmpls") or []
    if not tmpls:
        raise ValueError(f"Notetype {model_name!r} has no card templates.")

    tmpl = tmpls[0]
    old_qfmt = tmpl.get("qfmt", "")
    old_afmt = tmpl.get("afmt", "")
    new_qfmt = _upsert_slot(old_qfmt, build_loader_snippet("q"))
    new_afmt = _upsert_slot(old_afmt, build_loader_snippet("a"))
    template_changed = (new_qfmt != old_qfmt) or (new_afmt != old_afmt)

    player_bytes = _PLAYER_SOURCE_PATH.read_bytes()
    player_dst = media_path / PLAYER_MEDIA_FILENAME
    player_changed = (not player_dst.is_file()) or (player_dst.read_bytes() != player_bytes)

    if not template_changed and not player_changed:
        return TemplateOpResult(
            changed=False,
            template_changed=False,
            player_changed=False,
            backup_path=None,
            player_path=player_dst,
        )

    backup_path: Path | None = None
    if template_changed:
        target_backup_dir = Path(backup_dir) if backup_dir is not None else _default_backup_dir(col, media_path)
        backup_path = _write_backup(model, "install", target_backup_dir)
        tmpl["qfmt"] = new_qfmt
        tmpl["afmt"] = new_afmt
        col.models.save(model)

    if player_changed:
        _write_atomic(player_dst, player_bytes)

    return TemplateOpResult(
        changed=True,
        template_changed=template_changed,
        player_changed=player_changed,
        backup_path=backup_path,
        player_path=player_dst,
    )


def remove_player(
    col,
    media_dir: Path,
    *,
    model_name: str = MODEL_NAME,
    backup_dir: Path | None = None,
) -> TemplateOpResult:
    """Idempotently remove the Sprechkarte iOS loader and ``_sprechkarte_player.js``.

    - Removes only the delimited Sprechkarte block from ``CUSTOM SCRIPT INSERTION``.
    - Preserves all other user scripts and customizations.
    - Creates a JSON backup before modifying the notetype.
    - Strict no-op when neither the template block nor ``_sprechkarte_player.js`` is present.
    """
    media_path = Path(media_dir)
    player_dst = media_path / PLAYER_MEDIA_FILENAME
    player_exists = player_dst.is_file()

    model = col.models.by_name(model_name)
    template_changed = False
    new_qfmt = ""
    new_afmt = ""
    tmpl = None
    if model is not None and (model.get("tmpls") or []):
        tmpl = model["tmpls"][0]
        old_qfmt = tmpl.get("qfmt", "")
        old_afmt = tmpl.get("afmt", "")
        new_qfmt = _remove_from_slot(old_qfmt)
        new_afmt = _remove_from_slot(old_afmt)
        template_changed = (new_qfmt != old_qfmt) or (new_afmt != old_afmt)

    if not template_changed and not player_exists:
        return TemplateOpResult(
            changed=False,
            template_changed=False,
            player_changed=False,
            backup_path=None,
            player_path=player_dst,
        )

    backup_path: Path | None = None
    if template_changed and model is not None and tmpl is not None:
        target_backup_dir = Path(backup_dir) if backup_dir is not None else _default_backup_dir(col, media_path)
        backup_path = _write_backup(model, "remove", target_backup_dir)
        tmpl["qfmt"] = new_qfmt
        tmpl["afmt"] = new_afmt
        col.models.save(model)

    if player_exists:
        player_dst.unlink(missing_ok=True)

    return TemplateOpResult(
        changed=True,
        template_changed=template_changed,
        player_changed=player_exists,
        backup_path=backup_path,
        player_path=player_dst,
    )
