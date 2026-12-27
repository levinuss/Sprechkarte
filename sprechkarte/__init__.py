# SPDX-License-Identifier: AGPL-3.0-only
import json
import sys
import tempfile
from pathlib import Path

from aqt import gui_hooks, mw
from aqt.qt import QProcess, QTimer, QUrl
from aqt.utils import tooltip
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer

from .speech import sentences
from .tempo import arguments
from .decisions import Decisions
from .backend import is_onnx_runtime

ROOT = Path(__file__).parent
EXTRACT = (ROOT / "read.js").read_text(encoding="utf-8")
cfg = mw.addonManager.getConfig(__name__)
terms = json.loads((ROOT / "lexicon.json").read_text(encoding="utf-8"))["terms"]
terms.update(cfg["pronunciation"])
data_dir = Path(cfg["python"]).parent.parent.parent / "local"
personal = Decisions(data_dir)
marker = 0
wizard = None


def configured():
    return is_onnx_runtime(cfg["python"]) and all(
        Path(cfg[key]).is_file() for key in ("python", "ffmpeg"))


def activate_runtime(paths):
    global data_dir, personal
    updated = mw.addonManager.getConfig(__name__)
    updated.update(paths)
    mw.addonManager.writeConfig(__name__, updated)
    cfg.update(paths)
    data_dir = Path(paths["python"]).parent.parent.parent / "local"
    personal = Decisions(data_dir)
    reader.clear()
    if reader.running() and not reader.retiring:
        reader.retiring = True
        reader.proc.closeWriteChannel()
    reader.auto = cfg["autoplay"]


def open_setup(*_):
    global wizard
    from .setup_ui import Setup
    if wizard is None or (wizard.complete and not wizard.isVisible()):
        if wizard is not None:
            wizard.deleteLater()
        wizard = Setup(mw, activate_runtime, cfg["python"])
    wizard.show()
    wizard.raise_()
    wizard.activateWindow()


def first_run():
    if not configured() and not cfg.get("setup_model_v1_shown"):
        cfg["setup_model_v1_shown"] = True
        mw.addonManager.writeConfig(__name__, cfg)
        QTimer.singleShot(0, open_setup)



def mark(html, card, context):
    global marker
    if context in ("reviewQuestion", "reviewAnswer"):
        marker += 1
        # The mobile practice template already plays its own MP3 on each side.
        reader.embedded_audio = 'class="sk-audio"' in html and 'class="sk-card sk-' in html
        return html + f'<span hidden data-sprechkarte="{marker}"></span>'
    return html


