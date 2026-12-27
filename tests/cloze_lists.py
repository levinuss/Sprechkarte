"""Run with Anki's Python and QT_QPA_PLATFORM=offscreen."""
import json
from pathlib import Path
import unittest
from aqt.qt import QApplication
from PyQt6.QtWebEngineCore import QWebEnginePage
from PyQt6.QtTest import QTest

root = Path(__file__).resolve().parents[1] / 'sprechkarte'
app = QApplication.instance() or QApplication(['test'])
page = QWebEnginePage()
script = (root/'read.js').read_text()
gap = '<span class="cloze">Wert</span>'


class ClozeLists(unittest.TestCase):
    def run_js(self, js):
        result = []
        page.runJavaScript(js, result.append)
        for _ in range(250):
            if result:
                return result[0]
            QTest.qWait(10)
        self.fail('JS timeout')

    def read_raw(self, html, side='question', *, cloze_only=True, read_prompt=True, marker=1, prompt_only=False):
        args = dict(marker=marker, side=side, selector='#qa', ignore='script',
                    clozeOnly=cloze_only, readPrompt=read_prompt, promptOnly=prompt_only)
        body = '<div id="qa">' + html + f'<span hidden data-sprechkarte="{marker}"></span></div>'
        return self.run_js('document.body.innerHTML=' + json.dumps(body) +
                           ';(' + script + ')(' + json.dumps(args) + ')')

    def read(self, html, side='question', *, cloze_only=True, read_prompt=True, marker=1):
        value = self.read_raw(html, side, cloze_only=cloze_only, read_prompt=read_prompt, marker=marker)
        if isinstance(value, str):
            return ' '.join(value.split())
        return value

    def test_prompt_only_never_returns_or_observes_answers(self):
        self.run_js("window.msgs=[]; window.pycmd=m=>msgs.push(m)")
        hidden = ('<span class="cloze"><span class="cloze-replacer cloze-hint">[Art]</span>'
                  '<span class="cloze-hidden" style="display:none">Geheim</span></span>')
        def probe(html):
            return self.read_raw(html, "answer", prompt_only=True, cloze_only=False)
        self.assertEqual(probe("Was? " + hidden).split(), ["Was?", "Lücke:", "Art"])
        self.run_js("document.querySelector('.cloze').textContent='Geheim'")
        self.assertEqual(self.run_js("msgs"), [])
        for html in ("Rückseite", gap, gap + hidden, hidden.replace('class="cloze">', 'class="cloze">Teil')):
            self.assertEqual(probe(html), {"skip": True})

    def test_incremental(self):
        self.run_js("window.msgs=[]; window.pycmd=m=>msgs.push(m)")
        def hidden(value):
            return ('<span class="cloze one-by-one"><span class="cloze-replacer cloze-hint">[Art]</span>'
                    '<span class="cloze-hidden">'+value+'</span></span>')
        self.assertEqual(self.read("Was? "+hidden("Alpha Beta")+hidden("Gamma"), "answer", cloze_only=True),
                         "Was? Lücke: Art, Lücke: Art")
        self.run_js("let el=document.querySelector('.cloze'); el.prepend('Alpha '); el.lastChild.textContent='Beta'")
        self.run_js("el.textContent='Alpha Beta'")
        self.run_js("document.querySelectorAll('.cloze')[1].textContent='Gamma'")
        self.assertEqual(self.run_js('msgs'), ['sprechkarte-reveal:1:'+s for s in ('Alpha', 'Beta', 'Gamma')])

    def test_switch_while_partially_revealed(self):
        self.run_js("window.msgs=[]; window.pycmd=m=>msgs.push(m)")
        def gap(value):
            return f'<span class="cloze"><span class="cloze-hidden">{value}</span></span>'
        self.read("Liste: "+gap("Eins")+" und "+gap("Zwei")+" und "+gap("Drei"), "answer")
        def switch(only):
            args = dict(marker=1, side='answer', selector='#qa', ignore='script', clozeOnly=only)
            return self.run_js('(' + script + ')(' + json.dumps(args) + ')')
        self.run_js("document.querySelectorAll('.cloze')[0].textContent='Eins'")
        self.assertNotIn("Zwei", switch(False))
        self.run_js("document.querySelectorAll('.cloze')[1].textContent='Zwei'")
        self.assertNotIn("Drei", switch(True))
        self.run_js("document.querySelectorAll('.cloze')[2].textContent='Drei'")
        msgs = [' '.join(x.split()) for x in self.run_js('msgs')]
        self.assertEqual(msgs, ['sprechkarte-reveal:1:Eins',
                                'sprechkarte-reveal:1:Zwei',
                                'sprechkarte-reveal:1:Drei'])

    def test_incremental_full_text_mode(self):
        self.run_js("window.msgs=[]; window.pycmd=m=>msgs.push(m)")
        def hidden(hint, value):
            return (f'<span class="cloze one-by-one" data-cloze="{value}">'
                    f'<span class="cloze-replacer cloze-hint">[{hint}]</span>'
                    f'<span class="cloze-hidden" style="display:none">{value}</span></span>')
        html = f"Therapie bei KHK: {hidden('Th.', 'Alpha Beta')} und {hidden('Ko.', 'Gamma')}"
        initial = self.read(html, "answer", cloze_only=False, marker=2)
        self.assertEqual(initial, "Therapie bei KHK: Lücke: Therapie und Lücke: Komplikation")
        self.assertNotIn("Alpha", initial)
        self.assertNotIn("Beta", initial)
        self.assertNotIn("Gamma", initial)

        # Partial word-by-word reveal of first cloze: speaks the newly visible words, no leak of Beta or Gamma.
        self.run_js("(() => { const el = document.querySelector('.cloze'); el.prepend('Alpha '); el.querySelector('.cloze-hidden').textContent = 'Beta'; })()")
        # Full reveal of first cloze: second cloze stays safe placeholder.
        self.run_js("document.querySelector('.cloze').textContent = 'Alpha Beta'")
        # Reveal second cloze: complete text with all answers.
        self.run_js("document.querySelectorAll('.cloze')[1].textContent = 'Gamma'")

        msgs = [' '.join(m.split()) for m in self.run_js('msgs')]
        self.assertEqual(msgs, [
            'sprechkarte-reveal:2:Alpha',
            'sprechkarte-reveal:2:Beta',
            'sprechkarte-reveal:2:Therapie bei KHK: Alpha Beta und Gamma',
        ])
        for msg in msgs[:2]:
            self.assertNotIn("Gamma", msg)
        self.assertNotIn("Beta", msgs[0])

    def test_incremental_full_text_waiting_and_mid_replay(self):
        self.run_js("window.msgs=[]; window.pycmd=m=>msgs.push(m)")
        html = (
            'Frage: '
            '<span class="cloze one-by-one"><span class="cloze-replacer">?</span>'
            '<span class="cloze-hidden" style="display:none">Eins</span></span>'
            ' sowie '
            '<span class="cloze one-by-one"><span class="cloze-replacer cloze-hint">[Di.]</span>'
            '<span class="cloze-hidden" style="display:none">Zwei</span></span>'
        )
        # With readPrompt=False, waits until a cloze is revealed.
        self.assertEqual(self.read_raw(html, "answer", cloze_only=False, read_prompt=False, marker=3),
                         {"waiting": True})
        self.run_js("document.querySelector('.cloze').textContent='Eins'")
        msgs = [' '.join(m.split()) for m in self.run_js('msgs')]
        self.assertEqual(msgs, ['sprechkarte-reveal:3:Eins'])
        self.assertNotIn("Zwei", msgs[0])

        # Mid-card replay (one revealed, one still hidden) respects both modes without leaking hidden text.
        mid_html = (
            'Frage: <span class="cloze one-by-one">Eins</span> sowie '
            '<span class="cloze one-by-one"><span class="cloze-replacer cloze-hint">[Di.]</span>'
            '<span class="cloze-hidden" style="display:none">Zwei</span></span>'
        )
        self.assertEqual(self.read(mid_html, "answer", cloze_only=True, marker=4), "Eins")
        full_mid = self.read(mid_html, "answer", cloze_only=False, marker=5)
        self.assertEqual(full_mid, "Eins")
        self.assertNotIn("Zwei", full_mid)

    def test_incremental_full_text_numbered_list_and_simultaneous(self):
        self.run_js("window.msgs=[]; window.pycmd=m=>msgs.push(m)")
        def bare(value):
            return ('<span class="cloze one-by-one"><span class="cloze-replacer">[...]</span>'
                    f'<span class="cloze-hidden" style="display:none">{value}</span></span>')
        html = f"Symptome?<br>① {bare('Fieber')}<br>② {bare('Husten')}"
        self.assertEqual(self.read(html, "answer", cloze_only=False, marker=6), "Symptome? zwei Lücken")
        self.run_js("document.querySelectorAll('.cloze')[0].textContent='Fieber'")
        self.run_js("document.querySelectorAll('.cloze')[1].textContent='Husten'")
        msgs = [' '.join(m.split()) for m in self.run_js('msgs')]
        self.assertEqual(msgs, [
            'sprechkarte-reveal:6:Fieber',
            'sprechkarte-reveal:6:① Fieber ② Husten',
        ])

        # Simultaneous reveal of all clozes fires once with full text.
        self.run_js("window.msgs=[]")
        self.read(html, "answer", cloze_only=False, marker=7)
        self.run_js("(() => { const cs = document.querySelectorAll('.cloze'); cs[0].textContent = 'Fieber'; cs[1].textContent = 'Husten'; })()")
        msgs = [' '.join(m.split()) for m in self.run_js('msgs')]
        self.assertEqual(msgs, ['sprechkarte-reveal:7:① Fieber ② Husten'])

    def test_standard_cloze_and_basic_modes(self):
        # Standard cloze without #answer
        cloze_plain = 'Die <span class="cloze">Mitralklappe</span> liegt links.'
        self.assertEqual(self.read(cloze_plain, 'answer', cloze_only=True), 'Mitralklappe')
        self.assertEqual(self.read(cloze_plain, 'answer', cloze_only=False), 'Die Mitralklappe liegt links.')

        # Word-part cloze preserves German compound in full-text mode
        compound = '<span class="cloze">Hepato</span>toxizität'
        self.assertEqual(self.read(compound, 'answer', cloze_only=True), 'Hepato')
        self.assertEqual(self.read(compound, 'answer', cloze_only=False), 'Hepatotoxizität')

        # Cloze followed by <hr id="answer">Zusatz (active clozes before #answer)
        cloze_extra = (
            'Frage <span class="cloze-inactive">Alt</span> '
            '<span class="cloze"><b>Neu</b> eins</span> und <span class="cloze">Zwei</span>'
            '<div hidden><span class="cloze">Unsichtbar</span></div>'
            '<hr id="answer">Zusatz'
        )
        self.assertEqual(self.read(cloze_extra, 'answer', cloze_only=True), 'Neu eins Zwei')
        self.assertEqual(self.read(cloze_extra, 'answer', cloze_only=False),
                         'Frage Alt Neu eins und Zwei Zusatz')

        # Cloze template that repeats FrontSide before #answer must NOT duplicate FrontSide
        front_and_back = (
            'Frage <span class="cloze" data-cloze="Neu">[...]</span>'
            '<hr id="answer">'
            'Frage <span class="cloze">Neu</span>'
        )
        self.assertEqual(self.read(front_and_back, 'answer', cloze_only=True), 'Neu')
        self.assertEqual(self.read(front_and_back, 'answer', cloze_only=False), 'Frage Neu')

        # Ordinary non-cloze Basic card: #answer always skips FrontSide in BOTH modes
        basic = 'Vorderseite<hr id="answer">Rückseite'
        self.assertEqual(self.read(basic, 'answer', cloze_only=True), 'Rückseite')
        self.assertEqual(self.read(basic, 'answer', cloze_only=False), 'Rückseite')

        # ProjektAnki layout: full-text mode reads only main #text, not header/buttons
        pa = (
            '<div id="header-container">Timer</div>'
            '<div id="container-content">'
            '<div hidden id="text">Versteckt</div>'
            '<div id="text">Wirkstoff: <span class="cloze">Heparin</span></div>'
            '</div>'
            '<div id="container-buttons">Quelle</div>'
        )
        self.assertEqual(self.read(pa, 'answer', cloze_only=True), 'Heparin')
        self.assertEqual(self.read(pa, 'answer', cloze_only=False), 'Wirkstoff: Heparin')

    def test_lists(self):
        for html in (f'① {gap}<br>② {gap}', f'1. {gap}, 2. {gap}',
                     f'<ol><li>{gap}</li><li>{gap}</li></ol>'):
            self.assertEqual(self.read('Frage?<br>'+html), 'Frage? zwei Lücken')
            self.assertEqual(self.read(html, 'answer'), 'Wert Wert')
        self.assertEqual(self.read(f'① {gap}<br>② {gap}<br>③ {gap}'), 'drei Lücken')

    def test_hints(self):
        group = '<span class="cloze" data-cloze="Geheim">[<b>Wirkstoffgruppe</b>]</span>'
        route = '<span class="cloze" data-cloze="i.v.">[Applikation]</span>'
        self.assertEqual(self.read(f'{group} {route}'), 'Lücke: Wirkstoffgruppe, Lücke: Applikation')
        self.assertEqual(self.read(f'① {gap}<br>② {route}'), '① Lücke ② Lücke: Applikation')
        self.assertEqual(self.read(f'① {group}<br>② {route}'),
                         '① Lücke: Wirkstoffgruppe ② Lücke: Applikation')
        self.assertEqual(self.read('Wirkung durch '+group), 'Wirkung durch Lücke: Wirkstoffgruppe')
        for marker in ('[...]','[…]','[ ]','[. . .]','Geheim'):
            self.assertEqual(self.read(f'<span class="cloze">{marker}</span>'), 'Lücke')
        self.assertEqual(self.read('<span class="cloze">[Wert]</span>', 'answer'), '[Wert]')

    def test_ankizin_prompts(self):
        for short, full in [("PPh.", "Pathophysiologie"), ("Ko.", "Komplikation"),
                            ("Ät.", "Ätiologie"), ("+/-", "plus oder minus"), ("M.", "M.")]:
            self.assertEqual(self.read(f'<span class="cloze">[{short}]</span>'), "Lücke: " + full)
            self.assertEqual(self.read(short), short)

    def test_extra_text(self):
        self.assertEqual(self.read(f'① Wirkung durch {gap}<br>② {gap}toxizität'),
                         '① Wirkung durch Lücke ② Lücke toxizität')
        self.assertEqual(self.read(f'① {gap}<br>② {gap} zusätzlich'), '① Lücke ② Lücke zusätzlich')
        self.assertEqual(self.read('① Lücke<br>② Lücke'), '① Lücke ② Lücke')
        self.assertEqual(self.read(f'{gap} {gap}'), 'Lücke Lücke')


if __name__ == '__main__':
    unittest.main()
