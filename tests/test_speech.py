import json
import sys
import unittest
from pathlib import Path

root = Path(__file__).resolve().parents[1] / "sprechkarte"
sys.path.insert(0, str(root))
from speech import sentences

terms = json.loads((root / "config.json").read_text())["pronunciation"]


class MedicalSpeech(unittest.TestCase):
    def test_examples(self):
        for text, expected in [
            ("V. a. TVT", "Verdacht auf tiefe Venenthrombose"),
            ("v. a. i. v.", "vor allem intravenös"),
            ("0.05 mg/kg KG p.o.", "0,05 Milligramm pro Kilogramm Körpergewicht per os"),
            ("Na⁺ ≥135 mmol/l", "Natriumion größer oder gleich 135 Millimol pro Liter"),
            ("120/80 mmHg", "120 zu 80 Millimeter Quecksilbersäule"),
            ("5–10 µg/kg/min", "5 bis 10 Mikrogramm pro Kilogramm pro Minute"),
            ("2× täglich", "2 mal täglich"),
            ("A. Antwort", "A. Antwort"),
            ("RR", "RR"),
            ("CTG", "CTG"),
            ("M. Crohn", "Morbus Krohn"),
            ("Typ III", "Typ drei"),
            ("SpO₂ 98%", "periphere Sauerstoffsättigung 98 Prozent"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(" ".join(sentences(text,terms)), expected)

    def test_sentence_boundary(self):
        self.assertEqual(sentences("Gabe i.v. Der Wert", terms), ["Gabe intravenös.", "Der Wert"])

    def test_user_rules(self):
        self.assertEqual(sentences("RR. RR", dict(terms, RR="Blutdruck")), ["Blutdruck.", "Blutdruck"])

    def test_dictionary(self):
        for key, value in terms.items():
            self.assertEqual(sentences(key, terms), [value], key)

    def test_pronunciation(self):
        self.assertEqual(sentences("der 1. Generation i.v.", terms), ["der ersten Generation intravenös"])
        self.assertEqual(sentences("② EUS-FNA", terms), ["zweitens, E U S, F N A"])
        self.assertEqual(sentences("S. aureus", terms), [terms["S. aureus"]])
        self.assertEqual(sentences("Cephalo\u00adsporine", terms), ["Cephalosporine"])

    def test_pocket_terms(self):
        lex = json.loads((root/'lexicon.json').read_text())['terms'] | terms
        for raw, spoken in [('20. SSW','zwanzigste Schwangerschaftswoche'),
                            ('in der 31. SSW','in der einunddreißigsten Schwangerschaftswoche'),
                            ('5–10 mg/kg/d','5 bis 10 Milligramm pro Kilogramm pro Tag'),
                            ('2×/d','2 mal täglich'),('MS','M S'),('pCO₂','Kohlendioxidpartialdruck'),
                            ('S. aureus','Staphylococcus aureus')]:
            self.assertEqual(sentences(raw,lex),[spoken])

    def test_parenthetical_codes(self):
        for raw, spoken in [
            ("Feinnadelaspiration (EUS-FNA)", "Feinnadelaspiration"),
            ("Feinnadelaspiration (EUS‑FNA).", "Feinnadelaspiration."),
            ("der internukleären Ophthalmoplegie (INO) betrifft", "der internukleären Ophthalmoplegie betrifft"),
            ("Multiple Sklerose (MS) und Computertomographie (CT)", "Multiple Sklerose und Computertomographie"),
            ("Elektrokardiogramm (EKG)?", "Elektrokardiogramm?"),
            ("(EUS-FNA)", "(E U S, F N A)"),
            ("Lücke (CT)", "Lücke (Ce Te)"),
            ("Bildgebung (CT)", "Bildgebung (Ce Te)"),
            ("Stadium (III)", "Stadium (III)"),
            ("Therapie (5 mg)", "Therapie (5 Milligramm)"),
            ("Pyrimidin-Antagonisten (Zytostatika)", "Pyrimidin-Antagonisten (Zytostatika)"),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(sentences(raw,terms), [spoken])
        self.assertEqual(sentences("Elektrokardiogramm\n(EKG)", terms), ["Elektrokardiogramm","(E Ka Ge)"])
