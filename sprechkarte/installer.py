"""Private, versioned macOS ONNX runtime. No changes to Anki's Python or the shell."""
from hashlib import sha256
from pathlib import Path
import fcntl
import os
import platform
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import zipfile

ROOT = Path(__file__).resolve().parent
HOME = Path.home() / "Library/Application Support/Sprechkarte"
PYTHON_VERSION = "3.12.16"
MODEL_URL = "https://github.com/levinuss/Sprechkarte/releases/download/model-v1/pocket-tts-de-juergen-onnx-v1.zip"
MODEL_HASH = "87b15f55bd96a8bd74ddf5a5b128aaf72218fd584e1139c495d1e8529fd4a585"
BACKENDS = ("onnx",)
ONNX_MARKER = "sprechkarte-onnx-v1"
ONNX_VARIANT = "int8_backbone"
UV_WHEELS = {
    "arm64": (
        "https://files.pythonhosted.org/packages/4f/b6/53273f03693939d28b735d44d37dadd578187efefab8f91e1b3fdfb5dbfe/uv-0.14.0-py3-none-macosx_11_0_arm64.whl",
        "facb765f1064d5831935155ff350e181a691aeb57671edac3df03e4fc19c43ee",
    ),
    "x86_64": (
        "https://files.pythonhosted.org/packages/cc/44/25800c67dc2bfc113b878c51d46efb9de2db785315106197530caa393fdf/uv-0.14.0-py3-none-macosx_10_12_x86_64.whl",
        "278b26679b8213678e50c675d44fe374086ae4451c10503021fba1745af1317f",
    ),
}


def digest(path):
    h = sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_onnx_models(models_dir):
    if __package__:
        from . import model_assets
    else:
        import model_assets
    model_assets.verify_models(models_dir)


def _macos_major():
    ver = platform.mac_ver()[0]
    if not ver:
        return None
    try:
        return int(ver.split(".", 1)[0])
    except ValueError:
        return None


