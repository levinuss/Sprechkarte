import json
from pathlib import Path
import sys
import unittest

root = Path(__file__).resolve().parents[1] / "sprechkarte"
sys.path.insert(0, str(root))
from speech import sentences
from spelling import for_voice, parts, single_code


class SpellingTests(unittest.TestCase):
    def test_measures(self):
        for raw, spoken in [("12h", "zwölf Stunden"), ("2–4 h", "zwei bis vier Stunden"), ("1 h", "eine Stunde"),
                            ("20%", "zwanzig Prozent"), ("1,05 %", "eins Komma null fünf Prozent"),
                            ("Prg. + § 5", "Prognose plus Paragraph fünf"), ("+", "plus"), ("§", "Paragraph"),
                            ("120 mg", "einhundertzwanzig Milligramm")]:
            self.assertEqual(for_voice(" ".join(sentences(raw, {}))), spoken)

    def test_ankizin(self):
        lex = json.loads((root / "lexicon.json").read_text())["terms"]
        for raw, spoken in [
            ("Lücke: %", "Lücke: Prozent"), ("Lücke: mg/dL", "Lücke: Milligramm pro Deziliter"),
            ("Ca. 20 %", "circa zwanzig Prozent"), ("1,5 mmol/L", "eins Komma fünf Millimol pro Liter"),
            ("30/min", "dreißig pro Minute"), ("60‒120°", "sechzig bis einhundertzwanzig Grad"),
            ("120/80 mmHg", "einhundertzwanzig zu achtzig Millimeter Quecksilbersäule"),
            ("β2-Rezeptor", "Beta zwei-Rezeptor"), ("α₁", "Alpha eins"),
            ("Ggf. 5 mg", "gegebenenfalls fünf Milligramm"), ("Ko.", "Ko."),
            ("37 ° C", "siebenunddreißig Grad Celsius"), ("IV°", "Grad vier"),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(for_voice(" ".join(sentences(raw, lex))), spoken)

    def test_channel_count(self):
        for raw in ("12-Kanal-EKG", "12‑Kanal‑EKG", "12 Kanal EKG"):
            for terms in ({}, {"EKG": "E Ka Ge"}):
                self.assertEqual(for_voice(" ".join(sentences(raw, terms))), "zwölf Kanal E-Ka-Ge")

    def test_examples(self):
        for text, code in [('E Ka Ge','EKG'),('Ce O Pe De','COPD'),('M S','MS'),
                           ('CT','CT'),('Ha Be A eins Ce','HBA1C'),('Pe Te Te','PTT'),
                           ('Em Er Te','MRT'),('Ce De acht','CD8'),('RR','RR')]:
            self.assertEqual(single_code(text),code)
            self.assertEqual(len(for_voice(text).split("-")),len(code))

    def test_lexicon(self):
        for term, value in json.loads((root/'lexicon.json').read_text())['terms'].items():
            if value.replace(' ','') == term:
                self.assertEqual(single_code(value),term)

    def test_one_voice(self):
        self.assertEqual(for_voice("Im Em Er Te und im Ce Te."), "Im Em-Er-Te und im Ze-Te.")
        self.assertEqual(for_voice("Bei M S ist das Z N S betroffen."),"Bei Em-Es ist das Zet-En-Es betroffen.")
        self.assertEqual(for_voice("EKG, COPD und RR!"),"E-Ka-Ge, Ze-O-Pe-De und Er-Er!")
        self.assertEqual(for_voice("Stadium III (COVID)"),"Stadium III (COVID)")

    def test_sentence(self):
        self.assertEqual(list(parts('Im CT bei M S.')),[(False,'Im'),(True,'CT'),(False,'bei'),(True,'MS')])
        self.assertEqual(list(parts("E U S, F N A")),[(True,'EUS'),(True,'FNA')])
        for word in ('Stadium IV', 'Es ist', 'DOAK', 'COVID', 'Schwangerschaftswoche'):
            self.assertEqual(list(parts(word)),[(False,word)])
        self.assertEqual(sentences('Text '*31+'MRT bei MS', {'MRT':'Em Er Te'})[-1],'Em Er Te bei MS')

class NumericAnswers(unittest.TestCase):
    def test_numeric_answers(self):
        for raw, spoken in [
            ("0.125 mg", "null Komma eins zwei fünf Milligramm"),
            ("42", "zweiundvierzig"), ("12.", "zwölf."),
            ("3,05", "drei Komma null fünf"), ("−2,5 °C", "minus zwei Komma fünf Grad Celsius"),
            ("1.000 IE", "eintausend internationale Einheiten"),
            ("2–4 Tage", "zwei bis vier Tage"), ("3× täglich", "drei mal täglich"),
            ("007", "null null sieben"), ("HbA1c", "HbA1c"),
            ("12 Lücken", "zwölf Lücken"), ("5 + 7", "fünf plus sieben"),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(for_voice(" ".join(sentences(raw, {}))), spoken)

    def test_nerves(self):
        terms = json.loads((root / "config.json").read_text())["pronunciation"]
        for raw, spoken in [
            ("N.", "Nervus"), ("N. ulnaris", "Nervus ulnaris"),
            ("N.opticus", "Nervus opticus"), ("N. facialis", "Nervus fazialis"),
            ("N. meningitidis", "Neisseria meningitidis"),
            ("N. gonorrhoeae", "Neisseria gonorrhoeae"),
            ("N. Antwort", "N. Antwort"),
        ]:
            self.assertEqual(" ".join(sentences(raw, terms)), spoken)
        self.assertEqual(sentences("N. ulnaris", {"N. ulnaris": "eigene Regel"}), ["eigene Regel"])
