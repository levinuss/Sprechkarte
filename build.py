"""Build the portable desktop add-on without the separately hosted ONNX model."""
from pathlib import Path
import json
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED

root = Path(__file__).resolve().parent
src = root / "sprechkarte"
files = ["__init__.py", "read.js", "speech.py", "pocket_worker.py",
         "config.json", "config.md", "tempo.py", "lexicon.json", "decisions.py",
         "ui.py", "spelling.py", "installer.py", "setup_ui.py",
         "model_assets.py", "backend.py", "onnx_worker.py"]
locks = sorted(src.glob("runtime-onnx*.txt"))
if not locks:
    raise RuntimeError("Missing pinned ONNX runtime dependencies")
files.extend(p.name for p in locks)
files.extend(p.name for p in sorted(src.glob("mobile*")) if p.suffix in {".py", ".js"})
files.append("updates.py")


def build(ankiweb):
    name = "Sprechkarte-AnkiWeb.ankiaddon" if ankiweb else "Sprechkarte.ankiaddon"
    manifest = json.loads((src / "manifest.json").read_text())
    if ankiweb:
        # AnkiWeb supplies the numeric package ID at install time. Anki
        # checks conflicts in both directions, including later file installs.
        manifest["conflicts"] = ["sprechkarte"]
        manifest["name"] += " (Public Beta)"
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        package = Path(tmp) / name
        with ZipFile(package, "w", ZIP_DEFLATED, compresslevel=1) as archive:
            archive.write(root / "MODEL.md", "MODEL.md")
            archive.write(root / "LICENSE", "LICENSE")
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
            for filename in files:
                archive.write(src / filename, filename)
        with ZipFile(package) as archive:
            bad = archive.testzip()
            if bad:
                raise RuntimeError(f"Corrupt archive member: {bad}")
        package.replace(root / package.name)


if __name__ == "__main__":
    build(False)
    build(True)
