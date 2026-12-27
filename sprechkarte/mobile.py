"""Opt-in 'Prepare for Mobile' prototype UI for Sprechkarte.

Provides open_mobile(mw, cfg, personal, terms) to export a bounded, offline
AnkiMobile-compatible .apkg practice copy with compressed German Jürgen Pocket TTS
MP3 audio without modifying original cards or blocking Anki's UI.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
import sys
import threading

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

if __package__:
    from .mobile_export import (
        DEFAULT_BITRATE_KBPS,
        DEFAULT_PREFIX,
        ExportCancelled,
        ExportProgress,
        ExportResult,
        build_preview,
        export_mobile_package,
    )
    from .mobile_extract import (
        DEFAULT_IGNORE,
        DeckSelection,
        list_decks,
        select_upcoming_cards,
    )
else:
    from mobile_export import (
        DEFAULT_BITRATE_KBPS,
        DEFAULT_PREFIX,
        ExportCancelled,
        ExportProgress,
        ExportResult,
        build_preview,
        export_mobile_package,
    )
    from mobile_extract import (
        DEFAULT_IGNORE,
        DeckSelection,
        list_decks,
        select_upcoming_cards,
    )

_active_dialog: "MobileDialog | None" = None

_DUE_HORIZONS = (
    (0, "Nur heute fällig"),
    (1, "Heute & morgen"),
    (3, "Nächste 3 Tage"),
    (7, "Nächste 7 Tage"),
    (14, "Nächste 14 Tage"),
)

_BITRATES = (
    (32, "32 kbit/s · sehr kompakt"),
    (48, "48 kbit/s · empfohlen"),
    (64, "64 kbit/s · höhere Qualität"),
)

REVEAL_MODE_CLOZE_ONLY = "Nur aufgedeckte Lücken"
REVEAL_MODE_FULL_TEXT = "Gesamten Text vorlesen"


def reveal_mode_label(cloze_only: bool) -> str:
    return REVEAL_MODE_CLOZE_ONLY if cloze_only else REVEAL_MODE_FULL_TEXT


def _muted(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    palette = label.palette()
    palette.setColor(label.foregroundRole(), palette.placeholderText().color())
    label.setPalette(palette)
    return label


def _slugify(name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9ÄÖÜäöüß]+", "-", name).strip("-")
    return (slug[:48] or "Stapel")


def _default_output_path(deck_name: str) -> Path:
    desktop = Path.home() / "Desktop"
    base = desktop if desktop.is_dir() else Path.home()
    return base / f"Sprechkarte-Hörstapel-{_slugify(deck_name)}.apkg"


def _default_cache_dir(cfg: dict, personal=None) -> Path | None:
    if personal is not None and getattr(personal, "path", None):
        return Path(personal.path).parent / "mobile_cache"
    py = cfg.get("python")
    if py:
        return Path(py).parent.parent.parent / "local" / "mobile_cache"
    return None


def _format_size(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f} MB".replace(".", ",")
    return f"{max(1, round(num_bytes / 1024))} KB"


@dataclass
class _JobState:
    lock: threading.Lock
    cancel: threading.Event
    progress: ExportProgress
    result: ExportResult | None = None
    error: str = ""
    cancelled: bool = False
    finished: bool = False


class MobileDialog(QDialog):
    """Non-blocking dialog to preview and export an offline AnkiMobile practice deck."""

    def __init__(self, mw, cfg: dict, personal, terms: dict[str, str], *, cache_dir: Path | None = None):
        super().__init__(mw)
        self.mw = mw
        self.cfg = cfg
        self.personal = personal
        self.terms = dict(terms or {})
        self.cache_dir = cache_dir if cache_dir is not None else _default_cache_dir(cfg, personal)
        self.selection: DeckSelection | None = None
        self.custom_output_chosen = False
        self.last_result: ExportResult | None = None
        self._job: _JobState | None = None
        self._thread: threading.Thread | None = None

        self.setWindowTitle("Sprechkarte · Hörstapel exportieren")
        self.setMinimumWidth(520)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(13)

        title = QLabel("Separaten Hörstapel erstellen (.apkg)")
        title.setStyleSheet("font-size: 18px; font-weight: 600")
        layout.addWidget(title)

        intro = _muted(
            "Die Datei enthält Kopien der ausgewählten Karten mit MP3-Aufnahmen. "
            "Nach dem Import lernst du mit einem eigenen Lernstand. Die Originalkarten bleiben unverändert."
        )
        layout.addWidget(intro)

        form = QFormLayout()
        form.setVerticalSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        layout.addLayout(form)

        self.deck_combo = QComboBox()
        form.addRow("Stapel", self.deck_combo)

        limits_row = QHBoxLayout()
        limits_row.setSpacing(10)
        self.max_review = QSpinBox()
        self.max_review.setRange(0, 300)
        self.max_review.setValue(25)
        self.max_review.setPrefix("Fällig: ")
        self.max_new = QSpinBox()
        self.max_new.setRange(0, 200)
        self.max_new.setValue(10)
        self.max_new.setPrefix("Neu: ")
        limits_row.addWidget(self.max_review)
        limits_row.addWidget(self.max_new)
        form.addRow("Kartenlimit", limits_row)

        self.due_horizon = QComboBox()
        for days, label in _DUE_HORIZONS:
            self.due_horizon.addItem(label, days)
        self.due_horizon.setCurrentIndex(1)  # Heute & morgen
        form.addRow("Zeitraum (Fällige)", self.due_horizon)

        audio_row = QHBoxLayout()
        audio_row.setSpacing(10)
        self.speed = QDoubleSpinBox()
        self.speed.setDecimals(1)
        self.speed.setRange(0.5, 2.0)
        self.speed.setSingleStep(0.1)
        self.speed.setSuffix(" ×")
        self.speed.setValue(max(0.5, min(2.0, float(cfg.get("speed", 1.0)))))
        self.bitrate = QComboBox()
        for kbps, label in _BITRATES:
            self.bitrate.addItem(label, kbps)
        self.bitrate.setCurrentIndex(1)  # 48 kbit/s
        audio_row.addWidget(self.speed)
        audio_row.addWidget(self.bitrate, 1)
        form.addRow("Tempo & MP3", audio_row)

        reveal_box = QVBoxLayout()
        reveal_box.setContentsMargins(0, 0, 0, 0)
        reveal_box.setSpacing(2)
        self.reveal_mode_label = QLabel()
        self.reveal_mode_label.setTextFormat(Qt.TextFormat.PlainText)
        self.reveal_mode_label.setWordWrap(True)
        self.reveal_mode_label.setStyleSheet("font-weight: 500")
        self.reveal_mode_hint = _muted(
            "Wird aus den Desktop-Einstellungen übernommen. "
            "Zum Ändern: Extras → Sprechkarte – Einstellungen …"
        )
        self.reveal_mode_hint.setTextFormat(Qt.TextFormat.PlainText)
        reveal_box.addWidget(self.reveal_mode_label)
        reveal_box.addWidget(self.reveal_mode_hint)
        form.addRow("Beim Aufdecken", reveal_box)

        self.use_cache = QCheckBox("Lokalen Audio-Zwischenspeicher für erneute Exporte nutzen")
        self.use_cache.setChecked(True)
        form.addRow(self.use_cache)

        out_row = QHBoxLayout()
        out_row.setSpacing(8)
        self.output_edit = QLineEdit()
        self.browse_btn = QPushButton("Speicherort …")
        self.browse_btn.clicked.connect(self._choose_output)
        out_row.addWidget(self.output_edit, 1)
        out_row.addWidget(self.browse_btn)
        form.addRow("Zieldatei", out_row)

        # Preview summary box
        self.preview_box = QFrame()
        self.preview_box.setFrameShape(QFrame.Shape.StyledPanel)
        preview_layout = QVBoxLayout(self.preview_box)
        preview_layout.setContentsMargins(12, 10, 12, 10)
        preview_layout.setSpacing(4)
        self.preview_main = QLabel()
        self.preview_main.setTextFormat(Qt.TextFormat.PlainText)
        self.preview_main.setWordWrap(True)
        self.preview_main.setStyleSheet("font-weight: 500")
        self.preview_detail = _muted()
        self.preview_detail.setTextFormat(Qt.TextFormat.PlainText)
        self.preview_notice = _muted()
        self.preview_notice.setTextFormat(Qt.TextFormat.PlainText)
        preview_layout.addWidget(self.preview_main)
        preview_layout.addWidget(self.preview_detail)
        preview_layout.addWidget(self.preview_notice)
        layout.addWidget(self.preview_box)

        # Progress area
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.hide()
        layout.addWidget(self.progress_bar)

        self.status_label = QLabel()
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status_label.hide()
        layout.addWidget(self.status_label)

        # Action buttons
        buttons = QHBoxLayout()
        self.reveal_btn = QPushButton("Im Finder zeigen")
        self.reveal_btn.clicked.connect(self._reveal_output)
        self.reveal_btn.hide()
        buttons.addWidget(self.reveal_btn)
        buttons.addStretch()
        self.cancel_btn = QPushButton("Schließen")
        self.cancel_btn.clicked.connect(self._on_cancel_clicked)
        buttons.addWidget(self.cancel_btn)
        self.export_btn = QPushButton("Hörstapel exportieren")
        self.export_btn.setDefault(True)
        self.export_btn.clicked.connect(self.start_export)
        buttons.addWidget(self.export_btn)
        layout.addLayout(buttons)

        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(100)
        self.poll_timer.timeout.connect(self._poll_job)

        self._populate_decks()

        self.deck_combo.currentIndexChanged.connect(self._on_deck_changed)
        self.max_review.valueChanged.connect(self.refresh_preview)
        self.max_new.valueChanged.connect(self.refresh_preview)
        self.due_horizon.currentIndexChanged.connect(self.refresh_preview)
        self.speed.valueChanged.connect(self.refresh_preview)
        self.bitrate.currentIndexChanged.connect(self.refresh_preview)
        self.use_cache.toggled.connect(self.refresh_preview)

        self._update_reveal_mode_ui()
        self.refresh_preview()

    def is_running(self) -> bool:
        return self._job is not None

    def _cloze_only(self) -> bool:
        return bool(self.cfg.get("cloze_only", True))

    def _update_reveal_mode_ui(self) -> None:
        self.reveal_mode_label.setText(reveal_mode_label(self._cloze_only()))

    def sync_reveal_mode(self) -> None:
        self._update_reveal_mode_ui()
        if not self.is_running():
            self.refresh_preview()

    def _populate_decks(self) -> None:
        self.deck_combo.blockSignals(True)
        self.deck_combo.clear()
        col = getattr(self.mw, "col", None)
        if col is not None:
            decks = list_decks(col)
            current_did = int(col.decks.get_current_id())
            selected_idx = 0
            for idx, (did, name) in enumerate(decks):
                self.deck_combo.addItem(name, did)
                if did == current_did:
                    selected_idx = idx
            if decks:
                self.deck_combo.setCurrentIndex(selected_idx)
                if not self.custom_output_chosen:
                    self.output_edit.setText(str(_default_output_path(decks[selected_idx][1])))
        self.deck_combo.blockSignals(False)

    def _on_deck_changed(self) -> None:
        deck_name = self.deck_combo.currentText()
        if deck_name and not self.custom_output_chosen:
            self.output_edit.setText(str(_default_output_path(deck_name)))
        self.refresh_preview()

    def _choose_output(self) -> None:
        current = self.output_edit.text().strip() or str(
            _default_output_path(self.deck_combo.currentText() or "Stapel")
        )
        chosen, _ = QFileDialog.getSaveFileName(
            self,
            "Hörstapel (.apkg) speichern",
            current,
            "Anki-Paket (*.apkg)",
        )
        if chosen:
            if not chosen.lower().endswith(".apkg"):
                chosen += ".apkg"
            self.custom_output_chosen = True
            self.output_edit.setText(chosen)

    def _effective_cache_dir(self) -> Path | None:
        return self.cache_dir if self.use_cache.isChecked() else None

    def _set_controls_enabled(self, enabled: bool) -> None:
        for widget in (
            self.deck_combo,
            self.max_review,
            self.max_new,
            self.due_horizon,
            self.speed,
            self.bitrate,
            self.use_cache,
            self.output_edit,
            self.browse_btn,
        ):
            widget.setEnabled(enabled)

    def refresh_preview(self) -> None:
        self._update_reveal_mode_ui()
        if self.is_running():
            return
        col = getattr(self.mw, "col", None)
        did = self.deck_combo.currentData()
        if col is None or did is None:
            self.selection = None
            self.preview_main.setText("Keine geöffnete Sammlung gefunden.")
            self.preview_detail.setText("")
            self.preview_notice.setText("")
            self.export_btn.setEnabled(False)
            return

        selection = select_upcoming_cards(
            col,
            int(did),
            due_days=int(self.due_horizon.currentData()),
            max_review=int(self.max_review.value()),
            max_new=int(self.max_new.value()),
            terms=self.terms,
            personal=self.personal,
            cloze_only=self._cloze_only(),
            question_selector=self.cfg.get("question_selector", "#qa"),
            answer_selector=self.cfg.get("answer_selector", "#qa"),
            ignore=self.cfg.get("ignore") or DEFAULT_IGNORE,
        )
        self.selection = selection
        summary = build_preview(
            selection,
            speed=float(self.speed.value()),
            bitrate_kbps=int(self.bitrate.currentData() or DEFAULT_BITRATE_KBPS),
            prefix=DEFAULT_PREFIX,
            cache_dir=self._effective_cache_dir(),
            python_path=self.cfg.get("python", ""),
        )

        if summary.selected_cards == 0:
            self.preview_main.setText("0 Karten ausgewählt")
            self.preview_detail.setText(
                f"Verfügbar im Zeitraum: {summary.total_available_review} fällig/lernen · "
                f"{summary.total_available_new} neu."
            )
            self.preview_notice.setText("Erhöhe die Kartenlimits oder wähle einen anderen Stapel.")
            self.export_btn.setEnabled(False)
            return

        card_word = "Karte" if summary.selected_cards == 1 else "Karten"
        self.preview_main.setText(
            f"{summary.selected_cards} {card_word} ausgewählt "
            f"({summary.selected_review} von {summary.total_available_review} fällig/lernen · "
            f"{summary.selected_new} von {summary.total_available_new} neu)"
        )
        cache_note = (
            f" ({summary.to_synthesize_clips} neu, {summary.cached_clips} aus Zwischenspeicher)"
            if summary.cached_clips
            else ""
        )
        size_str = _format_size(summary.estimated_mp3_kb * 1024)
        clip_word = "MP3-Clip" if summary.unique_clips == 1 else "MP3-Clips"
        self.preview_detail.setText(
            f"Zielstapel: {summary.practice_deck}\n"
            f"Audio: {summary.unique_clips} {clip_word}{cache_note} · ca. {size_str} · "
            f"Dauer ca. {summary.estimated_seconds} s"
        )
        notices = [
            "Hinweis: Lernfortschritt im Hörstapel bleibt getrennt von den Originalkarten."
        ]
        if summary.one_by_one_cards:
            notices.append(
                f"{summary.one_by_one_cards} Karte(n) mit schrittweisem Aufdecken werden auf "
                "der Rückseite vollständig vorgelesen."
            )
        if summary.empty_audio_cards:
            notices.append(
                f"{summary.empty_audio_cards} Karte(n) ohne lesbaren Text erhalten kein Audio."
            )
        if not summary.personal_ok:
            notices.append("Persönliches Aussprachelexikon nicht lesbar – Standardlexikon wird genutzt.")
        self.preview_notice.setText(" ".join(notices))
        self.export_btn.setEnabled(True)

    def start_export(self) -> bool:
        if self.is_running():
            return False
        self.refresh_preview()
        if not self.selection or not self.selection.cards:
            return False
        out_str = self.output_edit.text().strip()
        if not out_str:
            QMessageBox.warning(self, "Zieldatei", "Bitte einen Speicherort für die .apkg-Datei angeben.")
            return False
        out_path = Path(out_str)
        if out_path.suffix.lower() != ".apkg":
            out_path = out_path.with_suffix(".apkg")
            self.output_edit.setText(str(out_path))

        if out_path.exists() and QMessageBox.question(
            self, "Hörstapel ersetzen", f"Vorhandene Datei ersetzen?\n{out_path}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return False
        if self.selection is None or self.selection.cloze_only != self._cloze_only():
            self.refresh_preview()
        if not self.selection or not self.selection.cards:
            return False
        selection = self.selection
        speed = float(self.speed.value())
        bitrate = int(self.bitrate.currentData() or DEFAULT_BITRATE_KBPS)
        cache_dir = self._effective_cache_dir()
        python_path = str(self.cfg.get("python", ""))
        ffmpeg_path = str(self.cfg.get("ffmpeg", ""))

        job = _JobState(
            lock=threading.Lock(),
            cancel=threading.Event(),
            progress=ExportProgress("loading", 0, 0, "Export wird vorbereitet …"),
        )
        self._job = job
        self.last_result = None
        self._set_controls_enabled(False)
        self.export_btn.setEnabled(False)
        self.reveal_btn.hide()
        self.cancel_btn.setText("Abbrechen")
        self.cancel_btn.setEnabled(True)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.show()
        self.status_label.setText(job.progress.message)
        self.status_label.show()

        def on_progress(prog: ExportProgress) -> None:
            with job.lock:
                job.progress = prog

        def worker() -> None:
            try:
                res = export_mobile_package(
                    selection,
                    out_path,
                    python_path=python_path,
                    ffmpeg_path=ffmpeg_path,
                    speed=speed,
                    bitrate_kbps=bitrate,
                    prefix=DEFAULT_PREFIX,
                    cache_dir=cache_dir,
                    cancel_event=job.cancel,
                    on_progress=on_progress,
                )
            except ExportCancelled:
                with job.lock:
                    job.cancelled = True
                    job.finished = True
            except Exception as exc:
                with job.lock:
                    job.error = str(exc)
                    job.finished = True
            else:
                with job.lock:
                    job.result = res
                    job.finished = True

        self._thread = threading.Thread(target=worker, name="sprechkarte-mobile-export", daemon=True)
        self._thread.start()
        self.poll_timer.start()
        return True

    def cancel_export(self) -> None:
        if self._job is not None and not self._job.finished:
            self._job.cancel.set()
            self.cancel_btn.setEnabled(False)
            self.status_label.setText("Export wird abgebrochen …")

    def _on_cancel_clicked(self) -> None:
        if self.is_running():
            self.cancel_export()
        else:
            self.close()

    def _poll_job(self) -> None:
        job = self._job
        if job is None:
            self.poll_timer.stop()
            return
        with job.lock:
            prog = job.progress
            finished = job.finished
            cancelled = job.cancelled
            error = job.error
            result = job.result

        if not finished:
            if job.cancel.is_set():
                self.status_label.setText("Export wird abgebrochen …")
                self.progress_bar.setRange(0, 0)
            elif prog.phase == "synthesizing" and prog.total > 0:
                self.progress_bar.setRange(0, prog.total)
                self.progress_bar.setValue(min(prog.current, prog.total))
                self.status_label.setText(prog.message)
            else:
                self.progress_bar.setRange(0, 0)
                self.status_label.setText(prog.message)
            return

        self.poll_timer.stop()
        if self._thread is not None:
            self._thread.join(timeout=0.5)
            self._thread = None
        self._job = None

        self._set_controls_enabled(True)
        self.cancel_btn.setEnabled(True)
        self.cancel_btn.setText("Schließen")

        if cancelled:
            self.progress_bar.hide()
            self.status_label.setText("Export abgebrochen. Keine .apkg-Datei geschrieben.")
            self.refresh_preview()
        elif error:
            self.progress_bar.hide()
            self.status_label.setText(f"Fehler beim Export: {error}")
            self.refresh_preview()
        elif result is not None:
            self.last_result = result
            self.progress_bar.setRange(0, 1)
            self.progress_bar.setValue(1)
            secs = f"{result.elapsed_seconds:.1f}".replace(".", ",")
            self.status_label.setText(
                f"Fertig · {result.exported_cards} Karten, {result.total_clips} MP3-Clips "
                f"({_format_size(result.apkg_bytes)}) in {secs} s "
                f"gespeichert unter:\n{result.output_path}"
            )
            if sys.platform == "darwin":
                self.reveal_btn.show()
            self.refresh_preview()

    def _reveal_output(self) -> None:
        if self.last_result and self.last_result.output_path.exists() and sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(self.last_result.output_path)])

    def closeEvent(self, event) -> None:
        if self.is_running():
            self.cancel_export()
            event.ignore()
            return
        self.poll_timer.stop()
        global _active_dialog
        if _active_dialog is self:
            _active_dialog = None
        super().closeEvent(event)

    def reject(self) -> None:
        if self.is_running():
            self.cancel_export()
            return
        self.poll_timer.stop()
        global _active_dialog
        if _active_dialog is self:
            _active_dialog = None
        super().reject()


def sync_reveal_mode() -> None:
    """Refresh an open mobile export dialog after shared desktop cfg['cloze_only'] changes."""
    global _active_dialog
    if _active_dialog is None:
        return
    try:
        _active_dialog.sync_reveal_mode()
    except RuntimeError:
        _active_dialog = None


def open_mobile(mw, cfg, personal, terms):
    """Open (or focus) the opt-in Prepare for Mobile export dialog."""
    global _active_dialog
    if _active_dialog is not None:
        try:
            _active_dialog.cfg = cfg
            _active_dialog.personal = personal
            _active_dialog.terms = dict(terms or {})
            _active_dialog._update_reveal_mode_ui()
            if not _active_dialog.is_running():
                _active_dialog._populate_decks()
                _active_dialog.refresh_preview()
            _active_dialog.show()
            _active_dialog.raise_()
            _active_dialog.activateWindow()
            return _active_dialog
        except RuntimeError:
            _active_dialog = None
    dialog = MobileDialog(mw, cfg, personal, terms)
    _active_dialog = dialog
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    return dialog
