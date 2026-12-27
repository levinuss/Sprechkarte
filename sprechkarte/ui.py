"""Native Anki controls. All text is local, including the model status."""
from math import sin
from PyQt6.QtCore import QRectF, Qt, QTimer, QEvent, QPoint
from PyQt6.QtGui import QKeySequence, QColor, QPainter
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFormLayout, QHBoxLayout, QKeySequenceEdit, QLabel, QMessageBox, QPushButton,
    QProgressBar, QSlider, QTabWidget, QFrame, QApplication, QVBoxLayout, QWidget)

ACTIONS = dict(replay="Erneut vorlesen", pause="Pause / Weiter", stop="Stopp",
               previous="Voriger Abschnitt", next="Nächster Abschnitt",
               faster="Schneller", slower="Langsamer", toggle="Automatik umschalten")


def muted(text):
    label = QLabel(text)
    label.setWordWrap(True)
    palette = label.palette()
    palette.setColor(label.foregroundRole(), palette.placeholderText().color())
    label.setPalette(palette)
    return label


class Settings(QDialog):
    def __init__(self, parent, reader, config, advanced=False):
        super().__init__(parent)
        self.setWindowTitle("Sprechkarte · Einstellungen")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(14)
        top = QHBoxLayout()
        layout.addLayout(top)
        title = QLabel("Pocket TTS · Deutsch")
        title.setStyleSheet("font-size: 18px; font-weight: 600")
        top.addWidget(title)
        top.addStretch()
        self.load = QPushButton("Modell laden")
        self.load.clicked.connect(lambda: reader.start_voice())
        top.addWidget(self.load)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        def refresh():
            self.status.setText(reader.model_status())
            self.load.setEnabled(not reader.running())
        self.timer = QTimer(self)
        self.timer.timeout.connect(refresh)
        self.timer.start(250)
        refresh()
        tabs = QTabWidget()
        layout.addWidget(tabs)
        playback, keys = QWidget(), QWidget()
        tabs.addTab(playback, "Vorlesen")
        tabs.addTab(keys, "Tastenkürzel")
        form = QFormLayout(playback)
        form.setContentsMargins(18,18,18,18)
        form.setVerticalSpacing(12)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.checks = {}
        def check(name, text):
            box = QCheckBox(text)
            box.setChecked(config[name])
            form.addRow(box)
            self.checks[name] = box
        check("autoplay", "Beim Lernen automatisch vorlesen")
        sides = QHBoxLayout()
        for setting, label in (("auto_question","Fragen"), ("auto_answer","Antworten")):
            auto = QCheckBox(label)
            auto.setChecked(config[setting])
            self.checks[setting] = auto
            sides.addWidget(auto)
        form.addRow("Automatik", sides)
        def enabled(on):
            for setting in ("auto_question","auto_answer"):
                self.checks[setting].setEnabled(on)
        self.checks["autoplay"].toggled.connect(enabled)
        enabled(config["autoplay"])
        self.speed = QDoubleSpinBox()
        self.speed.setDecimals(1)
        self.speed.setRange(.5, 2)
        self.speed.setSingleStep(.1)
        self.speed.setSuffix(" ×")
        self.speed.setValue(config["speed"])
        form.addRow("Tempo", self.speed)
        form.addRow(muted("Ein Tempo für Fragen und Antworten. Die Tonhöhe bleibt gleich."))
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0,100)
        self.volume.setValue(config["volume"])
        row = QHBoxLayout()
        row.addWidget(self.volume)
        percent = QLabel(f"{self.volume.value()} %")
        percent.setMinimumWidth(50)
        self.volume.valueChanged.connect(lambda v: percent.setText(f"{v} %"))
        row.addWidget(percent)
        form.addRow("Lautstärke", row)
        self.cloze_only = QComboBox()
        self.cloze_only.addItem("Nur aufgedeckte Lücken", True)
        self.cloze_only.addItem("Gesamten Text vorlesen", False)
        self.cloze_only.setCurrentIndex(0 if config.get("cloze_only", True) else 1)
        form.addRow("Beim Aufdecken", self.cloze_only)
        form.addRow(muted("Gilt am Desktop und für neu erstellte Aufnahmen. Eine vorangestellte Frage mit Fragezeichen entfällt beim Aufdecken."))
        check("preload", "Modell beim Öffnen eines Stapels vorladen")
        check("show_bar", "Statusknopf in der Navigation anzeigen")
        form.addRow(muted("Zum Steuern den Mauszeiger über den Status bewegen. Ein Klick hält das Menü offen."))
        bindings = QFormLayout(keys)
        bindings.setContentsMargins(18,18,18,18)
        self.keys = {}
        for key,label in ACTIONS.items():
            field = QKeySequenceEdit(QKeySequence(config["shortcuts"].get(key,"")))
            field.setMaximumSequenceLength(1)
            field.setClearButtonEnabled(True)
            bindings.addRow(label,field)
            self.keys[key] = field
        bindings.addRow(muted("Leeren deaktiviert die Aktion. Änderungen gelten ab der nächsten Lernsitzung. In Contanki dieselben Tasten zuweisen."))
        B = QDialogButtonBox.StandardButton
        buttons = QDialogButtonBox(B.Save | B.Cancel)
        buttons.button(B.Save).setText("Speichern")
        buttons.button(B.Cancel).setText("Abbrechen")
        if advanced:
            more = buttons.addButton("Erweitert …", QDialogButtonBox.ButtonRole.ActionRole)
            more.setToolTip("JSON-Konfiguration öffnen. Ungespeicherte Eingaben verwerfen.")
            more.clicked.connect(lambda: self.done(2))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def accept(self):
        keys = {k:v.keySequence().toString() for k,v in self.keys.items()}
        active = [s for s in keys.values() if s]
        if len(active) != len(set(active)):
            QMessageBox.warning(self, "Tastenkürzel", "Bitte jedes Kürzel nur einmal vergeben.")
            return
        values = {k:v.isChecked() for k,v in self.checks.items()}
        if values["autoplay"] and not (values["auto_question"] or values["auto_answer"]):
            QMessageBox.warning(self, "Automatik", "Bitte Fragen oder Antworten auswählen oder die Automatik ausschalten.")
            return
        self.values = dict(values, cloze_only=bool(self.cloze_only.currentData()),
                           speed=self.speed.value(),
                           volume=self.volume.value(), shortcuts=keys)
        super().accept()