class Reader:
    def __init__(self):
        self.ready = self.closing = False
        self.problem = ""
        self.embedded_audio = False
        self.auto = cfg["autoplay"] and configured()
        self.rate = 1.0
        self.conversion = None
        self.rendered = None
        self.resume_ms = 0
        self.job = 0
        self.idle = QTimer(mw)
        self.idle.setSingleShot(True)
        self.idle.timeout.connect(self.unload)
        self.retiring = False
        self.deadline = QTimer(mw)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(self.timeout)
        self.proc = QProcess(mw)
        self.proc.readyReadStandardOutput.connect(self.receive)
        self.proc.errorOccurred.connect(self.failure)
        self.proc.finished.connect(self.finished)
        self.audio = QAudioOutput(mw)
        self.audio.setVolume(cfg["volume"]/100)
        self.player = QMediaPlayer(mw)
        self.player.setAudioOutput(self.audio)
        self.player.mediaStatusChanged.connect(self.status)
        self.player.errorOccurred.connect(lambda *_: self.error(self.player.errorString()))
        self.folder = None
        self.pending = None
        self.serial = self.generation = 0
        self.side = None
        self.clear()

    def schedule_unload(self, state, *_):
        self.idle.stop()
        if state == "deckBrowser" and self.running():
            self.idle.start(300_000)

    def unload(self):
        # Let the worker exit asynchronously, keeping the UI responsive.
        if mw.state == "deckBrowser" and self.running() and not self.side:
            self.retiring = True
            self.proc.closeWriteChannel()

    def running(self):
        return self.proc.state() != QProcess.ProcessState.NotRunning

    def model_status(self):
        if not configured():
            return "Über Extras → Sprechkarte einrichten"
        if self.problem:
            return self.problem
        if self.retiring:
            return "Modell wird entladen …"
        if not self.running():
            return "Modell nicht geladen"
        return "Modell bereit" if self.ready else "Modell lädt …"

    def display_status(self):
        if self.problem:
            return "Fehler · Details unter Einstellungen"
        if self.running() and not self.ready:
            return "Modell lädt …"
        if self.reading:
            return "Karte wird gelesen …"
        if self.waiting:
            return "Warte auf Aufdecken"
        if self.empty:
            return "Kein lesbarer Text"
        if self.index >= len(self.lines):
            if self.lines:
                return "Fertig"
            if self.side and not self.automatic():
                return "Manuell"
            return self.model_status()
        side = "Frage" if self.side == "question" or self.prompt_only else "Antwort"
        if self.paused:
            phase = "Pause"
        elif self.player.isPlaying():
            phase = side
        elif self.conversion:
            phase = "Tempo"
        else:
            phase = "Vertonung"
        return f"{phase} · {self.index+1}/{len(self.lines)} · {self.rate:.1f}×".replace(".", ",")

    def automatic(self):
        return self.auto and not self.embedded_audio and cfg.get("auto_" + (self.side or ""), True)

    def check_prompt(self):
        # Ankizin auto-flips to the back before the question can be spoken.
        return self.side == "answer" and self.auto and not self.embedded_audio and cfg["auto_question"]

    def reset_playback(self):
        if self.conversion:
            job, self.conversion = self.conversion, None
            job.kill()
        self.player.stop()
        self.player.setSource(QUrl())
        if self.rendered:
            self.rendered.unlink(missing_ok=True)
            self.rendered = None
        self.resume_ms = 0

    def clear(self):
        # Cancel obsolete synthesis without unloading the model. The worker
        # still acknowledges the job, so replies stay aligned with pending.
        if self.pending and self.pending[0] == self.generation:
            self.pending[2].with_suffix(".cancel").touch()
            if self.ready:
                self.deadline.start(5000)
        self.waiting = self.reading = self.empty = False
        self.prompt_only = False
        self.problem = ""
        self.generation += 1
        self.lines = []
        self.index = 0
        self.paused = False
        self.reset_playback()
        for path in getattr(self, "files", {}).values():
            path.unlink(missing_ok=True)
        self.files = {}

    def error(self, detail):
        self.clear()
        self.problem = detail[:240]
        from html import escape
        tooltip("Sprechkarte: " + escape(detail[:240]))

    def timeout(self):
        if not self.running() or self.retiring or self.closing:
            return
        stale = self.pending and self.pending[0] != self.generation
        self.retiring = True
        self.ready = False
        self.proc.kill()
        if not stale:
            self.error("Zeitlimit für Pocket TTS erreicht. Mit Wiederholen neu starten.")

    def finished(self, code, *_):
        self.deadline.stop()
        if self.pending:
            path = self.pending[2]
            path.unlink(missing_ok=True)
            path.with_suffix(".cancel").unlink(missing_ok=True)
        self.ready = False
        self.pending = None
        if self.retiring:
            self.retiring = False
            if not self.closing:
                self.pump()
            return
        if not self.closing and not self.problem:
            self.failure()

    def failure(self, *_):
        self.deadline.stop()
        if self.retiring:
            return
        self.ready = False
        if self.closing:
            return
        self.pending = None
        self.error(bytes(self.proc.readAllStandardError()).decode(errors="replace")[-240:]
                   or self.proc.errorString())

    def show(self, side):
        self.side = side
        self.rate = max(0.5, min(2.0, float(cfg["speed"])))
        self.clear()
        if self.automatic():
            self.read(self.generation)
        elif self.check_prompt():
            self.read(self.generation, prompt_only=True)

    def read(self, token, attempt=0, previous=None, *, prompt_only=False):
        if token != self.generation or not self.side:
            return
        self.reading = not prompt_only
        args = dict(promptOnly=prompt_only, readPrompt=cfg["auto_question"], clozeOnly=cfg["cloze_only"], marker=marker, side=self.side, ignore=cfg["ignore"] or "script",
                    selector=cfg[self.side + "_selector"])

        def done(text):
            if token != self.generation:
                return
            # Wait through Anki's opacity transition and template updates.
            # A partial snapshot can contain only the second block of a card.
            if attempt < 40 and (not text or text != previous):
                QTimer.singleShot(50, lambda: self.read(token, attempt + 1, text, prompt_only=prompt_only))
                return
            self.reading = False
            if prompt_only:
                if not self.check_prompt() or not isinstance(text, str) or not text:
                    return
                self.prompt_only = True
            if not text:
                self.empty = True
                if text is None:
                    self.error("Kartentext nicht gefunden. Bitte die Vorlage prüfen.")
                return
            if isinstance(text, dict) and text.get("waiting"):
                self.waiting = True
                return
            self.speak(text)

        mw.reviewer.web.evalWithCallback(f"({EXTRACT})({json.dumps(args)})", done)

    def speak(self, text):
        try:
            current = personal.apply(terms)
        except (OSError, ValueError):
            current = terms
            tooltip("Sprechkarte: Persönliches Lexikon nicht lesbar")
        self.lines = [line for line in sentences(text, current)
                      if any(ch.isalnum() for ch in line)]
        self.empty = not self.lines
        self.pump()

    def start_voice(self):
        if self.retiring:
            return False
        if self.proc.state() == QProcess.ProcessState.NotRunning:
            self.ready = False
            self.problem = ""
            if not configured():
                self.auto = False
                self.clear()
                open_setup()
                return False
            if not self.folder:
                self.folder = tempfile.TemporaryDirectory(prefix="sprechkarte-")
            self.deadline.start(90000)
            self.proc.start(cfg["python"], ["-I", str(ROOT / "pocket_worker.py"),
                                            self.folder.name, "--notify-ready"])
            self.schedule_unload(getattr(mw, "state", None))
        return True

    def pump(self):
        if self.paused or self.index >= len(self.lines):
            return
        i = self.index
        if i in self.files:
            if self.player.source().isEmpty() and not self.conversion:
                self.prepare(self.files[i])
            i += 1  # Pre-render one segment while the current segment plays.
        if self.pending or i >= len(self.lines) or i in self.files:
            return
        if not self.start_voice():
            return
        self.serial += 1
        path = Path(self.folder.name) / f"{self.serial}.wav"
        self.pending = self.generation, i, path
        if self.ready:
            self.deadline.start(45000)
        self.proc.write((json.dumps([self.serial, self.lines[i]]) + "\n").encode())

    def receive(self):
        while self.proc.canReadLine():
            result = bytes(self.proc.readLine()).decode(errors="replace").strip()
            if result == "ready":
                self.ready = True
                self.deadline.stop()
                if self.pending:
                    self.deadline.start(45000 if self.pending[0] == self.generation else 5000)
                continue
            if not self.pending:
                continue
            self.deadline.stop()
            token, i, path = self.pending
            self.pending = None
            if token != self.generation:
                path.with_suffix(".cancel").unlink(missing_ok=True)
                path.unlink(missing_ok=True)
            elif result == "empty":
                # A header-only WAV never sends EndOfMedia on macOS. Drop the
                # segment, including when it was prefetched during playback.
                path.unlink(missing_ok=True)
                self.lines.pop(i)
                self.empty = not self.lines
                if self.index > i:
                    self.index -= 1
                self.files = {(j - 1 if j > i else j): f for j, f in self.files.items()}
            elif result != "ok":
                self.error(result)
                return
            else:
                self.files[i] = path
            self.pump()

    def play(self, path):
        self.player.setSource(QUrl.fromLocalFile(str(path)))
        if not self.paused:
            self.player.play()

    def prepare(self, source):
        if self.rate == 1:
            self.play(source)
            return
        self.job += 1
        output = source.with_name(f"tempo-{self.job}.wav")
        job = self.conversion = QProcess(mw)

        def finish(code):
            job.deleteLater()
            if job is not self.conversion:
                output.unlink(missing_ok=True)
                return
            self.conversion = None
            if code or not output.is_file():
                output.unlink(missing_ok=True)
                self.error("Tempoänderung fehlgeschlagen. FFmpeg-Pfad prüfen.")
                return
            self.rendered = output
            self.play(output)

        job.finished.connect(lambda code, _: finish(code))
        job.errorOccurred.connect(lambda err: finish(-1) if err == QProcess.ProcessError.FailedToStart else None)
        job.start(cfg["ffmpeg"], arguments(source, output, self.rate))

    def status(self, status):
        if status == QMediaPlayer.MediaStatus.LoadedMedia and self.resume_ms:
            position, self.resume_ms = self.resume_ms, 0
            self.player.setPosition(min(position, max(0, self.player.duration()-1)))
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self.seek(1)

    def seek(self, delta):
        if not self.lines:
            return
        self.index = min(len(self.lines), max(0, self.index + delta))
        self.reset_playback()
        self.paused = False
        self.pump()

    def pause(self):
        self.paused = not self.paused
        if self.paused:
            self.player.pause()
        elif self.player.source().isEmpty():
            self.pump()
        else:
            self.player.play()

    def speed(self, delta):
        old = self.rate if self.side else cfg["speed"]
        self.rate = min(2, max(0.5, round(old + delta, 1)))
        if old != self.rate:
            # Keep source time even when several key presses interrupt a conversion.
            pos = self.resume_ms or self.player.position()
            self.reset_playback()
            self.resume_ms = round(pos * old / self.rate)
            cfg["speed"] = self.rate
            updated = mw.addonManager.getConfig(__name__)
            updated.pop("answer_speed", None)
            updated["speed"] = self.rate
            mw.addonManager.writeConfig(__name__, updated)
            self.pump()
        tooltip(f"Tempo · {self.rate:.1f}×".replace(".", ","))

    def replay(self):
        self.clear()
        self.read(self.generation)

    def toggle(self):
        self.auto = not self.auto
        tooltip("Automatik " + ("an" if self.auto else "aus"))
        if self.side and self.automatic():
            self.replay()
        elif self.check_prompt():
            self.clear()
            self.read(self.generation, prompt_only=True)
        else:
            self.clear()
            if self.auto and cfg["preload"]:
                self.start_voice()

    def end(self):
        self.side = None
        self.clear()

    def close(self):
        self.idle.stop()
        self.closing = True
        self.end()
        if self.proc.state() != QProcess.ProcessState.NotRunning:
            self.proc.closeWriteChannel()
            if not self.proc.waitForFinished(1500):
                self.proc.kill()
                self.proc.waitForFinished(1000)
        if self.folder:
            self.folder.cleanup()
            self.folder = None
        self.pending = None
        self.closing = self.ready = False


