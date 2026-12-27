"""Opt-in preparation of audio on original cards. Preferences stay in the local profile."""
from pathlib import Path
from threading import Event
from .backend import is_onnx_runtime
from .mobile_backup import backup_collection

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout,
                             QLabel, QMessageBox, QPushButton, QSpinBox, QVBoxLayout)


PREF = "sprechkarte_original_audio_v1"
LIMITS = {
    "due_days": ("Wiederholungen", 0, 60, 7, " Tage im Voraus"),
    "max_review": ("Fällige Karten inkl. Lernen", 0, 5000, 300, ""),
    "max_new": ("Neue Karten", 0, 1000, 25, ""),
    "max_mb": ("Speicherlimit", 25, 10000, 1000, " MB"),
    "retention_days": ("Unbenutzte Aufnahmen behalten", 0, 365, 14, " Tage"),
}


class OriginalAudio:
    def __init__(self, mw, runtime):
        self.mw = mw
        self.runtime = runtime
        self.dialog = None
        self.job = None
        self.status = ""
        self.delay = QTimer(mw)
        self.delay.setSingleShot(True)
        self.delay.timeout.connect(self.automatic)

    def preferences(self):
        return self.mw.pm.profile.get(PREF, {})

    def save(self, values):
        self.mw.pm.profile[PREF] = values
        self.mw.pm.save()

    def schedule(self, trigger):
        settings = self.preferences()
        if settings.get("enabled") and settings.get(trigger):
            self.delay.start(15000)

    def state_changed(self, state, *_):
        if state == "review":
            self.delay.stop()
            if self.job and self.job["auto"]:
                self.cancel()

    def automatic(self):
        if self.mw.col is None or self.mw.state not in ("deckBrowser", "overview"):
            return
        prefs = self.preferences()
        if prefs.get("enabled") and not self.job:
            self.start(prefs, automatic=True)

    def close_profile(self, *_):
        self.delay.stop()
        self.cancel()
        self.job = None
        self.status = ""
        if self.dialog:
            self.dialog.close()
            self.dialog.deleteLater()
            self.dialog = None

    def cancel(self):
        if self.job:
            self.job["cancel"].set()
            self.notify("Vorbereitung wird abgebrochen …")

    def notify(self, message):
        self.status = message
        if self.dialog:
            self.dialog.refresh()

    def show(self, *_):
        if self.mw.col is None:
            return
        if self.dialog is None:
            self.dialog = OriginalDialog(self)
        self.dialog.refresh()
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()

    def start(self, prefs, automatic=False):
        if self.job:
            return
        from .mobile_plan import plan_cards
        from .mobile_cache import prepare_cache
        from .mobile_template import install_player
        self.delay.stop()
        mw = self.mw
        col = mw.col
        cfg, terms, personal = self.runtime()
        if not is_onnx_runtime(cfg["python"]) or not all(Path(cfg[k]).is_file() for k in ("python", "ffmpeg")):
            self.notify("Bitte zuerst unter Extras → Sprechkarte einrichten die Stimme installieren.")
            return
        if prefs["deck"] not in {int(d.id) for d in col.decks.all_names_and_ids()}:
            self.notify("Stapel nicht mehr vorhanden. Bitte erneut auswählen.")
            return
        media = Path(col.media.dir())
        cancel = Event()
        job = self.job = {"cancel": cancel, "auto": automatic}
        self.notify("Passende Ankizin-Karten werden gesucht …")

        def plan():
            return plan_cards(col, prefs["deck"], due_days=prefs["due_days"],
                              max_review=prefs["max_review"], max_new=prefs["max_new"],
                              cfg=cfg, terms=terms, personal=personal)

        def finish(message):
            if self.job is job:
                self.job = None
                self.notify(message)
                if automatic and (not self.dialog or not self.dialog.isVisible()):
                    from aqt.utils import tooltip
                    from html import escape
                    tooltip(escape(message[:180]))

        def valid():
            if self.job is not job:
                return False
            if cancel.is_set() or mw.col is not col:
                finish("Vorbereitung abgebrochen.")
                return False
            return True

        def progress(done, total, message):
            def display():
                if self.job is job and not cancel.is_set():
                    self.notify(f"{done} / {total} · {message}")
            mw.taskman.run_on_main(display)

        def prepared(future):
            if not valid():
                return
            try:
                result = future.result()
                if not result["prepared_cards"]:
                    finish("Keine Karte vorbereitet. Bitte Speicherlimit und Kartenauswahl prüfen.")
                    return
                install_player(col, media)
                if not automatic:
                    self.save(dict(prefs, enabled=True))
                details = (
                    f"{result['prepared_cards']} von {result['requested_cards']} Karten vorbereitet. "
                    f"{result['generated_clips']} Aufnahmen neu, {result['reused_clips']} wiederverwendet. "
                    f"Belegt {result['total_bytes'] / 1048576:.1f} MB."
                )
                if result["prepared_cards"] < result["requested_cards"]:
                    details += " Bitte Speicherlimit prüfen."
                finish(details + " Bitte Medien mit AnkiWeb synchronisieren.")
            except Exception as exc:
                finish(f"Vorbereitung fehlgeschlagen. {exc}")

        def planned(future):
            if not valid():
                return
            try:
                cards = future.result()
                if not cards:
                    if not automatic and self.preferences().get("enabled"):
                        self.save(dict(prefs, enabled=True))
                        finish("Einstellungen gespeichert. Keine passenden Karten im gewählten Zeitraum.")
                    else:
                        finish("Keine passenden Karten im gewählten Zeitraum.")
                    return
                folder = mw.pm.backupFolder()
                self.notify("Anki-Sammlung wird gesichert …")
                def backup():
                    if not cancel.is_set():
                        return backup_collection(col, folder)
                mw.taskman.run_in_background(backup, lambda f: backed_up(f, cards))
            except Exception as exc:
                finish(f"Vorbereitung fehlgeschlagen. {exc}")

        def backed_up(future, cards):
            if not valid():
                return
            try:
                backup_path = future.result()
                if not backup_path:
                    raise RuntimeError("Keine Sicherung gefunden.")
            except Exception as exc:
                finish(f"Sicherung fehlgeschlagen. Keine Änderungen vorgenommen. {exc}")
                return
            try:
                self.notify(f"{len(cards)} Karten · Audio wird vorbereitet …")
                def generate():
                    return prepare_cache(media, cards, python_path=cfg["python"], ffmpeg_path=cfg["ffmpeg"],
                                         max_mb=prefs["max_mb"], retention_days=prefs["retention_days"],
                                         speed=cfg["speed"], autoplay=prefs["autoplay"],
                                         cloze_only=cfg["cloze_only"], cancel=cancel, progress=progress)
                mw.taskman.run_in_background(generate, prepared, uses_collection=False)
            except Exception as exc:
                finish(f"Vertonung fehlgeschlagen. {exc}")
        mw.taskman.run_in_background(plan, planned)


