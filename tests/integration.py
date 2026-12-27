"""Run with Anki's Python. Real Qt WebEngine, media player and Pocket TTS, stub reviewer."""
import json, sys, time
from pathlib import Path
from types import SimpleNamespace
import tempfile
import aqt
from aqt.qt import QApplication, QMainWindow
from PyQt6.QtWebEngineCore import QWebEnginePage
from PyQt6.QtTest import QTest

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
cfg = json.loads((root/'sprechkarte/config.json').read_text())
import os
cfg.update(python=os.environ.get("TEST_POCKET_PYTHON", str(Path.home() / "Library/Application Support/Sprechkarte/runtime-onnx-v1/bin/python")),
           ffmpeg=os.environ.get("TEST_POCKET_FFMPEG", '/opt/homebrew/bin/ffmpeg'))
app = QApplication(['test'])
page = QWebEnginePage()
aqt.mw = QMainWindow()
stored = cfg.copy()
def save_config(_, values):
    stored.clear()
    stored.update(values)
aqt.mw.addonManager = SimpleNamespace(getConfig=lambda _:stored.copy(), writeConfig=save_config)
aqt.mw.reviewer = SimpleNamespace(web=SimpleNamespace(evalWithCallback=page.runJavaScript))
import sprechkarte as sk
temp = tempfile.TemporaryDirectory()
sk.personal=sk.Decisions(temp.name)
external=sk.Decisions(temp.name)
r = sk.reader
r.audio.setMuted(True)
errors = []
sk.tooltip = lambda msg: errors.append(msg) if msg.startswith("Sprechkarte:") else None

def until(condition):
    start = time.monotonic()
    while not condition():
        QTest.qWait(20)
        assert not errors, errors
        assert time.monotonic() - start < 15, (r.lines, r.index, r.pending, r.player.mediaStatus())

def show(html, side):
    loaded = []
    page.loadFinished.connect(loaded.append)
    page.setHtml('<div id="qa">'+sk.mark(html,None,'review'+side.title())+'</div>')
    until(lambda: loaded)
    r.show(side)
    until(lambda: r.lines)