class Bar(QPushButton):
    """Inline status with a non-modal flyout. Keep keyboard focus in the reviewer."""
    def __init__(self, parent, reader, config, settings):
        super().__init__(parent)
        self.window_host = parent
        self.reader, self.config = reader, config
        self.setObjectName("speechIndicator")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(26)
        self.pinned = False
        self.theme = None
        self.animation = QTimer(self)
        self.animation.setInterval(40)
        self.animation.timeout.connect(self.update)
        reader.player.playbackStateChanged.connect(self.playback_changed)
        self.panel = QFrame(parent)
        self.panel.setObjectName("speechPanel")
        self.panel.hide()
        self.panel.setFixedWidth(286)
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(15, 13, 15, 12)
        layout.setSpacing(10)

        def row():
            line = QHBoxLayout()
            line.setSpacing(6)
            layout.addLayout(line)
            return line

        def button(line, label, action):
            widget = QPushButton(label)
            widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            widget.setMinimumHeight(30)
            def invoke():
                action()
                self.refresh()
            widget.clicked.connect(invoke)
            line.addWidget(widget)
            return widget

        head = row()
        title = QLabel("Sprechkarte")
        title.setStyleSheet("font-weight:600; font-size:15px")
        head.addWidget(title)
        head.addStretch()
        self.auto = button(head, "Auto an", reader.toggle)
        self.auto.setCheckable(True)
        self.auto.setToolTip("Automatik für diese Sitzung umschalten")
        self.label = QLabel()
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setWordWrap(True)
        layout.addWidget(self.label)
        self.progress = QProgressBar()
        self.progress.setFixedHeight(4)
        self.progress.setTextVisible(False)
        layout.addWidget(self.progress)
        speed = row()
        speed.addWidget(QLabel("Tempo"))
        speed.addStretch()
        self.slower = button(speed, "−", lambda: reader.speed(-.1))
        self.rate = QLabel()
        self.rate.setFixedWidth(52)
        self.rate.setAlignment(Qt.AlignmentFlag.AlignCenter)
        speed.addWidget(self.rate)
        self.faster = button(speed, "+", lambda: reader.speed(.1))
        for btn, hint in ((self.slower, "Langsamer"), (self.faster, "Schneller")):
            btn.setFixedWidth(34)
            btn.setToolTip(hint)
            btn.setAccessibleName(hint)
        controls = row()
        self.repeat = button(controls, "Wiederholen", reader.replay)
        self.pause = button(controls, "Pause", reader.pause)
        self.stop = button(controls, "Stopp", reader.clear)
        def configure():
            self.dismiss()
            settings()
        button(row(), "Einstellungen …", configure).setObjectName("settings")
        self.open_delay = QTimer(self)
        self.open_delay.setSingleShot(True)
        self.open_delay.timeout.connect(self.expand)
        self.close_delay = QTimer(self)
        self.close_delay.setSingleShot(True)
        self.close_delay.timeout.connect(self.dismiss)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.clicked.connect(self.toggle_panel)

        # Leave Anki's layout and its auto-hide animation completely alone.
        self.nav = getattr(parent, "toolbarWeb", None)
        self.nav_key = None
        self.slot = None
        self.hide()

    def sync(self, state, *_):
        self.dismiss()
        visible = self.config["show_bar"] and state in ("deckBrowser", "overview", "review")
        self.nav_key = self.slot = None
        self.setVisible(visible)
        if visible:
            self.refresh()
            self.timer.start(250)
        else:
            self.timer.stop()
            self.animation.stop()

    def playback_changed(self, *_):
        if not self.isHidden():
            self.refresh()

    def paintEvent(self, event):
        if self.theme is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        wide = bool(self.text())
        moving = self.animation.isActive()
        w, h = self.width(), self.height()
        # The narrowest slot is only 20 px. Keep its background circular.
        diameter = min(w, h)
        if wide or self.underMouse() or self.isDown() or moving:
            fill = QColor(self.ink)
            fill.setAlpha(44 if self.underMouse() or self.isDown() else 25)
            painter.setBrush(fill)
            painter.drawRoundedRect(QRectF(0, (h-diameter)/2, w, diameter),
                                    diameter/2, diameter/2)
        painter.setBrush(self.ink)
        cx = 18 if wide else w/2
        if moving:
            # Follow the player's clock so a stalled stream freezes the wave.
            phase = self.reader.player.position() * .012
            heights = [3 + (12-abs(i-2)*2) * (.5+.5*sin(phase-i*1.35))
                       for i in range(5)]
        elif self.reader.paused:
            heights = (11, 11)
        else:
            heights = (4, 8, 12, 8, 4)
        step = 5 if len(heights)==2 else 3
        for i, height in enumerate(heights):
            x = cx + step*(i-(len(heights)-1)/2)
            painter.drawRoundedRect(QRectF(x-1, (h-height)/2, 2, height), 1, 1)
        if wide:
            font = self.font()
            font.setPixelSize(12)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(self.ink)
            painter.drawText(self.rect().adjusted(30, 0, -6, 0),
                             Qt.AlignmentFlag.AlignCenter, self.text())
        painter.end()

    def enterEvent(self, event):
        self.close_delay.stop()
        if not self.panel.isVisible():
            self.open_delay.start(240)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.open_delay.stop()
        if not self.pinned:
            self.close_delay.start(320)
        super().leaveEvent(event)

    def toggle_panel(self):
        if self.pinned:
            self.dismiss()
        else:
            self.pinned = True
            self.expand()

    def expand(self):
        if not self.isVisible():
            return
        self.open_delay.stop()
        self.close_delay.stop()
        QApplication.instance().installEventFilter(self)
        self.panel.show()
        self.panel.raise_()
        self.refresh()

    def dismiss(self):
        self.open_delay.stop()
        self.close_delay.stop()
        self.pinned = False
        if not self.panel.isHidden():
            QApplication.instance().removeEventFilter(self)
            self.panel.hide()

    def eventFilter(self, obj, event):
        kind = event.type()
        if obj is self.panel and kind == QEvent.Type.Enter:
            self.close_delay.stop()
        elif obj is self.panel and kind == QEvent.Type.Leave and not self.pinned:
            self.close_delay.start(320)
        elif obj is self.window_host and kind == QEvent.Type.WindowDeactivate:
            self.dismiss()
        elif self.panel.isVisible():
            if kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self.dismiss()
                return True
            if kind == QEvent.Type.MouseButtonPress and isinstance(obj, QWidget):
                if obj not in (self, self.panel) and not self.panel.isAncestorOf(obj):
                    self.dismiss()
            if obj is self.window_host and kind == QEvent.Type.Resize:
                self.position_panel()
        return False

    def position_panel(self):
        host = self.window_host
        pos = self.mapTo(host, QPoint(self.width(), self.height()))
        self.panel.adjustSize()
        self.panel.move(max(0, min(pos.x(), host.width()-8)-self.panel.width()),
                        max(0, min(pos.y()+6, host.height()-self.panel.height()-6)))

    def position_indicator(self):
        if self.nav is None:
            return False
        nav, host = self.nav, self.window_host
        origin = nav.mapTo(host, QPoint())
        key = (origin.x(), origin.y(), nav.width(), nav.height(), nav.isVisible())
        if key != self.nav_key:
            self.nav_key = key
            self.slot = None
            if nav.isVisible():
                # Measure the free space between the native links and any
                # right-tray add-ons once per geometry change, in Qt pixels.
                def measured(bounds):
                    if key != self.nav_key or not bounds:
                        return
                    self.slot = tuple(int(v * nav.width()) for v in bounds)
                    self.refresh()
                nav.evalWithCallback("""(() => {
                    const center = document.querySelector('.toolbar');
                    if (!center || !innerWidth) return null;
                    const right = Array.from(document.querySelectorAll('.right-tray .tray-item'))
                        .map(el => el.getBoundingClientRect()).filter(r => r.width > 0);
                    return [center.getBoundingClientRect().right / innerWidth,
                            Math.min(innerWidth, ...right.map(r => r.left)) / innerWidth];
                })()""", measured)
        left, right = self.slot or (0, 0)
        room = right - left
        if room >= 22 and nav.isVisible() and nav.height() >= 26:
            width = 108 if room >= 124 else (32 if room >= 44 else 20)
            margin = min(8, (room-width)//2)
            x = origin.x() + right - width - margin
            y = origin.y() + (nav.height()-26)//2
        else:
            # At very small widths even the icon would cover Synchronisieren.
            width = 32
            x = origin.x() + nav.width() - width - 6
            y = origin.y() + (nav.height() if nav.isVisible() else 0) + 4
        if self.width() != width:
            self.setFixedWidth(width)
        self.move(max(0,x), max(0,y))
        if not self.panel.isVisible():
            self.raise_()
        return width < 108

    def refresh(self):
        r = self.reader
        active = r.side is not None and r.index < len(r.lines)
        playing = r.player.isPlaying()
        busy = r.reading or (r.running() and not r.ready) or (active and not playing)
        if r.problem:
            status, tone = "Fehler", 3
        elif r.paused and active:
            status, tone = "Pausiert", 2
        elif playing:
            status, tone = "Liest vor", 1
        elif busy:
            status, tone = ("Lädt …" if not r.ready else "Vertonung"), 2
        elif r.waiting:
            status, tone = "Aufdecken", 0
        elif r.empty:
            status, tone = "Kein Text", 0
        elif not r.auto:
            status, tone = "Auto aus", 0
        elif r.ready:
            status, tone = "Bereit", 1
        else:
            status, tone = "Inaktiv", 0
        dark = self.window_host.palette().window().color().lightness() < 128
        if (dark, tone) != self.theme:
            self.theme = (dark, tone)
            self.style_panel(dark, tone)
        animate = playing and not r.paused and not r.problem and not self.isHidden()
        if bool(animate) != self.animation.isActive():
            if animate:
                self.animation.start()
            else:
                self.animation.stop()
            self.update()
        compact = self.position_indicator()
        self.setText("" if compact else status)
        self.setAccessibleName("Sprechkarte · " + status)
        if not self.panel.isVisible():
            return
        self.auto.setChecked(r.auto)
        self.auto.setText("Auto an" if r.auto else "Auto aus")
        self.repeat.setEnabled(bool(r.side))
        rate = r.rate if r.side else self.config["speed"]
        self.rate.setText(f"{rate:.1f}×".replace(".", ","))
        self.slower.setEnabled(rate > .5)
        self.faster.setEnabled(rate < 2)
        self.pause.setEnabled(active)
        self.pause.setText("Weiter" if r.paused else "Pause")
        self.stop.setEnabled(active or r.reading)
        detail = r.display_status() if active or r.waiting or r.reading or r.empty or r.problem else r.model_status()
        self.label.setText(detail)
        self.progress.setVisible(active or busy)
        self.progress.setRange(0, 0 if busy and not r.paused else 100)
        if active and (playing or r.paused):
            fraction = r.player.position()/max(1, r.player.duration())
            self.progress.setValue(int(100*(r.index+fraction)/len(r.lines)))
        self.position_panel()

    def style_panel(self, dark, tone):
        if dark:
            bg, ink, soft, edge, hover = "#20252b","#edf1f5","#30373f","#434b55","#3d4851"
            colors = ("#b8c2ce","#62dfc6","#f5c070","#ff918d")
            fills = (soft,"#153f39","#47371e","#492c30")
        else:
            bg, ink, soft, edge, hover = "#ffffff","#233142","#f0f3f6","#d9e0e6","#e4eaf0"
            colors = ("#546579","#087565","#89520a","#af3536")
            fills = (soft,"#dcf6ef","#fff0d6","#ffebeb")
        self.ink = QColor(colors[tone])
        self.update()
        self.panel.setStyleSheet(f"""
            QFrame#speechPanel {{ background:{bg}; border:1px solid {edge}; border-radius:13px; }}
            QLabel {{ color:{ink}; font-size:13px; }}
            QPushButton {{ background:{soft}; color:{ink}; border:0; border-radius:8px;
                padding:0 9px; font-size:12px; font-weight:500; }}
            QPushButton:hover {{ background:{hover}; }}
            QPushButton:disabled {{ color:{colors[0]}; background:{bg}; }}
            QPushButton:checked {{ color:{colors[1]}; background:{fills[1]}; }}
            QPushButton#settings {{ color:{colors[1]}; }}
            QProgressBar {{ border:0; border-radius:2px; background:{soft}; }}
            QProgressBar::chunk {{ background:{colors[1]}; border-radius:2px; }}
        """)
