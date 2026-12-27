"""German speech normalization. Expand literal terms once, longest match first."""
import re
from functools import lru_cache

if __package__:
    from .spelling import cardinal, safe_cut
else:
    from spelling import cardinal, safe_cut

UNITS = {
    "mg": "Milligramm", "µg": "Mikrogramm", "μg": "Mikrogramm",
    "mcg": "Mikrogramm", "g": "Gramm", "kg": "Kilogramm",
    "ml": "Milliliter", "mL": "Milliliter", "l": "Liter", "L": "Liter",
    "dl": "Deziliter", "dL": "Deziliter", "mmol": "Millimol",
    "µmol": "Mikromol", "nmol": "Nanomol", "mol": "Mol",
    "ng": "Nanogramm", "pg": "Pikogramm", "mmHg": "Millimeter Quecksilbersäule",
    "µL": "Mikroliter", "μL": "Mikroliter", "µl": "Mikroliter", "μl": "Mikroliter",
    "µm": "Mikrometer", "μm": "Mikrometer", "μmol": "Mikromol", "dB": "Dezibel",
    "°": "Grad", "‰": "Promille", "m": "Meter", "cm": "Zentimeter", "mm": "Millimeter", "m²": "Quadratmeter",
    "h": "Stunde", "min": "Minute", "s": "Sekunde", "°C": "Grad Celsius",
    "%": "Prozent", "IE": "internationale Einheiten", "bpm": "Schläge pro Minute",
}
UNIT = "(?:" + "|".join(sorted(UNITS, key=len, reverse=True)) + ")"
MEASURE = re.compile(rf"(?<=\d) *({UNIT}(?: */ *{UNIT})*)(?!\w)")


@lru_cache(maxsize=3)
def term_pattern(keys):
    terms = [re.escape(k) for k in sorted(keys, key=len, reverse=True) if k]
    return re.compile(r"(?<!\w)(?:" + "|".join(terms) + r")(?!\w)")


