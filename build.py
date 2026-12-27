"""Build the portable desktop add-on without the separately hosted ONNX model."""
from pathlib import Path
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED

root = Path(__file__).resolve().parent
src = root / "sprechkarte"
files = ["manifest.json", "__init__.py", "read.js", "speech.py", "pocket_worker.py",
         "config.json", "config.md", "tempo.py", "lexicon.json", "decisions.py",
         "ui.py", "spelling.py", "installer.py", "setup_ui.py",
         "model_assets.py", "backend.py", "onnx_worker.py"]
locks = sorted(src.glob("runtime-onnx*.txt"))
if not locks:
    raise RuntimeError("Missing pinned ONNX runtime dependencies")
files.extend(p.name for p in locks)
files.extend(p.name for p in sorted(src.glob("mobile*")) if p.suffix in {".py", ".js"})
files.append("updates.py")
with tempfile.TemporaryDirectory(dir=root) as tmp:
    package = Path(tmp) / "Sprechkarte.ankiaddon"
    with ZipFile(package, "w", ZIP_DEFLATED, compresslevel=1) as archive:
        archive.write(root / "MODEL.md", "MODEL.md")
        archive.write(root / "LICENSE", "LICENSE")
        for name in files:
            archive.write(src / name, name)
    with ZipFile(package) as archive:
        bad = archive.testzip()
        if bad:
            raise RuntimeError(f"Corrupt archive member: {bad}")
    package.replace(root / package.name)