reader = Reader()


def on_reveal(handled, message, context):
    prefix = f"sprechkarte-reveal:{marker}:"
    if handled[0] or not message.startswith(prefix) or context is not mw.reviewer:
        return handled
    text = message[len(prefix):].strip()
    if reader.side == "answer" and reader.automatic() and 0 < len(text) <= 8192:
        reader.clear()
        reader.speak(text)
    return True, None


gui_hooks.webview_did_receive_js_message.append(on_reveal)


def shortcuts(state, keys):
    if state == "review":
        actions = dict(replay=reader.replay, pause=reader.pause, stop=reader.clear,
                       previous=lambda: reader.seek(-1), next=lambda: reader.seek(1),
                       faster=lambda: reader.speed(.1), slower=lambda: reader.speed(-.1),
                       toggle=reader.toggle)
        keys.extend((key, actions[name]) for name, key in cfg["shortcuts"].items()
                    if key and name in actions)


# Begin loading when opening a deck. No model cost on Anki startup.
gui_hooks.overview_did_refresh.append(lambda _: reader.start_voice() if reader.auto and cfg["preload"] else None)
gui_hooks.state_did_change.append(reader.schedule_unload)
gui_hooks.card_will_show.append(mark)
gui_hooks.state_shortcuts_will_change.append(shortcuts)
gui_hooks.reviewer_did_show_question.append(lambda card: reader.show("question"))
gui_hooks.reviewer_did_show_answer.append(lambda card: reader.show("answer"))
gui_hooks.reviewer_did_answer_card.append(lambda *_: reader.clear())
gui_hooks.reviewer_will_end.append(reader.end)
gui_hooks.profile_will_close.append(reader.close)

