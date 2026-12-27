"""German spelling shared by the standalone trainer and the Pocket worker."""
import re

SYMBOLS = "ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÜ0123456789"
# Only interpret spoken letter names in sequences, never isolated words like "Es".
_NAMES = dict(zip("A Be Ce De E Ef Ge Ha I Jot Ka El Em En O Pe Ku Er Es Te U Fau We Ix Ypsilon Zett Ä Ö Ü null eins zwei drei vier fünf sechs sieben acht neun".split(), SYMBOLS))
_SPOKEN = {symbol: name for name, symbol in _NAMES.items()}
_SPOKEN.update(C="Ze", Z="Zet")
_NAMES.update({c:c for c in SYMBOLS})
_UNIT = "(?:" + "|".join(sorted(_NAMES, key=len, reverse=True)) + ")"
_TOKEN = re.compile(rf"(?<!\w)(?:{_UNIT}(?: +{_UNIT})+|[A-ZÄÖÜ][A-ZÄÖÜ0-9]{{1,7}})(?!\w)")
_WORDS = set("AIDS COVID NATO STIKO DOAK UND ODER NICHT KEIN KEINE MIT BEI DIE DER DAS EIN EINE NUR IM IN AM VON AUF ZUM ZUR IST SIND WIE WAS WARUM WANN WELCHE WELCHER WELCHES".split())


def _code(match):
    token = match[0]
    if " " in token:
        units = token.split()
        if all(_NAMES[u].isdigit() for u in units):
            return None
        code = "".join(_NAMES[u] for u in units)
    elif token in _WORDS or re.fullmatch(r"X{0,3}(IX|IV|V?I{0,3})", token):
        return None
    else:
        code = token
    return code


_SMALL = "null eins zwei drei vier fünf sechs sieben acht neun zehn elf zwölf dreizehn vierzehn fünfzehn sechzehn siebzehn achtzehn neunzehn".split()
_TENS = "null zehn zwanzig dreißig vierzig fünfzig sechzig siebzig achtzig neunzig".split()


def cardinal(n):
    if n < 20:
        return _SMALL[n]
    if n < 100:
        tens, ones = divmod(n, 10)
        return (("ein" if ones == 1 else _SMALL[ones]) + "und" if ones else "") + _TENS[tens]
    scale, unit = (1000, "tausend") if n >= 1000 else (100, "hundert")
    high, low = divmod(n, scale)
    return ("ein" if high == 1 else cardinal(high)) + unit + (cardinal(low) if low else "")


def measurement(m):
    number, fraction, unit = m.groups()
    spoken = cardinal(int(number))
    if fraction:
        spoken += " Komma " + " ".join(_SMALL[int(n)] for n in fraction)
    if unit in ("Stunde", "Minute", "Sekunde"):
        if number == "1" and not fraction:
            spoken = "eine"
        else:
            unit += "n"
    return spoken + " " + unit


_MEASUREMENT = re.compile(r"(?<![\w.,])(\d{1,4})(?:,(\d+))? +(Stunde|Minute|Sekunde|Prozent|Promille|Grad|Meter|Zentimeter|Dezibel|Mikroliter|Mikrometer|Mikromol|Deziliter|Nanogramm|Pikogramm|pro Minute|Milligramm|Mikrogramm|Milliliter|Millimol|Millimeter|Gramm|Kilogramm|Liter|Grad Celsius)\b")


# Unlabelled values are common on cloze backs. Leave embedded identifiers
# alone and preserve leading zeros in codes instead of silently dropping them.
_VALUE = re.compile(r"(?<!\w)([−-]?)([0-9]+)(?:,([0-9]+))?(?!\w)")


def _value(match):
    sign, whole, fraction = match.groups()
    if len(whole) > 6 or (len(whole) > 1 and whole.startswith("0")):
        spoken = " ".join(_SMALL[int(c)] for c in whole)
    else:
        spoken = cardinal(int(whole))
    if fraction:
        spoken += " Komma " + " ".join(_SMALL[int(c)] for c in fraction)
    return ("minus " if sign else "") + spoken


def for_voice(text):
    """Keep punctuation and sentence prosody. A code is one unsplittable word."""
    def expand(match):
        code = _code(match)
        return "-".join(_SPOKEN[c] for c in code) if code else match[0]
    text = _TOKEN.sub(expand, text)
    # Resolve time-unit agreement before the generic numeric fallback.
    text = _MEASUREMENT.sub(measurement, text)
    return _VALUE.sub(_value, text)



def parts(text):
    """Identify spelled variants for the trainer without splitting the audio."""
    pos = 0
    for match in _TOKEN.finditer(text):
        code = _code(match)
        if not code:
            continue
        before = text[pos:match.start()].strip(" ,;:-–")
        if any(c.isalnum() for c in before):
            yield False, before
        yield True, code
        pos = match.end()
    tail = text[pos:].strip(" ,;:-–")
    if any(c.isalnum() for c in tail):
        yield False, tail


def single_code(text):
    chunks = list(parts(text))
    if len(chunks) == 1 and chunks[0][0]:
        return chunks[0][1]


def safe_cut(words, limit):
    """Move a sentence boundary left if it would split a spelled sequence."""
    if len(words) > limit:
        line = " ".join(words)
        boundary = len(" ".join(words[:limit]))
        for match in _TOKEN.finditer(line):
            if match.start() < boundary < match.end():
                return len(line[:match.start()].split()) or limit
    return limit
