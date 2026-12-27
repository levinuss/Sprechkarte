"""Install the built ONNX package in a throwaway base and exercise Anki paths."""
from pathlib import Path
import tempfile, zipfile, os, sys, subprocess, json, wave
root = Path(__file__).resolve().parents[1]
anki = Path.home() / "Library/Application Support/AnkiProgramFiles/.venv/bin/python"
with tempfile.TemporaryDirectory(prefix="sk-real-setup-") as tmp:
    folder = Path(tmp)
    addon = folder / "sprechkarte"
    with zipfile.ZipFile(root / "Sprechkarte.ankiaddon") as z:
        assert {"runtime.txt", "trainer.py"}.isdisjoint(z.namelist())
        assert b"import torch" not in z.read("pocket_worker.py")
        z.extractall(addon)
    sys.path.insert(0, str(addon))
    from installer import Install
    base = folder/"private"
    paths = Install(base=base).install()
    assert not (addon / "onnx_models").exists()
    assert (base / "model-v1/manifest.json").is_file()
    from unittest.mock import patch
    from installer import MODEL_URL
    original = Install.download
    def reuse(self, url, target, expected):
        assert url != MODEL_URL, "Unexpected model download during reinstall"
        return original(self, url, target, expected)
    with patch.object(Install, "download", reuse):
        assert paths == Install(base=base).install()
    subprocess.run([paths["python"], "-I", "-c",
                    "import importlib.util, onnxruntime; assert importlib.util.find_spec('torch') is None"],
                   check=True)
    result = subprocess.run([paths["python"], "-I", addon/"pocket_worker.py", folder, "--notify-ready"],
                            input=json.dumps([1,"Bei der Lücke: Diagnose nach zwölf Stunden."])+"\n",
                            capture_output=True, text=True, timeout=90, cwd=folder)
    assert result.stdout.splitlines()==["ready","ok"], (result.stdout,result.stderr)
    with wave.open(str(folder/"1.wav")) as audio:
        assert audio.getnframes()>12000 and audio.getframerate()==24000
    print("PASS clean installation, reinstall and packaged worker", flush=True)
    env=dict(os.environ, TEST_POCKET_PYTHON=paths["python"],TEST_POCKET_FFMPEG=paths["ffmpeg"],QT_QPA_PLATFORM="offscreen")
    import shutil
    (folder / "tests").mkdir()
    for test in ("integration.py", "cloze_lists.py", "mobile_test.py"):
        shutil.copyfile(root/"tests"/test, folder/"tests"/test)
        print("Testing",test,flush=True)
        subprocess.run([anki,folder/"tests"/test],cwd=folder,env=env,check=True,timeout=240)
