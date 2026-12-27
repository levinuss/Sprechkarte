"""Pack the verified local ONNX export as a separate GitHub release asset."""
from pathlib import Path
import sys
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED
from hashlib import sha256

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root / "sprechkarte"))
from model_assets import MODEL_FILES, verify_models

models = root / "sprechkarte/onnx_models"
verify_models(models)
out = root / "pocket-tts-de-juergen-onnx-v1.zip"
with ZipFile(out, "w") as archive:
    for name in [*MODEL_FILES, "MODEL.md"]:
        source = (root if name == "MODEL.md" else models) / name
        archive.writestr(ZipInfo(name), source.read_bytes(), compress_type=ZIP_DEFLATED, compresslevel=1)
print(out.name, sha256(out.read_bytes()).hexdigest())
