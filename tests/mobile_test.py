"""Unit, UI, and real end-to-end tests for Sprechkarte Prepare for Mobile.

Run with Anki's Python (uses disposable temporary collections and synthetic cards only):
    QT_QPA_PLATFORM=offscreen "$HOME/Library/Application Support/AnkiProgramFiles/.venv/bin/python" -m unittest tests/mobile_test.py -v
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PKG_DIR = ROOT / "sprechkarte"
if str(PKG_DIR) not in sys.path:
    sys.path.insert(0, str(PKG_DIR))

from decisions import Decisions
from mobile_extract import (
    DEFAULT_IGNORE,
    extract_side_text,
    extract_speech_lines,
    sanitize_card_html,
    select_upcoming_cards,
)
from mobile_export import (
    MODEL_NAME,
    ExportCancelled,
    build_preview,
    cache_voice,
    export_mobile_package,
    practice_deck_name,
    stable_deck_id,
    stable_media_name,
    stable_note_guid,
)

POCKET_PYTHON = os.environ.get("TEST_POCKET_PYTHON", str(Path.home() / "Library/Application Support/Sprechkarte/runtime-onnx-v1/bin/python"))
FFMPEG = os.environ.get("TEST_POCKET_FFMPEG", "/opt/homebrew/bin/ffmpeg")
FFPROBE = str(Path(FFMPEG).with_name("ffprobe"))


def _base_terms() -> dict[str, str]:
    lex = json.loads((ROOT / "sprechkarte/lexicon.json").read_text(encoding="utf-8"))["terms"]
    cfg = json.loads((ROOT / "sprechkarte/config.json").read_text(encoding="utf-8"))
    return lex | cfg["pronunciation"]


def _probe_mp3(path: Path) -> dict:
    """Verify compressed MP3 stream metadata via ffprobe (or ffmpeg fallback)."""
    if Path(FFPROBE).is_file():
        out = subprocess.check_output(
            [
                FFPROBE,
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=codec_name,channels,sample_rate:format=duration,size",
                "-of",
                "json",
                str(path),
            ],
            text=True,
        )
        data = json.loads(out)
        stream = data["streams"][0]
        fmt = data["format"]
        return {
            "codec": stream["codec_name"],
            "channels": int(stream["channels"]),
            "duration": float(fmt["duration"]),
            "size": int(fmt["size"]),
        }
    # Bundled FFmpeg has no ffprobe. Measure decoded samples and check the input.
    decoded = subprocess.run(
        [FFMPEG, "-hide_banner", "-i", str(path), "-ar", "24000", "-f", "s16le", "-"],
        capture_output=True, check=True,
    )
    source = decoded.stderr.split(b"Stream mapping:")[0]
    if b"Audio: mp3" not in source or b"mono" not in source:
        raise ValueError(f"Expected mono MP3: {source!r}")
    return {"codec": "mp3", "channels": 1, "duration": len(decoded.stdout) / 48000, "size": path.stat().st_size}


def _build_synthetic_collection(col_path: Path):
    """Create a disposable Anki collection with Basic, Cloze, One-by-One, and mixed queues."""
    from anki.collection import Collection

    col = Collection(str(col_path))
    did_root = col.decks.id("Medizin")
    did_sub = col.decks.id("Medizin::Innere")
    did_other = col.decks.id("Anatomie")
    col.decks.select(did_root)

    # Custom Ankizin-like One-by-One note type
    obo_model = col.models.new("ProjektAnki Demo")
    for fname in ("Text", "Antwort"):
        col.models.add_field(obo_model, col.models.new_field(fname))
    obo_tmpl = col.models.new_template("Karte 1")
    obo_tmpl["qfmt"] = (
        '<div id="header-container">Timer</div>'
        '<div id="container-content"><div id="text">{{Text}}</div></div>'
        '<div id="container-buttons">Quelle</div>'
    )
    obo_tmpl["afmt"] = (
        '<div id="header-container">Timer</div>'
        '<div id="container-content"><div id="text">'
        'Therapie: <span class="cloze one-by-one">'
        '<span class="cloze-replacer cloze-hint">[Th.]</span>'
        '<span class="cloze-hidden">{{Antwort}}</span></span>'
        '</div></div><div id="container-buttons">Quelle</div>'
    )
    col.models.add_template(obo_model, obo_tmpl)
    col.models.add(obo_model)
    obo_model = col.models.by_name("ProjektAnki Demo")

    basic = col.models.by_name("Basic")
    cloze = col.models.by_name("Cloze")

    # Add synthetic local image in source media
    png_1x1 = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
        b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    col.media.write_data("ekg_demo.png", png_1x1)

    today = int(col.sched.today)
    day_cutoff = int(col.sched.day_cutoff)

    # 1) Basic review card due today (with abbreviations, personal word, sound tag, image)
    n1 = col.new_note(basic)
    n1["Front"] = 'Welche Diagnostik bei V. a. TVT? [sound:old_orig.mp3] <img src="ekg_demo.png">'
    n1["Back"] = "Abdominale Myomabtragung und 5 mg/kg KG i.v."
    col.add_note(n1, did_root)
    c1_id = n1.card_ids()[0]
    col.db.execute("UPDATE cards SET type=2, queue=2, due=?, ivl=4 WHERE id=?", today, c1_id)

    # 2) Cloze note in subdeck with 2 sibling cards: c1 due tomorrow, c2 new
    n2 = col.new_note(cloze)
    n2["Text"] = "Bei {{c1::Myokardinfarkt::Di.}} gibt man {{c2::ASS::Wirkstoff}} 250 mg i.v."
    n2["Back Extra"] = "Akuttherapie"
    col.add_note(n2, did_sub)
    c2_ids = sorted(n2.card_ids(), key=lambda cid: col.get_card(cid).ord)
    col.db.execute("UPDATE cards SET type=2, queue=2, due=?, ivl=7 WHERE id=?", today + 1, c2_ids[0])
    # c2_ids[1] stays queue=0 (new)

    # 3) One-by-One card in intraday learning (queue=1, due soon)
    n3 = col.new_note(obo_model)
    n3["Text"] = 'Was ist die Therapie? <span class="cloze">[Th.]</span>'
    n3["Antwort"] = "Heparin 5000 IE s.c."
    col.add_note(n3, did_sub)
    c3_id = n3.card_ids()[0]
    col.db.execute(
        "UPDATE cards SET type=1, queue=1, due=? WHERE id=?",
        day_cutoff - 60,
        c3_id,
    )

    # 4) Future review card beyond due_days=1 (should be excluded at due_days=1)
    n4 = col.new_note(basic)
    n4["Front"] = "Zukunftskarte"
    n4["Back"] = "Erst in zehn Tagen fällig"
    col.add_note(n4, did_root)
    col.db.execute(
        "UPDATE cards SET type=2, queue=2, due=?, ivl=15 WHERE id=?",
        today + 10,
        n4.card_ids()[0],
    )

    # 5) Suspended & buried cards (must always be excluded)
    for front, queue in (("Ausgesetzt", -1), ("Zurückgestellt", -2)):
        nx = col.new_note(basic)
        nx["Front"] = front
        nx["Back"] = "Ignorieren"
        col.add_note(nx, did_root)
        col.db.execute("UPDATE cards SET queue=?, due=? WHERE id=?", queue, today, nx.card_ids()[0])

    # 6) Extra new cards in Medizin to test max_new bound
    for idx in range(3):
        nn = col.new_note(basic)
        nn["Front"] = f"Neue Karte {idx + 1}"
        nn["Back"] = f"Antwort {idx + 1}"
        col.add_note(nn, did_root)

    # 7) Card in unrelated deck Anatomie (must be excluded when selecting Medizin)
    no = col.new_note(basic)
    no["Front"] = "N. vagus"
    no["Back"] = "Zehnter Hirnnerv"
    col.add_note(no, did_other)
    col.db.execute("UPDATE cards SET type=2, queue=2, due=?, ivl=3 WHERE id=?", today, no.card_ids()[0])

    return col, did_root, did_sub


class TestMobileExtract(unittest.TestCase):
    def test_cloze_question_and_hints_match_read_js(self):
        gap = '<span class="cloze" data-cloze="Geheim">[...]</span>'
        for html in (
            f"Frage?<br>① {gap}<br>② {gap}",
            f"Frage?<br>1. {gap}, 2. {gap}",
            f"Frage?<ol><li>{gap}</li><li>{gap}</li></ol>",
        ):
            text, obo = extract_side_text(html, "question")
            self.assertEqual(" ".join(text.split()), "Frage? zwei Lücken")
            self.assertFalse(obo)

        # Hints and Ankizin prompt abbreviations
        group = '<span class="cloze" data-cloze="Geheim">[<b>Wirkstoffgruppe</b>]</span>'
        route = '<span class="cloze" data-cloze="i.v.">[Di.]</span>'
        text, _ = extract_side_text(f"{group} {route}", "question")
        self.assertEqual(
            " ".join(text.split()),
            "Lücke: Wirkstoffgruppe, Lücke: Diagnose oder Diagnostik",
        )
        self.assertNotIn("Geheim", text)
        joined, _ = extract_side_text(f"{group} und {route}", "question")
        self.assertEqual(" ".join(joined.split()), "Lücke: Wirkstoffgruppe und Lücke: Diagnose oder Diagnostik")

        # Dots/ellipsis/plain secret on question never leak answer
        for marker in ("...", "…", " ", ". . ."):
            t, _ = extract_side_text(f'<span class="cloze">[{marker}]</span>', "question")
            self.assertEqual(t, "Lücke")
        t_raw, _ = extract_side_text('<span class="cloze">Geheim</span>', "question")
        self.assertEqual(t_raw, "Lücke")

    def test_cloze_answer_revealed_and_one_by_one(self):
        # Standard cloze answer with <hr id="answer"> under cloze_only=True vs False
        html = (
            'Frage <span class="cloze-inactive">Alt</span> '
            '<span class="cloze"><b>Neu</b> eins</span> und '
            '<span class="cloze">Zwei</span>'
            '<div hidden><span class="cloze">Unsichtbar</span></div>'
            '<hr id="answer">Zusatz'
        )
        lines_only, _ = extract_speech_lines(html, "answer", {}, cloze_only=True)
        self.assertEqual(lines_only, ["Neu eins", "Zwei"])

        lines_full, _ = extract_speech_lines(html, "answer", {}, cloze_only=False)
        self.assertEqual(lines_full, ["Frage Alt Neu eins und Zwei", "Zusatz"])

        # Cloze with <hr id="answer"> and empty extra still reads full main text with context
        cloze_with_hr = 'Die Hauptstadt von Frankreich ist <span class="cloze">Paris</span>.<hr id="answer">'
        self.assertEqual(
            extract_speech_lines(cloze_with_hr, "answer", {}, cloze_only=True)[0],
            ["Paris"],
        )
        self.assertEqual(
            extract_speech_lines(cloze_with_hr, "answer", {}, cloze_only=False)[0],
            ["Die Hauptstadt von Frankreich ist Paris."],
        )

        # Standard built-in cloze without <hr id="answer">
        cloze_plain = 'Die Hauptstadt von Frankreich ist <span class="cloze">Paris</span>.'
        self.assertEqual(
            extract_speech_lines(cloze_plain, "answer", {}, cloze_only=True)[0],
            ["Paris"],
        )
        self.assertEqual(
            extract_speech_lines(cloze_plain, "answer", {}, cloze_only=False)[0],
            ["Die Hauptstadt von Frankreich ist Paris."],
        )

        # Cloze template repeating FrontSide before <hr id="answer"> and revealed cloze after it
        cloze_frontside = (
            'Die Hauptstadt von Frankreich ist <span class="cloze">[...]</span>.'
            '<hr id="answer">'
            'Die Hauptstadt von Frankreich ist <span class="cloze">Paris</span>.'
        )
        self.assertEqual(
            extract_speech_lines(cloze_frontside, "answer", {}, cloze_only=True)[0],
            ["Paris"],
        )
        self.assertEqual(
            extract_speech_lines(cloze_frontside, "answer", {}, cloze_only=False)[0],
            ["Die Hauptstadt von Frankreich ist Paris."],
        )

        # One-by-One answer must reveal all .cloze-hidden spans and ignore .cloze-replacer
        obo_html = (
            'Therapie: <span class="cloze one-by-one">'
            '<span class="cloze-replacer cloze-hint">[Th.]</span>'
            '<span class="cloze-hidden" style="display:none">Heparin 5000 IE s.c.</span>'
            "</span> und "
            '<span class="cloze one-by-one">'
            '<span class="cloze-replacer cloze-hint">[2]</span>'
            '<span class="cloze-hidden" hidden>Kompression</span>'
            "</span>"
        )
        q_text, q_obo = extract_side_text(obo_html, "question")
        self.assertEqual(" ".join(q_text.split()), "Therapie: Lücke: Therapie und Lücke: 2")
        self.assertNotIn("Heparin", q_text)
        self.assertNotIn("Kompression", q_text)
        self.assertTrue(q_obo)

        a_lines_only, a_obo = extract_speech_lines(obo_html, "answer", _base_terms(), cloze_only=True)
        self.assertTrue(a_obo)
        self.assertEqual(
            a_lines_only,
            ["Heparin 5000 internationale Einheiten subkutan", "Kompression"],
        )

        a_lines_full, a_obo_full = extract_speech_lines(obo_html, "answer", _base_terms(), cloze_only=False)
        self.assertTrue(a_obo_full)
        self.assertEqual(
            a_lines_full,
            ["Therapie: Heparin 5000 internationale Einheiten subkutan und Kompression"],
        )

    def test_separate_prompt(self):
        html = 'Was hilft?<br>Die Therapie ist <span class="cloze">Heparin</span>.'
        self.assertEqual(extract_speech_lines(html, "answer", {}, cloze_only=False)[0],
                         ["Die Therapie ist Heparin."])

    def test_basic_divider_projektanki_and_pronunciation_rules(self):
        # Basic card answer divider + pronunciation + units must stay identical in both modes
        basic_answer = "Frage [anki:play:q:0]<hr id=answer>5 mg/kg KG i.v.<br>Weiter."
        for mode in (True, False):
            lines, _ = extract_speech_lines(basic_answer, "answer", _base_terms(), cloze_only=mode)
            self.assertEqual(
                lines,
                ["5 Milligramm pro Kilogramm Körpergewicht intravenös", "Weiter."],
            )

        # Hidden cloze before #answer on a non-cloze card does not disable #answer divider
        hidden_cloze_basic = (
            'Vorderseite<div hidden><span class="cloze">Versteckt</span></div>'
            '<hr id="answer">Nur Rückseite'
        )
        for mode in (True, False):
            lines, _ = extract_speech_lines(hidden_cloze_basic, "answer", {}, cloze_only=mode)
            self.assertEqual(lines, ["Nur Rückseite"])

        # ProjektAnki root selection skips hidden #text and headers/buttons
        pa_html = (
            '<div id="header-container">Timer</div>'
            '<div id="container-content">'
            '<div hidden id="text">Versteckt</div>'
            '<div id="text">V. a. TVT</div>'
            "</div>"
            '<div id="container-buttons">Quelle</div>'
        )
        pa_lines, _ = extract_speech_lines(pa_html, "question", _base_terms())
        self.assertEqual(pa_lines, ["Verdacht auf tiefe Venenthrombose"])

    def test_sanitize_html_strips_scripts_sounds_and_reveals_back(self):
        q_html = (
            '<script>alert(1)</script>Frage [anki:play:q:0] [sound:old.mp3] '
            '<span class="cloze" data-cloze="Geheim">[Di.]</span> '
            '<img src="local_pic.png"> <img src="https://example.com/x.png">'
        )
        clean_q, media_q = sanitize_card_html(q_html, "question")
        self.assertNotIn("<script>", clean_q)
        self.assertNotIn("anki:play", clean_q)
        self.assertNotIn("old.mp3", clean_q)
        self.assertNotIn("data-cloze", clean_q)
        self.assertNotIn("Geheim", clean_q)
        self.assertEqual(media_q, ["local_pic.png"])
        self.assertNotIn("https://", clean_q)
        self.assertNotIn("Geheim", sanitize_card_html('<span class="cloze-hidden">Geheim</span>', "question")[0])

        a_html = (
            'Text <span class="cloze">'
            '<span class="cloze-replacer">[...]</span>'
            '<span class="cloze-hidden" hidden style="display:none; color:red">Antwort</span>'
            "</span>"
        )
        clean_a, _ = sanitize_card_html(a_html, "answer")
        self.assertNotIn("cloze-replacer", clean_a)
        self.assertNotIn("display:none", clean_a)
        self.assertIn("Antwort", clean_a)
        self.assertIn("cloze-revealed", clean_a)

    def test_stable_identifiers(self):
        self.assertEqual(practice_deck_name("Medizin::Innere"), "Sprechkarte Mobil::Medizin::Innere")
        self.assertEqual(
            practice_deck_name("Sprechkarte Mobil::Medizin"),
            "Sprechkarte Mobil::Medizin",
        )
        self.assertEqual(stable_deck_id("Sprechkarte Mobil::Medizin"), stable_deck_id("Sprechkarte Mobil::Medizin"))
        self.assertEqual(stable_note_guid("abc123", 0), stable_note_guid("abc123", 0))
        self.assertNotEqual(stable_note_guid("abc123", 0), stable_note_guid("abc123", 1))
        m1 = stable_media_name(("Hallo Welt",), speed=1.0)
        m2 = stable_media_name(("Hallo Welt",), speed=1.0)
        m3 = stable_media_name(("Hallo Welt",), speed=1.2)
        self.assertEqual(m1, m2)
        self.assertNotEqual(m1, m3)


class TestCardSelection(unittest.TestCase):
    def test_bounded_selection_and_read_only_source(self):
        with tempfile.TemporaryDirectory() as td:
            col_path = Path(td) / "src.anki2"
            col, did_root, _ = _build_synthetic_collection(col_path)
            try:
                before_notes = col.note_count()
                before_cards = col.card_count()

                sel = select_upcoming_cards(
                    col,
                    did_root,
                    due_days=1,
                    max_review=10,
                    max_new=2,
                    terms=_base_terms(),
                    cloze_only=True,
                )
                # Available review/learning in Medizin+subdeck within 1 day:
                # learning (n3) + today review (n1) + tomorrow review (n2 c1) = 3
                self.assertEqual(sel.total_available_review, 3)
                self.assertEqual(sel.selected_review, 3)
                # Available new in Medizin+subdeck: n2 c2 + 3 extra = 4, bounded to max_new=2
                self.assertEqual(sel.total_available_new, 4)
                self.assertEqual(sel.selected_new, 2)
                self.assertEqual(len(sel.cards), 5)
                self.assertEqual(sel.one_by_one_count, 1)

                # Learning card comes first, then today's review, then tomorrow's review, then new
                self.assertEqual([c.queue_kind for c in sel.cards], ["learning", "review", "review", "new", "new"])

                # Excluded cards never appear
                fronts = " ".join(c.front_html for c in sel.cards)
                self.assertNotIn("Zukunftskarte", fronts)
                self.assertNotIn("Ausgesetzt", fronts)
                self.assertNotIn("Zurückgestellt", fronts)
                self.assertNotIn("N. vagus", fronts)

                # Source collection untouched
                self.assertEqual(col.note_count(), before_notes)
                self.assertEqual(col.card_count(), before_cards)
            finally:
                col.close()

    def test_selection_both_reveal_modes(self):
        with tempfile.TemporaryDirectory() as td:
            col_path = Path(td) / "modes.anki2"
            col, did_root, _ = _build_synthetic_collection(col_path)
            try:
                sel_cloze = select_upcoming_cards(
                    col,
                    did_root,
                    due_days=1,
                    max_review=3,
                    max_new=1,
                    terms=_base_terms(),
                    cloze_only=True,
                )
                sel_full = select_upcoming_cards(
                    col,
                    did_root,
                    due_days=1,
                    max_review=3,
                    max_new=1,
                    terms=_base_terms(),
                    cloze_only=False,
                )
                self.assertTrue(sel_cloze.cloze_only)
                self.assertFalse(sel_full.cloze_only)
                self.assertEqual(len(sel_cloze.cards), 4)
                self.assertEqual(len(sel_full.cards), 4)

                by_key_cloze = {(c.note_guid, c.card_ord): c for c in sel_cloze.cards}
                by_key_full = {(c.note_guid, c.card_ord): c for c in sel_full.cards}
                self.assertEqual(set(by_key_cloze), set(by_key_full))

                # Question audio lines never depend on reveal mode
                for key in by_key_cloze:
                    self.assertEqual(by_key_cloze[key].question_lines, by_key_full[key].question_lines)

                # Order in synthetic collection: [learning OBO, review Basic, review Cloze c1, new Cloze c2]
                obo_c, basic_c, cloze1_c, cloze2_c = sel_cloze.cards
                obo_f, basic_f, cloze1_f, cloze2_f = sel_full.cards

                # Ordinary non-cloze Basic card stays identical
                self.assertEqual(basic_c.answer_lines, basic_f.answer_lines)

                # Cloze cards switch from revealed solution only -> full text with context
                self.assertEqual(cloze1_c.answer_lines, ("Myokardinfarkt",))
                self.assertEqual(
                    cloze1_f.answer_lines,
                    ("Bei Myokardinfarkt gibt man A Es Es 250 Milligramm intravenös", "Akuttherapie"),
                )
                self.assertEqual(cloze2_c.answer_lines, ("A Es Es",))
                self.assertEqual(cloze2_f.answer_lines, cloze1_f.answer_lines)

                # Static One-by-One reveals all in both modes, adding context in full-text mode
                self.assertEqual(
                    obo_c.answer_lines,
                    ("Heparin 5000 internationale Einheiten subkutan",),
                )
                self.assertEqual(
                    obo_f.answer_lines,
                    ("Therapie: Heparin 5000 internationale Einheiten subkutan",),
                )
            finally:
                col.close()


class TestEndToEndMobileExport(unittest.TestCase):
    def test_full_export_verify_mp3_import_repeat_and_cancel(self):
        self.assertTrue(Path(POCKET_PYTHON).is_file(), f"Missing Pocket Python: {POCKET_PYTHON}")
        self.assertTrue(Path(FFMPEG).is_file(), f"Missing FFmpeg: {FFMPEG}")

        from anki.collection import Collection, ImportAnkiPackageRequest

        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            src_path = td / "src.anki2"
            cache_dir = td / "cache"
            decisions_dir = td / "decisions"
            decisions_dir.mkdir()
            personal = Decisions(decisions_dir)
            personal.change(
                "Myomabtragung",
                None,
                {"state": "ok", "spoken": "Myom-Abtragung", "active": "Myom-Abtragung"},
            )

            col, did_root, _ = _build_synthetic_collection(src_path)
            try:
                src_note_count = col.note_count()
                src_card_count = col.card_count()

                sel1 = select_upcoming_cards(
                    col,
                    did_root,
                    due_days=1,
                    max_review=3,
                    max_new=1,
                    terms=_base_terms(),
                    personal=personal,
                    cloze_only=True,
                )
                self.assertEqual(len(sel1.cards), 4)
                # Confirm personal pronunciation rule took effect in extracted lines
                all_answer_lines = [line for c in sel1.cards for line in c.answer_lines]
                self.assertTrue(
                    any("Myom-Abtragung" in line for line in all_answer_lines),
                    all_answer_lines,
                )
                self.assertTrue(
                    any("Heparin 5000 internationale Einheiten subkutan" in line for line in all_answer_lines),
                    all_answer_lines,
                )

                # 1) End-to-end export with speed=1.2x and 48k MP3 compression
                apkg1 = td / "run1.apkg"
                progress_events = []
                res1 = export_mobile_package(
                    sel1,
                    apkg1,
                    python_path=POCKET_PYTHON,
                    ffmpeg_path=FFMPEG,
                    speed=1.2,
                    bitrate_kbps=48,
                    cache_dir=cache_dir,
                    on_progress=progress_events.append,
                )
                self.assertTrue(apkg1.is_file() and apkg1.stat().st_size > 1024)
                self.assertEqual(res1.exported_cards, 4)
                self.assertEqual(res1.synthesized_clips, res1.total_clips)
                self.assertEqual(res1.cached_clips, 0)
                self.assertEqual(res1.bundled_images, 1)
                self.assertEqual(res1.one_by_one_cards, 1)
                self.assertTrue(any(p.phase == "synthesizing" for p in progress_events))
                self.assertEqual(progress_events[-1].phase, "done")

                # Verify valid .apkg zip archive
                with zipfile.ZipFile(apkg1) as zf:
                    self.assertIn("media", zf.namelist())

                # Source collection completely untouched
                self.assertEqual(col.note_count(), src_note_count)
                self.assertEqual(col.card_count(), src_card_count)

                # 2) Import into brand-new disposable collection & verify audio + cards
                dst_path = td / "dst.anki2"
                dst = Collection(str(dst_path))
                try:
                    log1 = dst.import_anki_package(ImportAnkiPackageRequest(package_path=str(apkg1)))
                    self.assertEqual(len(log1.log.new), 4)
                    self.assertEqual(dst.note_count(), 4)
                    self.assertEqual(dst.card_count(), 4)

                    models = [m.name for m in dst.models.all_names_and_ids() if MODEL_NAME in m.name]
                    self.assertEqual(models, [MODEL_NAME])
                    decks = [d.name for d in dst.decks.all_names_and_ids() if "Sprechkarte Mobil" in d.name]
                    self.assertIn("Sprechkarte Mobil::Medizin", decks)

                    dst_media_dir = Path(dst.media.dir())
                    self.assertTrue((dst_media_dir / "ekg_demo.png").is_file())

                    verified_mp3s = 0
                    for nid in dst.find_notes(""):
                        note = dst.get_note(nid)
                        self.assertTrue(note.guid.startswith("skm_"))
                        self.assertRegex(note["FrontAudio"], r"^\[sound:skm_[0-9a-f]{16}\.mp3\]$")
                        self.assertRegex(note["BackAudio"], r"^\[sound:skm_[0-9a-f]{16}\.mp3\]$")
                        q_mp3 = note["FrontAudio"][7:-1]
                        a_mp3 = note["BackAudio"][7:-1]
                        self.assertNotEqual(q_mp3, a_mp3)
                        for fname in (q_mp3, a_mp3):
                            mp3_file = dst_media_dir / fname
                            self.assertTrue(mp3_file.is_file(), fname)
                            meta = _probe_mp3(mp3_file)
                            self.assertEqual(meta["codec"], "mp3")
                            self.assertEqual(meta["channels"], 1)
                            self.assertGreater(meta["duration"], 0.2)
                            self.assertGreater(meta["size"], 500)
                            verified_mp3s += 1

                        # Confirm back template renders only BackAudio (never replays FrontAudio)
                        card = dst.get_card(note.card_ids()[0])
                        ro = card.render_output()
                        self.assertEqual(len(ro.question_av_tags), 1)
                        self.assertEqual(len(ro.answer_av_tags), 1)
                        self.assertEqual(ro.question_av_tags[0].filename, q_mp3)
                        self.assertEqual(ro.answer_av_tags[0].filename, a_mp3)
                        # Confirm original sound tag was stripped
                        self.assertNotIn("old_orig.mp3", ro.question_text)

                    self.assertEqual(verified_mp3s, 8)

                    # 3) Repeat export (unchanged): 100% cache hit & stable identifiers on re-import
                    apkg2 = td / "run2_cached.apkg"
                    res2 = export_mobile_package(
                        sel1,
                        apkg2,
                        python_path=POCKET_PYTHON,
                        ffmpeg_path=FFMPEG,
                        speed=1.2,
                        bitrate_kbps=48,
                        cache_dir=cache_dir,
                    )
                    self.assertEqual(res2.synthesized_clips, 0)
                    self.assertEqual(res2.cached_clips, res2.total_clips)
                    self.assertEqual(res2.media_filenames, res1.media_filenames)

                    log2 = dst.import_anki_package(ImportAnkiPackageRequest(package_path=str(apkg2)))
                    self.assertEqual(len(log2.log.new), 0)
                    self.assertEqual(dst.note_count(), 4)
                    self.assertEqual(
                        [m.name for m in dst.models.all_names_and_ids() if MODEL_NAME in m.name],
                        [MODEL_NAME],
                    )

                    # 4) Repeat export after personal pronunciation update -> updates in place!
                    time.sleep(1.1)  # ensure newer note mtime for default IF_NEWER import
                    personal.change(
                        "Myomabtragung",
                        {"state": "ok", "spoken": "Myom-Abtragung", "active": "Myom-Abtragung"},
                        {"state": "ok", "spoken": "Myom Abtragung neu", "active": "Myom Abtragung neu"},
                    )
                    sel3 = select_upcoming_cards(
                        col,
                        did_root,
                        due_days=1,
                        max_review=3,
                        max_new=1,
                        terms=_base_terms(),
                        personal=personal,
                        cloze_only=True,
                    )
                    apkg3 = td / "run3_updated.apkg"
                    res3 = export_mobile_package(
                        sel3,
                        apkg3,
                        python_path=POCKET_PYTHON,
                        ffmpeg_path=FFMPEG,
                        speed=1.2,
                        bitrate_kbps=48,
                        cache_dir=cache_dir,
                    )
                    # Only the 1 changed answer clip should be synthesized; the other 7 are cached!
                    self.assertEqual(res3.synthesized_clips, 1)
                    self.assertEqual(res3.cached_clips, res3.total_clips - 1)

                    old_back_audios = {
                        dst.get_note(nid).guid: dst.get_note(nid)["BackAudio"]
                        for nid in dst.find_notes("")
                    }

                    log3 = dst.import_anki_package(ImportAnkiPackageRequest(package_path=str(apkg3)))
                    self.assertEqual(len(log3.log.new), 0)
                    self.assertGreaterEqual(len(log3.log.updated), 1)
                    self.assertEqual(dst.note_count(), 4)
                    self.assertEqual(
                        [m.name for m in dst.models.all_names_and_ids() if MODEL_NAME in m.name],
                        [MODEL_NAME],
                    )
                    new_back_audios = {
                        dst.get_note(nid).guid: dst.get_note(nid)["BackAudio"]
                        for nid in dst.find_notes("")
                    }
                    changed_guids = [
                        g for g in old_back_audios if old_back_audios[g] != new_back_audios[g]
                    ]
                    self.assertEqual(len(changed_guids), 1)
                    updated_mp3 = new_back_audios[changed_guids[0]][7:-1]
                    self.assertTrue((dst_media_dir / updated_mp3).is_file())
                    self.assertEqual(_probe_mp3(dst_media_dir / updated_mp3)["codec"], "mp3")

                    # 4b) Switch reveal mode to cloze_only=False -> no stale cache,
                    # updates cloze/OBO audio in place without duplicate notes, preserves Basic audio!
                    time.sleep(1.1)
                    sel_full = select_upcoming_cards(
                        col,
                        did_root,
                        due_days=1,
                        max_review=3,
                        max_new=1,
                        terms=_base_terms(),
                        personal=personal,
                        cloze_only=False,
                    )
                    apkg4 = td / "run4_full_text.apkg"
                    res4 = export_mobile_package(
                        sel_full,
                        apkg4,
                        python_path=POCKET_PYTHON,
                        ffmpeg_path=FFMPEG,
                        speed=1.2,
                        bitrate_kbps=48,
                        cache_dir=cache_dir,
                    )
                    # 4 questions + 1 Basic answer hit cache; 2 new full-text clips (OBO + deduplicated Cloze)
                    self.assertEqual(res4.synthesized_clips, 2)
                    self.assertEqual(res4.cached_clips, 5)
                    self.assertEqual(res4.total_clips, 7)

                    before_front = {
                        dst.get_note(nid).guid: dst.get_note(nid)["FrontAudio"]
                        for nid in dst.find_notes("")
                    }
                    before_back = {
                        dst.get_note(nid).guid: dst.get_note(nid)["BackAudio"]
                        for nid in dst.find_notes("")
                    }
                    basic_guid = stable_note_guid(sel_full.cards[1].note_guid, sel_full.cards[1].card_ord)
                    cloze1_guid = stable_note_guid(sel_full.cards[2].note_guid, sel_full.cards[2].card_ord)
                    cloze1_old_dur = _probe_mp3(dst_media_dir / before_back[cloze1_guid][7:-1])["duration"]

                    log4 = dst.import_anki_package(ImportAnkiPackageRequest(package_path=str(apkg4)))
                    self.assertEqual(len(log4.log.new), 0)
                    self.assertGreaterEqual(len(log4.log.updated), 3)
                    self.assertEqual(dst.note_count(), 4)
                    self.assertEqual(dst.card_count(), 4)
                    self.assertEqual(
                        [m.name for m in dst.models.all_names_and_ids() if MODEL_NAME in m.name],
                        [MODEL_NAME],
                    )
                    after_front = {
                        dst.get_note(nid).guid: dst.get_note(nid)["FrontAudio"]
                        for nid in dst.find_notes("")
                    }
                    after_back = {
                        dst.get_note(nid).guid: dst.get_note(nid)["BackAudio"]
                        for nid in dst.find_notes("")
                    }
                    self.assertEqual(before_front, after_front)
                    self.assertEqual(before_back[basic_guid], after_back[basic_guid])
                    changed_mode_guids = [g for g in before_back if before_back[g] != after_back[g]]
                    self.assertEqual(len(changed_mode_guids), 3)
                    self.assertNotIn(basic_guid, changed_mode_guids)
                    for g in changed_mode_guids:
                        mp3_name = after_back[g][7:-1]
                        self.assertTrue((dst_media_dir / mp3_name).is_file(), mp3_name)
                        self.assertEqual(_probe_mp3(dst_media_dir / mp3_name)["codec"], "mp3")
                    cloze1_new_dur = _probe_mp3(dst_media_dir / after_back[cloze1_guid][7:-1])["duration"]
                    self.assertGreater(cloze1_new_dur, cloze1_old_dur)

                    # 4c) Switching back to cloze_only=True hits cache and updates back in place
                    time.sleep(1.1)
                    apkg5 = td / "run5_back_to_cloze_only.apkg"
                    res5 = export_mobile_package(
                        sel3,
                        apkg5,
                        python_path=POCKET_PYTHON,
                        ffmpeg_path=FFMPEG,
                        speed=1.2,
                        bitrate_kbps=48,
                        cache_dir=cache_dir,
                    )
                    self.assertEqual(res5.synthesized_clips, 0)
                    self.assertEqual(res5.cached_clips, res5.total_clips)
                    log5 = dst.import_anki_package(ImportAnkiPackageRequest(package_path=str(apkg5)))
                    self.assertEqual(len(log5.log.new), 0)
                    self.assertEqual(dst.note_count(), 4)
                    restored_back = {
                        dst.get_note(nid).guid: dst.get_note(nid)["BackAudio"]
                        for nid in dst.find_notes("")
                    }
                    self.assertEqual(restored_back, before_back)
                finally:
                    dst.close()

                # 5) Cancellation during live synthesis leaves no partial .apkg behind
                cancel_event = threading.Event()
                apkg_cancelled = td / "cancelled.apkg"

                def trigger_cancel(prog):
                    if prog.phase == "synthesizing":
                        cancel_event.set()

                with self.assertRaises(ExportCancelled):
                    export_mobile_package(
                        sel1,
                        apkg_cancelled,
                        python_path=POCKET_PYTHON,
                        ffmpeg_path=FFMPEG,
                        speed=1.0,
                        bitrate_kbps=48,
                        cache_dir=None,  # force fresh synthesis
                        cancel_event=cancel_event,
                        on_progress=trigger_cancel,
                    )
                self.assertFalse(apkg_cancelled.exists())
                self.assertFalse(apkg_cancelled.with_name(apkg_cancelled.name + ".part").exists())
            finally:
                col.close()


class TestMobileDialogUI(unittest.TestCase):
    def test_open_mobile_preview_non_blocking_and_cancel(self):
        from types import SimpleNamespace
        import aqt
        from anki.collection import Collection, ImportAnkiPackageRequest
        from PyQt6.QtWidgets import QApplication, QCheckBox, QMainWindow
        from PyQt6.QtTest import QTest

        app = QApplication.instance() or QApplication(["test"])
        _ = app
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        cfg = json.loads((ROOT / "sprechkarte/config.json").read_text(encoding="utf-8"))
        cfg.update(python=POCKET_PYTHON, ffmpeg=FFMPEG)
        stored = cfg.copy()

        def save_config(_, values):
            stored.clear()
            stored.update(values)

        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            src_path = td / "ui_src.anki2"
            col, did_root, _ = _build_synthetic_collection(src_path)
            mw = QMainWindow()
            mw.col = col
            mw.state = "deckBrowser"
            mw.addonManager = SimpleNamespace(
                getConfig=lambda _: stored.copy(),
                writeConfig=save_config,
                setConfigAction=lambda *_: None,
            )
            aqt.mw = mw
            import sprechkarte as sk
            sk.cfg.clear()
            sk.cfg.update(cfg)
            from sprechkarte import mobile as sk_mobile
            from sprechkarte.mobile import (
                REVEAL_MODE_CLOZE_ONLY,
                REVEAL_MODE_FULL_TEXT,
                open_mobile,
                sync_reveal_mode,
            )

            personal = Decisions(td / "decisions")
            terms = _base_terms()
            try:
                # Safe no-op when no dialog is open yet
                sync_reveal_mode()

                dlg = open_mobile(mw, sk.cfg, personal, terms)
                dlg.cache_dir = td / "ui_cache"
                dlg.refresh_preview()

                # No independent cloze_only checkbox; informative display follows shared desktop cfg
                self.assertFalse(hasattr(dlg, "cloze_only"))
                checkbox_texts = [cb.text() for cb in dlg.findChildren(QCheckBox)]
                self.assertFalse(any("Lücken" in txt for txt in checkbox_texts), checkbox_texts)
                self.assertEqual(dlg.reveal_mode_label.text(), REVEAL_MODE_CLOZE_ONLY)
                self.assertIn("Einstellungen", dlg.reveal_mode_hint.text())
                self.assertTrue(dlg.selection.cloze_only)

                # Defaults to current deck ("Medizin") and shows accurate preview counts
                self.assertEqual(dlg.deck_combo.currentText(), "Medizin")
                self.assertIn("7 Karten ausgewählt", dlg.preview_main.text())
                self.assertIn("schrittweisem Aufdecken", dlg.preview_notice.text())

                # Missing cloze_only key defaults to True (Nur aufgedeckte Lücken)
                sk.cfg.pop("cloze_only", None)
                sync_reveal_mode()
                self.assertEqual(dlg.reveal_mode_label.text(), REVEAL_MODE_CLOZE_ONLY)
                self.assertTrue(dlg.selection.cloze_only)
                sk.cfg["cloze_only"] = True

                # Updating limits refreshes preview live (1 review card = One-by-One learning card)
                dlg.max_review.setValue(1)
                dlg.max_new.setValue(0)
                self.assertIn("1 Karte ausgewählt", dlg.preview_main.text())
                self.assertEqual(
                    dlg.selection.cards[0].answer_lines,
                    ("Heparin 5000 internationale Einheiten subkutan",),
                )

                # Export runs non-blocking on background thread in cloze_only=True mode
                out_apkg = td / "ui_export_cloze_only.apkg"
                dlg.output_edit.setText(str(out_apkg))
                dlg.custom_output_chosen = True
                self.assertTrue(dlg.start_export())
                self.assertTrue(dlg.is_running())

                # Verify Qt event loop stays responsive while worker runs
                ticks = 0
                deadline = time.monotonic() + 60.0
                while dlg.is_running() and time.monotonic() < deadline:
                    QTest.qWait(50)
                    ticks += 1
                self.assertGreater(ticks, 1, "Dialog should run asynchronously without blocking UI")
                self.assertIsNotNone(dlg.last_result, dlg.status_label.text())
                self.assertTrue(out_apkg.is_file())
                self.assertEqual(dlg.last_result.exported_cards, 1)
                self.assertIn("aus Zwischenspeicher", dlg.preview_detail.text())

                # Switching shared desktop setting via apply_settings refreshes dialog & preview live
                sk.apply_settings({"cloze_only": False})
                self.assertEqual(dlg.reveal_mode_label.text(), REVEAL_MODE_FULL_TEXT)
                self.assertFalse(dlg.selection.cloze_only)
                self.assertEqual(
                    dlg.selection.cards[0].answer_lines,
                    ("Therapie: Heparin 5000 internationale Einheiten subkutan",),
                )
                # Changed answer clip must no longer be treated as cached (1 neu, 1 aus Zwischenspeicher)
                self.assertIn("1 neu, 1 aus Zwischenspeicher", dlg.preview_detail.text())

                # Re-export in full-text mode produces updated BackAudio matching full-text lines
                out_full = td / "ui_export_full_text.apkg"
                dlg.output_edit.setText(str(out_full))
                self.assertTrue(dlg.start_export())
                deadline = time.monotonic() + 60.0
                while dlg.is_running() and time.monotonic() < deadline:
                    QTest.qWait(50)
                self.assertIsNotNone(dlg.last_result, dlg.status_label.text())
                self.assertEqual(dlg.last_result.synthesized_clips, 1)
                self.assertEqual(dlg.last_result.cached_clips, 1)

                expected_full_mp3 = stable_media_name(
                    ("Therapie: Heparin 5000 internationale Einheiten subkutan",),
                    voice=cache_voice(POCKET_PYTHON),
                    speed=float(dlg.speed.value()),
                    bitrate_kbps=int(dlg.bitrate.currentData()),
                )
                verify_col = Collection(str(td / "ui_verify.anki2"))
                try:
                    verify_col.import_anki_package(ImportAnkiPackageRequest(package_path=str(out_full)))
                    self.assertEqual(verify_col.note_count(), 1)
                    note = verify_col.get_note(verify_col.find_notes("")[0])
                    self.assertEqual(note["BackAudio"], f"[sound:{expected_full_mp3}]")
                finally:
                    verify_col.close()

                # Switching back via apply_settings restores cloze_only=True label & preview
                sk.apply_settings({"cloze_only": True})
                self.assertEqual(dlg.reveal_mode_label.text(), REVEAL_MODE_CLOZE_ONLY)
                self.assertTrue(dlg.selection.cloze_only)
                self.assertIn("0 neu, 2 aus Zwischenspeicher", dlg.preview_detail.text())

                # Test interactive Cancel from GUI on uncached multi-card export
                dlg.max_review.setValue(3)
                dlg.max_new.setValue(1)
                dlg.use_cache.setChecked(False)
                out_cancel = td / "ui_cancelled.apkg"
                dlg.output_edit.setText(str(out_cancel))
                self.assertTrue(dlg.start_export())
                QTest.qWait(150)
                dlg.cancel_btn.click()
                deadline = time.monotonic() + 20.0
                while dlg.is_running() and time.monotonic() < deadline:
                    QTest.qWait(50)
                self.assertFalse(dlg.is_running())
                self.assertIn("abgebrochen", dlg.status_label.text().lower())
                self.assertFalse(out_cancel.exists())

                dlg.close()
                # Safe no-op after dialog is closed
                sk_mobile.sync_reveal_mode()
            finally:
                col.close()
                sk.reader.close()


if __name__ == "__main__":
    unittest.main()
