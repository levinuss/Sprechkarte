"""Recognize the managed Jürgen runtime without importing it into Anki."""
from pathlib import Path


def is_onnx_runtime(python_path):
    if not python_path:
        return False
    marker = Path(python_path).parent.parent / "sprechkarte-onnx-v1"
    if not ((Path(__file__).parent / "onnx_models/manifest.json").is_file()
            or (marker.parent.parent / "model-v1/manifest.json").is_file()):
        return False
    try:
        return marker.read_text(encoding="utf-8", errors="replace").strip() == "int8_backbone"
    except OSError:
        return False