def week(match):
    n = int(match[2])
    if not 1 <= n <= 45:
        return match[0]
    small = "null eins zwei drei vier fünf sechs sieben acht neun zehn elf zwölf dreizehn vierzehn fünfzehn sechzehn siebzehn achtzehn neunzehn".split()
    if n < 20:
        stem = {1:"erst",3:"dritt",7:"siebt",8:"acht"}.get(n,small[n]+"t")
    else:
        tens = {2:"zwanzig",3:"dreißig",4:"vierzig"}[n//10]
        one = n%10
        stem = (("ein" if one==1 else small[one])+"und" if one else "")+tens+"st"
    return (match[1] or "")+stem+("en" if match[1] else "e")+" Schwangerschaftswoche"


# Match before dictionary expansion turns EUS-FNA into spoken letter names.
PAREN_CODE = re.compile(r"[ \t]*\([ \t]*([A-ZÄÖÜ][a-zA-ZÄÖÜäöü]{1,9}(?:[-‐‑–][A-ZÄÖÜ]{2,8})*)[ \t]*\)")


def omit_redundant_code(match):
    # A cloze can expose only the final compound, e.g. Feinnadelaspiration
    # (EUS-FNA). Never look across a line into a different revealed cloze.
    code = re.split("[-‐‑–]", match[1])[-1]
    if sum(c.isupper() for c in code) < 2 or re.fullmatch("[IVX]+", code):
        return match[0]
    before = match.string[max(0, match.start()-160):match.start()]
    phrase = re.search(r"[a-zA-ZäöüÄÖÜß -]+\Z", before)
    if not phrase:
        return match[0]
    words = phrase[0].lower().split()
    if not words or words[-1] == "lücke":
        return match[0]
    # Require the first letter at a word boundary and the last in the
    # final word. Intermediate letters may occur inside German compounds.
    text = " ".join(words[-len(code)-1:])
    i = len(text)
    for letter in reversed(code[1:].lower()):
        end = text.rfind(letter, 0, i)
        if end < 0 or (i == len(text) and end < text.rfind(" ")):
            return match[0]
        i = end
    return "" if re.search(r"\b" + code[0].lower(), text[:i]) else match[0]


def normalize(text, dictionary):
    text = text.replace("\xa0", " ").replace("\u202f", " ")
    text = re.sub(r"[\u00ad\u200b\ufeff]", "", text)
    text = PAREN_CODE.sub(omit_redundant_code, text)
    text = re.sub(r"(?<![\w.,])(der |zur |einer )?(\d{1,2})\. *SSW\b", week, text)
    text = re.sub(r"(?<=\d) *([µμm]?g|[mM]?[lL])/kg/d\b", lambda m: " " + UNITS.get(m[1],m[1]) + " pro Kilogramm pro Tag", text)
    text = re.sub(r"(?<=\d) *([µμm]?g|m[Ll])/d\b", lambda m: " " + UNITS[m[1]] + " pro Tag", text)
    text = re.sub(r"(?<=\d) *[×x] */ *(?:d|Tag)\b", " mal täglich", text)
    # List markers on Ankizin cards.
    text = re.sub(r"[①-⑩]", lambda m: ("erstens", "zweitens", "drittens", "viertens",
        "fünftens", "sechstens", "siebtens", "achtens", "neuntens", "zehntens")[ord(m[0])-ord("①")] + ", ", text)
    ordinals = ("erst", "zweit", "dritt", "viert", "fünft", "sechst", "siebt", "acht", "neunt", "zehnt")
    def ordinal(match):
        suffix = "en" if match[1] else "e"
        return (match[1] or "") + ordinals[int(match[2])-1] + suffix
    text = PAREN_CODE.sub(omit_redundant_code, text)
    text = re.sub(r"(?<![\w.,])(der |zur |einer |in der )?([1-9]|10)\. +(?=Generation\b)",
                  lambda m: ordinal(m) + " ", text)
    # German thousands groups must be resolved before decimal punctuation.
    text = re.sub(r"(?<![\w.,])[1-9]\d{0,2}\.\d{3}(?!\w|\.\d)",
                  lambda m: m[0].replace(".", ""), text)
    text = re.sub(r"(?<=\d)\.(?=\d+\b)", ",", text)
    text = re.sub(r"(\d+)\s*/\s*(\d+)(?= *mmHg)", r"\1 zu \2", text)
    text = re.sub(r"(?<=\d) *[–‒−-] *(?=\d)", " bis ", text)
    text = re.sub(r"(?<!\w)(?:− *|-)(?=\d)", "minus ", text)
    text = re.sub(r"(?<=\d) */ *min\b", " pro Minute", text)
    text = re.sub(r"(?<=\d) *° +C\b", " Grad Celsius", text)
    text = re.sub(r"\bCa\.(?= *\d)", "circa ", text)
    text = re.sub(r"\b([αβ])([₁₂₃₄1-4])", lambda m:
                  ("Alpha" if m[1]=="α" else "Beta")+" "+dict(zip("1234₁₂₃₄", ["eins","zwei","drei","vier"]*2))[m[2]], text)
    text = re.sub(r"\b(III|II|IV|I)°", lambda m: "Grad "+{"I":"eins","II":"zwei","III":"drei","IV":"vier"}[m[1]], text)
    text = re.sub(r"(?<=\d) *[×x](?!\w)", " mal ", text)
    text = MEASURE.sub(lambda m: " " + " pro ".join(
        UNITS[x.strip()] for x in m[1].split("/")), text)
    # A cloze can contain a unit without its numeric value.
    text = re.sub(rf"(?<!\w)({UNIT}(?: */ *{UNIT})*)(?!\w)", lambda m:
                  " pro ".join(UNITS[u.strip()] for u in m[1].split("/"))
                  if len(m[1]) > 1 or m[1] in "%°‰" else m[1], text)
    text = re.sub(r"Kilogramm +KG\b", "Kilogramm Körpergewicht", text)
    if dictionary:
        pattern = term_pattern(tuple(dictionary))
        def expand(match):
            value = dictionary[match[0]]
            # A route abbreviation can also carry the sentence's full stop.
            if match[0] in {"i.v.", "i. v.", "p.o.", "p. o.", "s.c.", "s. c.", "i.m.", "i. m."}:
                if re.match(r" +(?:Der|Die|Das|Bei|Eine?)\b", text[match.end():]):
                    value += "."
            return value
        text = re.sub(pattern, expand, text)
    text = re.sub(r"(?<!\w)Z\. *N\. *(?=[a-zäöü])", "Zustand nach ", text)
    # Longest dictionary matches (including user rules) have priority.
    text = re.sub(r"(?<!\w)N\. *(?=meningitidis\b|gonorrhoeae\b)", "Neisseria ", text)
    text = re.sub(r"(?<!\w)N\. *(?=[a-zäöü])", "Nervus ", text)
    if text.strip() == "N.":
        text = "Nervus"
    # Separate the channel count from the letter sequence before voice synthesis.
    text = re.sub(r"(?<![\w.,])([1-9]\d{0,2})[ ‐‑–-]+Kanal[ ‐‑–-]+(?=EKG\b|E Ka Ge\b|Elektrokardiogramm\b)",
                  lambda m: cardinal(int(m[1])) + " Kanal ", text)
    text = re.sub(r"(?<!\w)Prg\.(?!\w)", "Prognose", text)
    text = re.sub(r"§§", " Paragraphen ", text)
    for symbol, spoken in {"±":"plus minus", "♂":"männlich", "♀":"weiblich", "&":"und",
                           "=":"gleich", "+":"plus", "⁺":"plus", "§":"Paragraph", "≥":"größer oder gleich", "≤":"kleiner oder gleich",
                           ">":"größer als", "<":"kleiner als", "≈":"ungefähr",
                           "≠":"ungleich", "→":"führt zu", "↑":"erhöht", "↓":"erniedrigt"}.items():
        text = text.replace(symbol, " " + spoken + " ")
    return text


def sentences(text, dictionary):
    result = []
    for line in re.split(r"\n+|(?<=[.!?])\s+", normalize(text, dictionary)):
        words = line.split()
        while words:
            cut = safe_cut(words, 32)
            result.append(" ".join(words[:cut]))
            words = words[cut:]
    return result