def apply_settings(values):
    updated = mw.addonManager.getConfig(__name__)
    updated.pop("answer_speed", None)
    updated.update(values)
    mw.addonManager.writeConfig(__name__, updated)
    old_auto = cfg["autoplay"]
    was_auto = reader.automatic()
    cloze_changed = cfg["cloze_only"] != updated["cloze_only"]
    cfg.update(values)
    # An already open exporter shares cfg. Avoid importing its UI on desktop-only sessions.
    mobile = sys.modules.get(f"{__package__}.mobile")
    if cloze_changed and mobile is not None:
        mobile.sync_reveal_mode()
    reader.audio.setVolume(cfg["volume"] / 100)
    if old_auto != cfg["autoplay"]:
        reader.auto = cfg["autoplay"]
    if reader.side:
        new_rate = cfg["speed"]
        if not reader.automatic() and was_auto:
            reader.clear()
            reader.rate = new_rate
        elif reader.automatic() and (not was_auto or (reader.side == "answer" and cloze_changed)):
            reader.rate = new_rate
            reader.replay()
        elif new_rate != reader.rate:
            reader.speed(new_rate - reader.rate)
    elif mw.state == "overview" and reader.auto and cfg["preload"]:
        reader.start_voice()
    if hasattr(reader, "bar"):
        reader.bar.sync(mw.state)
    controller = globals().get("original_audio")
    if controller and controller.dialog:
        controller.dialog.refresh()