def _kill_process_tree(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


class Install:
    def __init__(self, base=HOME, backend="onnx"):
        if backend not in BACKENDS:
            raise ValueError(f"Unbekanntes Backend: {backend!r} (erlaubt: {', '.join(BACKENDS)})")
        self.base = Path(base)
        self.backend = backend
        self.cancel = threading.Event()
        self.status = "Vorbereitung"
        self.env = {k: os.environ[k] for k in ("HOME", "TMPDIR", "LANG") if k in os.environ}
        self.env.update(
            PATH="/usr/bin:/bin",
            UV_NO_CONFIG="1",
            UV_NO_PROGRESS="1",
            UV_PYTHON_INSTALL_DIR=str(self.base / "python"),
            UV_NO_MODIFY_PATH="1",
            UV_PYTHON_BIN_DIR=str(self.base / "bin"),
            HF_HUB_OFFLINE="1",
            TOKENIZERS_PARALLELISM="false",
        )

    def _check_cancel(self):
        if self.cancel.is_set():
            raise InterruptedError()

    def resolve_target(self):
        system, arch = platform.system(), platform.machine()
        if system != "Darwin" or arch not in UV_WHEELS:
            raise RuntimeError("Die automatische Installation benötigt macOS (Intel oder Apple Silicon).")
        major = _macos_major()
        if major is not None and major < 13:
            raise RuntimeError("Die ONNX-Installation benötigt macOS 13 oder neuer.")
        return "onnx", arch

    def run(self, *args, timeout=900):
        self._check_cancel()
        with tempfile.TemporaryFile() as log:
            with subprocess.Popen(
                args,
                env=self.env,
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            ) as proc:
                end = time.monotonic() + timeout
                while proc.poll() is None:
                    if self.cancel.wait(0.15) or time.monotonic() > end:
                        _kill_process_tree(proc)
                        if self.cancel.is_set():
                            raise InterruptedError()
                        raise RuntimeError("Zeitlimit erreicht. Bitte erneut versuchen.")
            size = log.tell()
            if proc.returncode:
                log.seek(max(0, size - 650))
                raise RuntimeError(log.read().decode(errors="replace").strip() or "Prozess fehlgeschlagen")
            log.seek(max(0, size - 4096))
            return log.read().decode(errors="replace")

    def download(self, url, target, expected):
        self._check_cancel()
        target = Path(target)
        if target.is_file() and digest(target) == expected:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        try:
            self.run(
                "/usr/bin/curl", "-q", "--proto", "=https", "-fsSL", "--retry", "2",
                "--connect-timeout", "20", "--speed-limit", "1024", "--speed-time", "60",
                "-o", part, url,
            )
            self._check_cancel()
            if digest(part) != expected:
                raise RuntimeError("Prüfsumme stimmt nicht. Bitte Download wiederholen.")
            part.replace(target)
        finally:
            part.unlink(missing_ok=True)

    def _cleanup_stale(self):
        for stale in self.base.glob("setup-*"):
            if stale.is_dir():
                shutil.rmtree(stale, ignore_errors=True)
        for part in self.base.glob("*.part"):
            part.unlink(missing_ok=True)
        py_temp = self.base / "python" / ".temp"
        if py_temp.is_dir():
            shutil.rmtree(py_temp, ignore_errors=True)

    def _bootstrap_uv(self, tmp, arch):
        url, expected = UV_WHEELS[arch]
        wheel, uv = tmp / "uv.whl", tmp / "uv"
        self.download(url, wheel, expected)
        with zipfile.ZipFile(wheel) as z:
            name = next((n for n in z.namelist() if n.endswith("/scripts/uv")), None)
            if not name:
                raise RuntimeError("Installationsprogramm im Paket nicht gefunden.")
            with z.open(name) as src, uv.open("wb") as dst:
                shutil.copyfileobj(src, dst)
        uv.chmod(0o700)
        self.env["UV_CACHE_DIR"] = str(tmp / "cache")
        return uv

    def _venv_healthy(self, venv, arch):
        python = venv / "bin/python"
        if not (venv / "pyvenv.cfg").is_file() or not python.is_file():
            return False
        probe = (
            "import platform, sys; "
            f"assert sys.version_info[:2] == (3, 12) and platform.machine() == {arch!r}"
        )
        try:
            self.run(python, "-I", "-c", probe, timeout=15)
        except RuntimeError:
            return False
        return True

    def _ensure_venv(self, uv, venv, arch):
        self._check_cancel()
        python = venv / "bin/python"
        if venv.exists() and not self._venv_healthy(venv, arch):
            shutil.rmtree(venv, ignore_errors=True)
        if not python.is_file():
            self.run(uv, "venv", "--managed-python", "--python", PYTHON_VERSION, "--allow-existing", venv)
        return python

    def _find_ffmpeg(self, venv):
        binaries = venv / "lib/python3.12/site-packages/imageio_ffmpeg/binaries"
        ffmpeg = next(iter(sorted(binaries.glob("ffmpeg-*"))), None)
        if not ffmpeg or not ffmpeg.is_file():
            raise RuntimeError("FFmpeg fehlt.")
        if not os.access(ffmpeg, os.X_OK):
            ffmpeg.chmod(ffmpeg.stat().st_mode | 0o100)
        self.run(ffmpeg, "-version", timeout=15)
        return ffmpeg

    def _write_onnx_marker(self, venv):
        self._check_cancel()
        marker = venv / ONNX_MARKER
        part = marker.with_name(marker.name + ".part")
        try:
            part.write_text(ONNX_VARIANT, encoding="utf-8")
            part.replace(marker)
        finally:
            part.unlink(missing_ok=True)
        return marker

    def _verify_worker(self, python, tmp):
        self._check_cancel()
        out = self.run(python, "-I", ROOT / "pocket_worker.py", tmp, "--notify-ready", timeout=120)
        if "ready" not in [line.strip() for line in out.splitlines()]:
            raise RuntimeError("Sprachmodell-Prozess meldete keine Bereitschaft.")

    def _is_complete_onnx_venv(self, venv, arch):
        marker = venv / ONNX_MARKER
        binaries = venv / "lib/python3.12/site-packages/imageio_ffmpeg/binaries"
        try:
            marked = marker.is_file() and marker.read_text(encoding="utf-8", errors="replace").strip() == ONNX_VARIANT
        except OSError:
            return False
        return marked and any(binaries.glob("ffmpeg-*")) and self._venv_healthy(venv, arch)

    def install(self):
        self._check_cancel()
        _, arch = self.resolve_target()
        self.base.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.base / "setup.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("Eine andere Installation läuft bereits.")
            self._cleanup_stale()
            with tempfile.TemporaryDirectory(prefix="setup-", dir=self.base) as tmp:
                try:
                    return self.prepare_onnx(Path(tmp), arch)
                finally:
                    py_temp = self.base / "python" / ".temp"
                    if py_temp.is_dir():
                        shutil.rmtree(py_temp, ignore_errors=True)

    def prepare(self, tmp):
        _, arch = self.resolve_target()
        return self.prepare_onnx(Path(tmp), arch)

    def ensure_model(self, tmp):
        # Developer source checkouts may already contain the pinned export.
        bundled = ROOT / "onnx_models"
        if bundled.is_dir():
            _verify_onnx_models(bundled)
            return
        target = self.base / "model-v1"
        try:
            _verify_onnx_models(target)
            return
        except (RuntimeError, OSError):
            pass
        if __package__:
            from .model_assets import MODEL_FILES
        else:
            from model_assets import MODEL_FILES
        self.status = "1/5 · Jürgen herunterladen (ca. 100 MB)"
        package = tmp / "model.zip"
        self.download(MODEL_URL, package, MODEL_HASH)
        staged = tmp / "model"
        with zipfile.ZipFile(package) as archive:
            for name in MODEL_FILES:
                self._check_cancel()
                dest = staged / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as src, dest.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
        _verify_onnx_models(staged)
        self._check_cancel()
        previous = tmp / "old-model"
        if target.exists():
            target.rename(previous)
        try:
            staged.rename(target)
        except OSError:
            if previous.exists():
                previous.rename(target)
            raise

    def prepare_onnx(self, tmp, arch):
        venv = self.base / "runtime-onnx-v1"
        lockfile = ROOT / "runtime-onnx.txt"
        if not lockfile.is_file():
            raise RuntimeError("ONNX-Paketliste (runtime-onnx.txt) fehlt.")
        if shutil.disk_usage(self.base).free < 1 * 1024**3:
            raise RuntimeError("Bitte mindestens 1 GB Speicher freigeben.")
        self._check_cancel()
        self.status = "1/5 · Sprachmodell prüfen"
        self.ensure_model(tmp)
        self._check_cancel()
        had_complete = self._is_complete_onnx_venv(venv, arch)
        try:
            self.status = "2/5 · Installationsprogramm laden"
            uv = self._bootstrap_uv(tmp, arch)
            self.status = "3/5 · Python 3.12 einrichten"
            python = self._ensure_venv(uv, venv, arch)
            self.status = "4/5 · ONNX Runtime und FFmpeg installieren"
            self.run(
                uv, "pip", "sync", "--python", python, "--require-hashes",
                "--only-binary", ":all:", lockfile,
            )
            self.status = "5/5 · Offline-Start prüfen"
            self._write_onnx_marker(venv)
            ffmpeg = self._find_ffmpeg(venv)
            self._verify_worker(python, tmp)
        except BaseException:
            if not had_complete:
                shutil.rmtree(venv, ignore_errors=True)
            raise
        (self.base / "local").mkdir(exist_ok=True)
        return dict(python=str(python), ffmpeg=str(ffmpeg))
