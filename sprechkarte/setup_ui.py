"""Non-blocking first run. Installation starts only after explicit consent."""
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import QDialog, QLabel, QPushButton, QProgressBar, QVBoxLayout, QHBoxLayout
from .installer import Install


class Setup(QDialog):
    def __init__(self, host, activate, python_path=""):
        super().__init__(host)
        self.activate = activate
        self.host = host
        self.job = None
        self.complete = False
        self.setWindowTitle("Sprechkarte einrichten")
        self.setFixedWidth(456)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)
        title = QLabel("Pocket TTS · Deutsch")
        title.setStyleSheet("font-size:20px; font-weight:600")
        layout.addWidget(title)
        info = QLabel(
            "Jürgen liest lokal auf deinem Mac. Das Sprachmodell (ca. 100 MB) wird einmalig von GitHub geladen. "
            "Die Einrichtung lädt Python, ONNX Runtime und FFmpeg herunter. "
            "Halte dafür 1 GB frei. Deine Kartentexte werden für die Vertonung nicht hochgeladen."
        )
        info.setWordWrap(True)
        info.setMinimumHeight(info.heightForWidth(self.width() - 52) + 6)
        layout.addWidget(info)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.note = QLabel("Danach kannst du offline lernen.")
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.note)
        actions = QHBoxLayout()
        self.later = QPushButton("Später")
        self.later.clicked.connect(self.reject)
        actions.addWidget(self.later)
        actions.addStretch()
        self.start = QPushButton("Sprachmodell installieren")
        self.start.setDefault(True)
        self.start.clicked.connect(self.begin)
        actions.addWidget(self.start)
        layout.addLayout(actions)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)

    def refresh(self):
        if self.job and not self.job.cancel.is_set():
            self.note.setText(self.job.status)

    def begin(self):
        if self.complete:
            self.accept()
            return
        if self.job:
            return
        self.job = Install()
        self.start.setEnabled(False)
        self.later.setText("Abbrechen")
        self.note.setMinimumHeight(40)
        self.progress.show()
        self.adjustSize()
        self.refresh()
        self.timer.start(250)
        self.host.taskman.run_in_background(self.job.install, self.done_install, uses_collection=False)

    def reject(self):
        if self.job:
            self.job.cancel.set()
            self.later.setEnabled(False)
            self.note.setText("Installation wird abgebrochen …")
        else:
            super().reject()

    def done_install(self, future):
        self.timer.stop()
        self.progress.hide()
        self.start.setEnabled(True)
        self.start.setText("Erneut versuchen")
        self.later.setEnabled(True)
        self.later.setText("Später")
        job, self.job = self.job, None
        try:
            paths = future.result()
            if job.cancel.is_set():
                raise InterruptedError()
            self.activate(paths)
        except InterruptedError:
            self.note.setText("Abgebrochen. Du kannst die Einrichtung später fortsetzen.")
        except Exception as exc:
            self.note.setText(f"{job.status}\n{exc}")
        else:
            self.complete = True
            self.note.setText("Bereit · Die Stimme wurde offline geladen. Du kannst jetzt lernen.")
            self.start.setText("Fertig")
            self.later.hide()
        self.note.setMinimumHeight(self.note.heightForWidth(self.width() - 52) + 6)
        self.adjustSize()
