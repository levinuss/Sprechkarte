"""Generate synthetic listening samples with a clean packaged macOS install."""
import argparse
from array import array
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import wave
from zipfile import ZipFile

cases = [
    ("12h", "zwölf Stunden"),
    ("20%", "zwanzig Prozent"),
    ("42", "zweiundvierzig"),
    ("N. ulnaris", "Nervus ulnaris"),
    ("5–10 mg", "fünf bis zehn Milligramm"),
    ("3,05", "drei Komma null fünf"),
    ("12-Kanal-EKG", "zwölf Kanal E-Ka-Ge"),
]
parser = argparse.ArgumentParser()
parser.add_argument("--evaluate", action="store_true")
args = parser.parse_args()
out = Path("voice-report").resolve()
out.mkdir(exist_ok=True)
with tempfile.TemporaryDirectory() as tmp:
    addon = Path(tmp) / "addon"
    with ZipFile("Sprechkarte-AnkiWeb.ankiaddon") as z:
        z.extractall(addon)
    sys.path.insert(0, str(addon))
    from installer import Install
    from speech import sentences
    from spelling import for_voice

    terms = json.loads((addon / "lexicon.json").read_text())["terms"]
    terms.update(json.loads((addon / "config.json").read_text())["pronunciation"])
    requests = []
    report = ["Clip | Input | Expected speech | Seconds | Peak", "---|---|---|---|---"]
    for i, (raw, expected) in enumerate(cases if args.evaluate else cases[:1]):
        lines = sentences(raw, terms)
        assert len(lines) == 1 and for_voice(lines[0]) == expected, (raw, lines)
        requests.append(json.dumps([i, lines[0]]))
        (out / f"{i}.wav").unlink(missing_ok=True)
    paths = Install(base=Path(tmp) / "runtime").install()
    result = subprocess.run(
        [paths["python"], "-I", addon / "pocket_worker.py", out],
        input="\n".join(requests) + "\n", text=True, stdout=subprocess.PIPE,
        check=True, timeout=180,
    )
    assert result.stdout.splitlines() == ["ok"] * len(requests), result.stdout
    for i in range(len(requests)):
        raw, expected = cases[i]
        with wave.open(str(out / f"{i}.wav")) as audio:
            assert (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) == (24000, 1, 2)
            frames = audio.getnframes()
            samples = array("h", audio.readframes(frames))
            assert len(samples) == frames and 2400 < frames < 240000, raw
            peak = max(map(abs, samples))
            assert peak > 100, raw
            report.append(f"{i}.wav | {raw} | {expected} | {frames / 24000:.2f} | {peak}")
    print("\n".join(report))
    (out / "report.md").write_text("\n".join(report) + "\n")