try:
    sk.mark('<div class="sk-card sk-front"><div class="sk-audio"></div></div>', None, "reviewQuestion")
    assert not r.automatic()
    sk.mark('Normal', None, "reviewQuestion")
    assert r.automatic()
    keys = []
    sk.shortcuts('review',keys)
    assert len(keys)==8
    from sprechkarte.ui import Settings
    aqt.mw.state = "deckBrowser"
    dialog = Settings(aqt.mw,r,sk.cfg,True)
    assert dialog.cloze_only.count() == 2
    assert dialog.cloze_only.itemText(0) == "Nur aufgedeckte Lücken"
    assert dialog.cloze_only.itemData(0) is True
    assert dialog.cloze_only.itemText(1) == "Gesamten Text vorlesen"
    assert dialog.cloze_only.itemData(1) is False
    assert dialog.cloze_only.currentData() is True
    stored["answer_speed"] = 1.8
    dialog.speed.setValue(1.6)
    dialog.volume.setValue(67)
    dialog.checks["auto_answer"].setChecked(False)
    dialog.cloze_only.setCurrentIndex(1)
    dialog.accept()
    assert dialog.values["cloze_only"] is False
    sk.apply_settings(dialog.values)
    assert stored["cloze_only"] is False
    assert stored["volume"] == 67 and stored["pronunciation"] == cfg["pronunciation"]
    assert abs(r.audio.volume()-.67)<.01
    # Reopen Settings to verify saved cloze_only=False loads cleanly, then restore True.
    dialog2 = Settings(aqt.mw, r, sk.cfg, True)
    assert dialog2.cloze_only.currentData() is False
    dialog2.cloze_only.setCurrentIndex(0)
    dialog2.accept()
    assert dialog2.values["cloze_only"] is True
    sk.apply_settings(dialog2.values)
    assert stored["cloze_only"] is True
    r.show("answer")
    assert r.rate == 1.6 and "answer_speed" not in stored
    assert not r.reading and r.display_status()=="Manuell"
    from sprechkarte.ui import Bar
    bar = Bar(aqt.mw,r,sk.cfg,lambda:None)
    aqt.mw.resize(900,600)
    aqt.mw.show()
    bar.sync("review")
    from PyQt6.QtCore import QEvent, Qt
    QTest.mouseMove(bar,bar.rect().center())
    QTest.qWait(350)
    assert bar.panel.isVisible() and not bar.pinned
    bar.click()
    assert bar.pinned
    QTest.keyClick(aqt.mw,Qt.Key.Key_Escape)
    assert bar.panel.isHidden()
    bar.click()
    assert bar.panel.isVisible()
    QTest.mouseClick(aqt.mw,Qt.MouseButton.LeftButton)
    assert bar.panel.isHidden()
    bar.sync("profileManager")
    aqt.mw.hide()
    bar.slower.click()
    assert stored["speed"] == 1.5
    r.show("question")
    assert r.rate == 1.5
    r.end()
    sk.apply_settings(dict(auto_answer=True,speed=1.0))
    assert r.start_voice()
    assert r.start_voice()
    assert r.idle.isActive() and "lädt" in r.model_status()
    aqt.mw.state = "review"
    r.schedule_unload("review")
    assert not r.idle.isActive()
    show('<div id="header-container">...</div><div id="container-content">'
         '<div hidden id="text">Hidden</div><div id="text">Test</div></div>'
         '<div id="container-buttons">Quelle</div>', 'question')
    assert r.lines == ['Test'], r.lines
    r.clear()
    r.lines = ['...', 'Weiter.']
    r.pump()
    until(lambda: r.player.isPlaying())
    assert r.ready and r.model_status()=='Modell bereit'
    assert r.lines == ['Weiter.'] and r.index == 0
    r.clear()
    r.lines = ["Dieser Abschnitt wird verworfen. " * 4]
    r.pump()
    r.clear()
    r.lines = ["Weiter"]
    r.timeout()
    until(lambda: r.player.isPlaying())
    assert not r.retiring and r.lines == ["Weiter"]
    show('Test <span class="cloze">Geheim</span><div hidden>Nein</div>', 'question')
    assert r.lines == ['Test Lücke'], r.lines
    show('Frage <span class="cloze-inactive">Alt</span>'
         '<span class="cloze"><b>Neu</b> eins</span> und <span class="cloze">Zwei</span>'
         '<div hidden><span class="cloze">Unsichtbar</span></div><hr id="answer">Zusatz', 'answer')
    assert r.lines == ['Neu eins', 'Zwei'], r.lines
    show('Test<hr id="answer">5 mg/kg KG i.v.<br>Weiter.', 'answer')
    assert r.lines == ['5 Milligramm pro Kilogramm Körpergewicht intravenös','Weiter.'], r.lines
    until(lambda: r.player.isPlaying())
    QTest.qWait(250)
    r.speed(.1)
    r.speed(.1)
    until(lambda: r.player.isPlaying() and r.player.position()>100)
    assert r.player.playbackRate()==1 and r.rendered.exists()
    assert stored["speed"]==1.2
    r.pause()
    assert r.paused
    r.pause()
    until(lambda: r.index == 2)
    assert len(r.files)==2
    r.seek(-1)
    until(lambda: r.player.isPlaying())
    show("Nur die Frage", "question")
    assert r.rate==1.2
    dict(keys)["Shift+Down"]()
    assert stored["speed"]==1.1
    show('<span class="cloze">Abdominale Myomabtragung</span>', "answer")
    assert r.rate==1.1 and r.lines==["Abdominale Myom Abtragung"]
    until(lambda: r.player.isPlaying())
    external.change('Myomabtragung',None,dict(state='ok',spoken='Myom-Abtragung',active='Myom-Abtragung'))
    r.replay()
    until(lambda: r.lines)
    assert r.lines==['Abdominale Myom-Abtragung'],r.lines
    import wave
    show("Im MRT und CT bei MS.", "question")
    until(lambda: r.player.isPlaying())
    with wave.open(str(r.files[0])) as audio:
        assert audio.getnframes() > audio.getframerate()
    for rate in (1.5, 2.0):
        sk.cfg["speed"] = rate
        heard = []
        def record(state):
            if state == r.player.PlaybackState.PlayingState:
                heard.append(r.index)
        r.player.playbackStateChanged.connect(record)
        show("Welche Diagnostik ist sinnvoll?<br>CT<br>MRT", "question")
        until(lambda: r.index == 3)
        print("sequence",rate,heard,flush=True)
        assert heard == [0,1,2], heard
        r.player.playbackStateChanged.disconnect(record)
    show("Langer Satz mit sehr vielen Worten zur Prüfung der unterbrochenen Wiedergabe. " * 3, "question")
    QTest.qWait(120)
    start = time.monotonic()
    show("CT", "answer")
    until(lambda: r.player.isPlaying())
    print("switch seconds",time.monotonic()-start,flush=True)
    loaded = []
    page.loadFinished.connect(loaded.append)
    page.setHtml('<div id="qa" style="opacity:0">'+sk.mark("Erste Zeile<br>Zweite Zeile",None,"reviewQuestion")+'</div>')
    until(lambda: loaded)
    r.show("question")
    QTest.qWait(150)
    page.runJavaScript("document.getElementById('qa').style.opacity='1'")
    QTest.qWait(400)
    assert r.lines == ["Erste Zeile","Zweite Zeile"],r.lines
    until(lambda: r.player.isPlaying())
    assert r.index == 0
    assert not list(Path(r.folder.name).glob("*.cancel"))
    loaded = []
    page.loadFinished.connect(loaded.append)
    page.setHtml('<div id="qa">'+sk.mark('<div id="first" hidden>Frage</div>Antwort',None,'reviewQuestion')+'</div>')
    until(lambda: loaded)
    r.show("question")
    QTest.qWait(20)
    page.runJavaScript("document.getElementById('first').hidden=false")
    until(lambda: r.lines)
    assert r.lines == ["Frage", "Antwort"],r.lines
    show('Frage <span class="cloze"><span class="cloze-replacer">?</span>'
         '<span class="cloze-hidden">Geheim</span></span>', 'answer')
    assert r.lines == ["Frage Lücke"], r.lines
    sk.on_reveal((False,None), f"sprechkarte-reveal:{sk.marker-1}:Alt", aqt.mw.reviewer)
    assert r.lines == ["Frage Lücke"]
    sk.on_reveal((False,None), f"sprechkarte-reveal:{sk.marker}:Neu", aqt.mw.reviewer)
    assert r.lines == ["Neu"]

    # Switch Beim Aufdecken to "Gesamten Text vorlesen" (cloze_only=False)
    sk.apply_settings(dict(cloze_only=False))
    # Ordinary non-cloze Basic card still reads only the back (no FrontSide duplication)
    show('Vorderseite<hr id="answer">Nur Rückseite.', 'answer')
    assert r.lines == ['Nur Rückseite.'], r.lines
    # Standard cloze card rereads entire visible card text including question context
    show('Frage <span class="cloze-inactive">Alt</span> '
         '<span class="cloze"><b>Neu</b> eins</span> und <span class="cloze">Zwei</span>'
         '<div hidden><span class="cloze">Unsichtbar</span></div><hr id="answer">Zusatz', 'answer')
    assert r.lines == ['Frage Alt Neu eins und Zwei', 'Zusatz'], r.lines
    # Live toggle back to True while on answer side immediately replays clozes only
    sk.apply_settings(dict(cloze_only=True))
    until(lambda: r.lines == ['Neu eins', 'Zwei'])
    # Switch back to False and verify real One-by-One reveal via pycmd -> on_reveal
    sk.apply_settings(dict(cloze_only=False))
    show('Therapie: '
         '<span class="cloze one-by-one"><span class="cloze-replacer cloze-hint">[Th.]</span>'
         '<span class="cloze-hidden" style="display:none">Heparin</span></span> und '
         '<span class="cloze one-by-one"><span class="cloze-replacer cloze-hint">[Ko.]</span>'
         '<span class="cloze-hidden" style="display:none">Blutung</span></span>', 'answer')
    assert r.lines == ['Therapie: Lücke: Therapie und Lücke: Komplikation'], r.lines
    page.runJavaScript("window.msgs=[]; window.pycmd=m=>msgs.push(m); document.querySelector('.cloze').textContent='Heparin'")
    msgs = []
    def grab_msgs():
        if not msgs:
            page.runJavaScript("window.msgs", lambda v: msgs.extend(v or []))
        return bool(msgs)
    until(grab_msgs)
    sk.on_reveal((False, None), msgs[0], aqt.mw.reviewer)
    assert r.lines == ['Heparin'], r.lines
    assert 'Blutung' not in ' '.join(r.lines)
    msgs.clear()
    page.runJavaScript("window.msgs=[]; document.querySelectorAll('.cloze')[1].textContent='Blutung'")
    until(grab_msgs)
    sk.on_reveal((False, None), msgs[0], aqt.mw.reviewer)
    assert r.lines == ['Therapie: Heparin und Blutung'], r.lines
    r.end()
    sk.apply_settings(dict(auto_question=True, auto_answer=False))
    show('Therapie: <span class="cloze"><span class="cloze-replacer cloze-hint">[Th.]</span>'
         '<span class="cloze-hidden" style="display:none">Heparin</span></span>', 'answer')
    assert r.lines == ['Therapie: Lücke: Therapie'], r.lines
    page.runJavaScript("document.querySelector('.cloze').textContent='Heparin'")
    sk.on_reveal((False, None), f"sprechkarte-reveal:{sk.marker}:Heparin", aqt.mw.reviewer)
    QTest.qWait(120)
    assert r.lines == ['Therapie: Lücke: Therapie']
    r.replay()
    until(lambda: r.lines)
    assert r.lines == ['Therapie: Heparin'], r.lines
    r.show("answer")
    QTest.qWait(160)
    assert not r.lines and not r.reading and not r.empty
    r.end()
    sk.apply_settings(dict(auto_answer=True))
    sk.apply_settings(dict(cloze_only=True))
    r.end()
    assert not r.player.isPlaying()
    aqt.mw.state = "deckBrowser"
    r.schedule_unload("deckBrowser")
    r.idle.start(10)
    until(lambda: not r.running())
    assert not r.ready and not r.problem
    assert not errors, errors
    print("PASS: cloze, answer, stale audio, pause, auto advance, previous, stop")
finally:
    r.close()
    temp.cleanup()
