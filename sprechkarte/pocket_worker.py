"""Offline Pocket TTS ONNX worker using Sprechkarte's WAV protocol."""
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ONNX_VARIANT = "int8_backbone"


def main(argv=None):
    os.environ["TOKENIZERS_PARALLELISM"] = "false"
    import onnx_worker

    return onnx_worker.main(sys.argv[1:] if argv is None else argv, variant=ONNX_VARIANT)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (KeyboardInterrupt, BrokenPipeError):
        raise SystemExit(0)