class OriginalDialog(QDialog):
    def __init__(self, controller):
        super().__init__(controller.mw)
        self.ctrl = controller
        self.setWindowTitle("Sprechkarte · Originalkarten vertonen")
        self.setMinimumWidth(475)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        title = QLabel("Ankizin · Originalkarten vertonen")
        title.setStyleSheet("font-size:18px;font-weight:600")
        layout.addWidget(title)
        def label(text):
            widget = QLabel(text)
            widget.setTextFormat(Qt.TextFormat.PlainText)
            widget.setWordWrap(True)
            layout.addWidget(widget)
            return widget
        label("Experimentell · Dein Lernstand bleibt erhalten. Vor der Vertonung sichert Anki die Sammlung ohne Medien. "
              "Sprechkarte ergänzt die ProjektAnkiCloze-Vorlage und legt Aufnahmen in Ankis Medienordner ab. "
              "Bei der Synchronisation werden diese Dateien über AnkiWeb übertragen.")
        prefs = controller.preferences()
        self.options = QFormLayout()
        layout.addLayout(self.options)
        self.deck = QComboBox()
        self.deck.setMinimumContentsLength(22)
        self.deck.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        decks = controller.mw.col.decks
        for d in decks.all_names_and_ids():
            self.deck.addItem(d.name, int(d.id))
        self.deck.setCurrentIndex(self.deck.findData(prefs.get("deck", int(decks.get_current_id()))))
        self.options.addRow("Stapel inkl. Unterstapeln", self.deck)
        self.fields = {}
        for key,(title, low, high, default, suffix) in LIMITS.items():
            field = self.fields[key] = QSpinBox()
            field.setRange(low, high)
            field.setSuffix(suffix)
            field.setValue(prefs.get(key, default))
            self.options.addRow(title, field)
        self.checks = {}
        for key, title in (("autoplay", "Aufnahmen automatisch abspielen"),
                           ("on_open", "Beim Öffnen des Profils vorbereiten"),
                           ("after_review", "Nach dem Lernen vorbereiten")):
            check = self.checks[key] = QCheckBox(title)
            check.setChecked(prefs.get(key, key == "autoplay"))
            self.options.addRow(check)
        self.mode = label("")
        self.status = label("")
        row = QHBoxLayout()
        layout.addLayout(row)
        self.disable = QPushButton("Deaktivieren")
        self.disable.clicked.connect(self.deactivate)
        row.addWidget(self.disable)
        row.addStretch()
        close = QPushButton("Schließen")
        close.clicked.connect(self.close)
        row.addWidget(close)
        self.run = QPushButton()
        self.run.clicked.connect(self.begin)
        row.addWidget(self.run)

    def refresh(self):
        busy = self.ctrl.job is not None
        for field in [self.deck, *self.fields.values(), *self.checks.values()]:
            field.setEnabled(not busy)
        prefs = self.ctrl.preferences()
        self.disable.setVisible(bool(prefs.get("enabled") or prefs.get("cleanup_pending")))
        self.disable.setEnabled(not busy)
        self.run.setText("Abbrechen" if busy else "Speichern und vorbereiten")
        self.status.setText(self.ctrl.status)
        cfg, _, _ = self.ctrl.runtime()
        mode = "Nur aufgedeckte Lücken" if cfg["cloze_only"] else "Gesamten Text vorlesen"
        self.mode.setText(f"{cfg['speed']:.1f}× · {mode} · Änderbar in den Einstellungen")

    def begin(self):
        if self.ctrl.job:
            self.ctrl.cancel()
            return
        prefs = {k:v.value() for k,v in self.fields.items()}
        prefs.update({k:v.isChecked() for k,v in self.checks.items()})
        prefs["deck"] = self.deck.currentData()
        if not prefs["max_new"] and not prefs["max_review"]:
            self.ctrl.notify("Bitte mindestens eine neue oder fällige Karte auswählen.")
            return
        self.ctrl.start(prefs)

    def deactivate(self):
        from .mobile_template import remove_player
        mw = self.ctrl.mw
        if QMessageBox.question(self, "Wiedergabe auf Originalkarten deaktivieren",
                "Sprechkarte aus der Ankizin-Vorlage entfernen und automatische Vorbereitung stoppen? "
                "Vorhandene Aufnahmen bleiben im Medienordner.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.ctrl.delay.stop()
        self.ctrl.save(dict(self.ctrl.preferences(), enabled=False, cleanup_pending=True))
        try:
            remove_player(mw.col, Path(mw.col.media.dir()))
            self.ctrl.save(dict(self.ctrl.preferences(), cleanup_pending=False))
            self.ctrl.notify("Wiedergabe auf Originalkarten deaktiviert. Bitte synchronisieren.")
        except Exception as exc:
            self.ctrl.notify(f"Automatik aus. Vorlage konnte nicht bereinigt werden. {exc}")