def open_settings(advanced=False):
    if not configured():
        open_setup()
        return True
    from .ui import Settings
    dialog = Settings(mw, reader, cfg, advanced)
    result = dialog.exec()
    if result == 1:
        apply_settings(dialog.values)
    dialog.deleteLater()
    return result != 2


def prepare_mobile(*_):
    if not configured():
        open_setup()
        return
    if mw.col is None:
        return
    from .mobile import open_mobile
    return open_mobile(mw, cfg, personal, terms)


if hasattr(mw, "form"):
    gui_hooks.profile_did_open.append(first_run)
    mw.form.menuTools.addAction("Sprechkarte einrichten …", open_setup)
    if not __name__.isdecimal():
        from .updates import check_updates
        mw.form.menuTools.addAction("Sprechkarte – Nach Updates suchen …", lambda *_: check_updates(mw))
    from .ui import Bar
    reader.bar = Bar(mw, reader, cfg, open_settings)
    gui_hooks.state_did_change.append(reader.bar.sync)
    mw.addonManager.setConfigAction(__name__, lambda: open_settings(True))
    mw.form.menuTools.addAction("Sprechkarte – Einstellungen …", open_settings)
    if (ROOT / "mobile.py").is_file():
        mw.form.menuTools.addAction("Sprechkarte – Hörstapel exportieren …", prepare_mobile)

    if all((ROOT / name).is_file() for name in (
            "mobile_plan.py", "mobile_cache.py", "mobile_template.py", "mobile_player.js")):
        from .mobile_sync import OriginalAudio

        def mobile_runtime():
            return dict(cfg), dict(terms), Decisions(data_dir)

        original_audio = OriginalAudio(mw, mobile_runtime)
        mw.form.menuTools.addAction("Sprechkarte – Originalkarten vertonen …", original_audio.show)
        gui_hooks.profile_did_open.append(lambda: original_audio.schedule("on_open"))
        gui_hooks.reviewer_will_end.append(lambda *_: original_audio.schedule("after_review"))
        gui_hooks.state_did_change.append(original_audio.state_changed)
        gui_hooks.profile_will_close.append(original_audio.close_profile)
