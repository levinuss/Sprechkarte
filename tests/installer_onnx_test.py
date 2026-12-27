"""Tests for Intel & Apple Silicon ONNX-only macOS runtime installer."""
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import fcntl
import io
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[1]
SPRECHKARTE = REPO_ROOT / "sprechkarte"
sys.path.insert(0, str(SPRECHKARTE))

import installer  # noqa: E402
from installer import (  # noqa: E402
    BACKENDS,
    HOME,
    ONNX_MARKER,
    ONNX_VARIANT,
    UV_WHEELS,
    Install,
    digest,
)


def _make_fake_uv_wheel(path: Path) -> str:
    """Create a minimal zip wheel containing a fake executable scripts/uv."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("uv-0.14.0.data/scripts/uv", "#!/bin/sh\nexit 0\n")
    data = buf.getvalue()
    path.write_bytes(data)
    return sha256(data).hexdigest()


def _parse_requirements(path: Path) -> dict[str, tuple[str, set[str]]]:
    """Parse pinned requirements.txt into {name: (version, {sha256_hex, ...})}."""
    pkgs: dict[str, tuple[str, set[str]]] = {}
    current: str | None = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([A-Za-z0-9._-]+)==([^\s\\]+)", line)
        if m:
            current = m.group(1).lower()
            pkgs[current] = (m.group(2), set())
        elif line.startswith("--hash=sha256:"):
            assert current is not None
            h = line.split(":", 1)[1].rstrip(" \\")
            pkgs[current][1].add(h)
    return pkgs


class TestBackendContractAndResolution(unittest.TestCase):
    def test_default_contract(self):
        job = Install()
        self.assertEqual(job.base, HOME)
        self.assertEqual(job.backend, "onnx")
        self.assertEqual(BACKENDS, ("onnx",))
        self.assertFalse(hasattr(Install, "prepare_pytorch"))

    def test_accepts_str_base_and_explicit_onnx_backend(self):
        job_default = Install(base="/tmp/sk-test")
        self.assertEqual(job_default.base, Path("/tmp/sk-test"))
        self.assertEqual(job_default.backend, "onnx")
        job_explicit = Install(base="/tmp/sk-test", backend="onnx")
        self.assertEqual(job_explicit.base, Path("/tmp/sk-test"))
        self.assertEqual(job_explicit.backend, "onnx")

    def test_non_onnx_backends_raise_value_error(self):
        for bad in ("invalid", "pytorch", "auto"):
            with self.assertRaises(ValueError):
                Install(backend=bad)

    def test_resolves_onnx_on_both_arches(self):
        with mock.patch("installer.platform.system", return_value="Darwin"), \
             mock.patch("installer.platform.mac_ver", return_value=("14.5", ("", "", ""), "")):
            with mock.patch("installer.platform.machine", return_value="x86_64"):
                self.assertEqual(Install().resolve_target(), ("onnx", "x86_64"))
                self.assertEqual(Install(backend="onnx").resolve_target(), ("onnx", "x86_64"))
            with mock.patch("installer.platform.machine", return_value="arm64"):
                self.assertEqual(Install().resolve_target(), ("onnx", "arm64"))
                self.assertEqual(Install(backend="onnx").resolve_target(), ("onnx", "arm64"))

    def test_onnx_rejects_macos_below_13(self):
        with mock.patch("installer.platform.system", return_value="Darwin"), \
             mock.patch("installer.platform.mac_ver", return_value=("12.7.6", ("", "", ""), "")):
            for arch in ("x86_64", "arm64"):
                with mock.patch("installer.platform.machine", return_value=arch):
                    with self.assertRaisesRegex(RuntimeError, "macOS 13"):
                        Install().resolve_target()

    def test_non_darwin_or_unknown_arch_rejected(self):
        with mock.patch("installer.platform.system", return_value="Linux"), \
             mock.patch("installer.platform.machine", return_value="x86_64"):
            with self.assertRaises(RuntimeError):
                Install().resolve_target()
        with mock.patch("installer.platform.system", return_value="Darwin"), \
             mock.patch("installer.platform.machine", return_value="i386"):
            with self.assertRaises(RuntimeError):
                Install().resolve_target()


class TestPinnedArtifactsAndLockfile(unittest.TestCase):
    def test_obsolete_pytorch_runtime_txt_removed(self):
        self.assertFalse((SPRECHKARTE / "runtime.txt").exists())

    def test_uv_wheels_pinned_for_both_macos_arches(self):
        self.assertEqual(set(UV_WHEELS.keys()), {"arm64", "x86_64"})
        for arch, (url, h) in UV_WHEELS.items():
            self.assertTrue(url.startswith("https://files.pythonhosted.org/"), url)
            self.assertIn(arch, url)
            self.assertRegex(h, r"^[0-9a-f]{64}$")
        self.assertNotEqual(UV_WHEELS["arm64"][1], UV_WHEELS["x86_64"][1])

    def test_runtime_onnx_lockfile_pins_all_packages_and_both_arches(self):
        lockfile = SPRECHKARTE / "runtime-onnx.txt"
        self.assertTrue(lockfile.is_file(), f"Missing {lockfile}")
        pkgs = _parse_requirements(lockfile)
        self.assertNotIn("torch", pkgs)
        self.assertNotIn("pocket-tts", pkgs)
        expected_versions = {
            "onnxruntime": "1.23.2",
            "numpy": "2.5.5",
            "tokenizers": "0.23.3",
            "safetensors": "0.8.0",
            "imageio-ffmpeg": "0.6.0",
        }
        for name, ver in expected_versions.items():
            self.assertIn(name, pkgs)
            self.assertEqual(pkgs[name][0], ver, f"{name} version mismatch")

        # Every single package in the lockfile must carry at least one sha256 hash.
        for name, (_, hashes) in pkgs.items():
            self.assertTrue(hashes, f"{name} missing hashes")
            for h in hashes:
                self.assertRegex(h, r"^[0-9a-f]{64}$")

        # Exact verified cp312 macOS x86_64 + arm64 wheel hashes for critical packages.
        required_hashes = {
            "onnxruntime": {
                "218295a8acae83905f6f1aed8cacb8e3eb3bd7513a13fe4ba3b2664a19fc4a6b",  # cp312 macosx_13_0_x86_64
                "b8f029a6b98d3cf5be564d52802bb50a8489ab73409fa9db0bf583eabb7c2321",  # cp312 macosx_13_0_arm64
            },
            "imageio-ffmpeg": {
                "9d2baaf867088508d4a3458e61eeb30e945c4ad8016025545f66c4b5aaef0a61",  # macosx_10_9_x86_64
                "b1ae3173414b5fc5f538a726c4e48ea97edc0d2cdc11f103afee655c463fa742",  # macosx_11_0_arm64
            },
            "tokenizers": {
                "9d2b5c97daf61688c2ad1803ca851800feaba50fb68d5821779e9ea5880d968c",  # macosx_10_12_x86_64
                "68649e97d5b43c44c031d8d848874a6eecae8f8fe40ea989aa777a5a83aca716",  # macosx_11_0_arm64
            },
            "safetensors": {
                "c554f85858e05226d3c2828e32395e677434685d6d94594a41643361c5e837f0",  # macosx_10_12_x86_64
                "c80201d22cbf405b80647a60ada77bba06c8fba2da2743ba1e89cdcc39a81f25",  # macosx_11_0_arm64
            },
            "numpy": {
                "7da9a248f149cfbb220c6da964a59c8d051d516704f7758acfb81eb382a05d97",  # cp312 macosx_10_13_x86_64
                "f5e8603f0892d1b848e12124863b5b29af72383ee9b25ddc6fe4967d4c1ee6ef",  # cp312 macosx_14_0_x86_64
                "b96e9ee49ccbdb5676359f852a4497f7a9c5df6c377d8877f5330d6fd3ff42e4",  # cp312 macosx_11_0_arm64
                "a3856a97e48ed8371c680fb04120b99fbcc29f2076ebe6dc3deb34f77947c5ca",  # cp312 macosx_14_0_arm64
            },
        }
        for name, expected in required_hashes.items():
            self.assertTrue(
                expected.issubset(pkgs[name][1]),
                f"{name} missing expected macOS wheel hashes: {expected - pkgs[name][1]}",
            )


class TestOnnxOrchestrationAndRecovery(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sk-inst-test-"))
        self.base = self.tmp / "base"
        self.fake_root = self.tmp / "root"
        self.fake_root.mkdir(parents=True)
        shutil.copy2(SPRECHKARTE / "runtime-onnx.txt", self.fake_root / "runtime-onnx.txt")
        (self.fake_root / "onnx_models").mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _install_fake_worker(self, check_marker=True, emit_ready=True, fail=False):
        worker = self.fake_root / "pocket_worker.py"
        worker.write_text(
            "import sys\n"
            "from pathlib import Path\n"
            f"if {check_marker!r}:\n"
            f"    m = Path(sys.prefix) / {ONNX_MARKER!r}\n"
            "    assert m.is_file(), f'marker missing at {m}'\n"
            f"    assert m.read_text(encoding='utf-8') == {ONNX_VARIANT!r}, repr(m.read_text())\n"
            f"if {fail!r}:\n"
            "    sys.stderr.write('worker failed\\n')\n"
            "    sys.exit(1)\n"
            f"if {emit_ready!r}:\n"
            "    print('ready', flush=True)\n",
            encoding="utf-8",
        )
        return worker

    def _make_fake_runtime_runner(self, wheel_path: Path, arch: str, events: list,
                                  fail_on: str | None = None, cancel_on: str | None = None,
                                  job: Install | None = None):
        """Intercept curl/uv while running real python/ffmpeg scripts in disposable base."""
        real_run = Install.run

        def fake_download(self_inst, url, target, expected):
            events.append(("download", url, expected))
            self_inst._check_cancel()
            target = Path(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(wheel_path, target)
            if digest(target) != expected:
                raise RuntimeError("Prüfsumme stimmt nicht. Bitte Download wiederholen.")

        def fake_run(self_inst, *args, timeout=900):
            cmd0 = str(args[0])
            events.append(("run", [str(a) for a in args]))
            if cancel_on and cancel_on in " ".join(str(a) for a in args):
                assert job is not None
                job.cancel.set()
            if fail_on and fail_on in " ".join(str(a) for a in args):
                raise RuntimeError(f"simulated failure on {fail_on}")
            self_inst._check_cancel()

            if Path(cmd0).name == "uv":
                sub = str(args[1])
                if sub == "venv":
                    venv = Path(args[-1])
                    (venv / "bin").mkdir(parents=True, exist_ok=True)
                    (venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
                    py = venv / "bin" / "python"
                    # Wrapper script that runs real Python with fake sys.prefix == venv.
                    py.write_text(
                        f"#!{sys.executable}\n"
                        "import runpy, sys\n"
                        f"sys.prefix = {str(venv)!r}\n"
                        "args = sys.argv[1:]\n"
                        "if args and args[0] == '-I':\n"
                        "    args = args[1:]\n"
                        "if args and args[0] == '-c':\n"
                        "    import platform\n"
                        "    sys.version_info = (3, 12, 16, 'final', 0)\n"
                        f"    platform.machine = lambda: {arch!r}\n"
                        "    exec(args[1], {})\n"
                        "elif args:\n"
                        "    sys.argv = args\n"
                        "    runpy.run_path(args[0], run_name='__main__')\n",
                        encoding="utf-8",
                    )
                    py.chmod(0o755)
                    return ""
                if sub == "pip":
                    py_idx = list(args).index("--python") + 1
                    venv = Path(args[py_idx]).parent.parent
                    bins = venv / "lib/python3.12/site-packages/imageio_ffmpeg/binaries"
                    bins.mkdir(parents=True, exist_ok=True)
                    ff = bins / f"ffmpeg-macos-{arch}-v7.1"
                    ff.write_text("#!/bin/sh\necho ffmpeg version 7.1\n", encoding="utf-8")
                    ff.chmod(0o755)
                    return ""
            return real_run(self_inst, *args, timeout=timeout)

        return fake_download, fake_run

    def test_onnx_install_verifies_models_writes_marker_before_worker_and_preserves_existing_files(self):
        # Pre-existing files on disk (e.g. old runtime-v1 or local user data) must remain untouched.
        old_venv = self.base / "runtime-v1"
        old_venv.mkdir(parents=True)
        sentinel = old_venv / "sentinel.txt"
        sentinel.write_text("keep-existing", encoding="utf-8")
        local_dir = self.base / "local"
        local_dir.mkdir(parents=True)
        user_data = local_dir / "decisions.json"
        user_data.write_text('{"foo": "bar"}', encoding="utf-8")

        # Stale artifacts from a previous crashed run must be cleaned up.
        stale_dir = self.base / "setup-oldcrash"
        stale_dir.mkdir(parents=True)
        (stale_dir / "junk").write_text("x", encoding="utf-8")
        stale_part = self.base / "leftover.part"
        stale_part.write_text("x", encoding="utf-8")

        self._install_fake_worker(check_marker=True, emit_ready=True)
        wheel_path = self.tmp / "fake-uv.whl"
        wheel_hash = _make_fake_uv_wheel(wheel_path)
        events = []
        verified_dirs = []

        def fake_verify(models_dir):
            events.append(("verify_models", Path(models_dir)))
            verified_dirs.append(Path(models_dir))

        job = Install(base=self.base)
        fake_dl, fake_run = self._make_fake_runtime_runner(wheel_path, "x86_64", events, job=job)
        fake_mod = SimpleNamespace(verify_models=fake_verify)

        with mock.patch.object(installer, "ROOT", self.fake_root), \
             mock.patch.dict(installer.UV_WHEELS, {"x86_64": (UV_WHEELS["x86_64"][0], wheel_hash)}), \
             mock.patch("installer.platform.system", return_value="Darwin"), \
             mock.patch("installer.platform.machine", return_value="x86_64"), \
             mock.patch("installer.platform.mac_ver", return_value=("14.5", ("", "", ""), "")), \
             mock.patch.dict(sys.modules, {"model_assets": fake_mod}), \
             mock.patch.object(Install, "download", fake_dl), \
             mock.patch.object(Install, "run", fake_run):
            result = job.install()

        # Verify model_assets.verify_models(ROOT / 'onnx_models') was called FIRST (before download).
        self.assertEqual(verified_dirs, [self.fake_root / "onnx_models"])
        first_verify_idx = next(i for i, e in enumerate(events) if e[0] == "verify_models")
        first_dl_idx = next(i for i, e in enumerate(events) if e[0] == "download")
        self.assertLess(first_verify_idx, first_dl_idx)

        # Verify return dict contract and data_dir depth compatibility with __init__.py.
        self.assertEqual(set(result.keys()), {"python", "ffmpeg"})
        py_path = Path(result["python"])
        ff_path = Path(result["ffmpeg"])
        self.assertEqual(py_path, self.base / "runtime-onnx-v1" / "bin" / "python")
        self.assertTrue(ff_path.is_file())
        self.assertEqual(py_path.parent.parent.parent / "local", self.base / "local")
        self.assertTrue((self.base / "local").is_dir())

        # Verify marker content, preservation of existing files, and stale cleanup.
        marker = self.base / "runtime-onnx-v1" / ONNX_MARKER
        self.assertEqual(marker.read_text(encoding="utf-8"), ONNX_VARIANT)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep-existing")
        self.assertEqual(user_data.read_text(encoding="utf-8"), '{"foo": "bar"}')
        self.assertFalse(stale_dir.exists())
        self.assertFalse(stale_part.exists())

        # Verify uv pip sync used --require-hashes --only-binary :all: and runtime-onnx.txt.
        pip_cmds = [e[1] for e in events if e[0] == "run" and "pip" in e[1]]
        self.assertEqual(len(pip_cmds), 1)
        self.assertIn("sync", pip_cmds[0])
        self.assertIn("--require-hashes", pip_cmds[0])
        self.assertIn("--only-binary", pip_cmds[0])
        self.assertIn(str(self.fake_root / "runtime-onnx.txt"), pip_cmds[0])

    def test_default_install_uses_onnx_on_arm64(self):
        self._install_fake_worker(check_marker=True, emit_ready=True)
        wheel_path = self.tmp / "fake-uv.whl"
        wheel_hash = _make_fake_uv_wheel(wheel_path)
        events = []
        fake_mod = SimpleNamespace(verify_models=lambda d: None)
        job = Install(base=self.base)
        fake_dl, fake_run = self._make_fake_runtime_runner(wheel_path, "arm64", events, job=job)

        with mock.patch.object(installer, "ROOT", self.fake_root), \
             mock.patch.dict(installer.UV_WHEELS, {"arm64": (UV_WHEELS["arm64"][0], wheel_hash)}), \
             mock.patch("installer.platform.system", return_value="Darwin"), \
             mock.patch("installer.platform.machine", return_value="arm64"), \
             mock.patch("installer.platform.mac_ver", return_value=("15.0", ("", "", ""), "")), \
             mock.patch.dict(sys.modules, {"model_assets": fake_mod}), \
             mock.patch.object(Install, "download", fake_dl), \
             mock.patch.object(Install, "run", fake_run):
            result = job.install()

        self.assertEqual(Path(result["python"]), self.base / "runtime-onnx-v1" / "bin" / "python")
        self.assertEqual((self.base / "runtime-onnx-v1" / ONNX_MARKER).read_text(encoding="utf-8"), ONNX_VARIANT)
        downloads = [e[1] for e in events if e[0] == "download"]
        self.assertEqual(downloads, [UV_WHEELS["arm64"][0]])

    def test_missing_lockfile_aborts_before_download(self):
        (self.fake_root / "runtime-onnx.txt").unlink()
        job = Install(base=self.base)
        with mock.patch.object(installer, "ROOT", self.fake_root), \
             mock.patch("installer.platform.system", return_value="Darwin"), \
             mock.patch("installer.platform.machine", return_value="arm64"), \
             mock.patch("installer.platform.mac_ver", return_value=("15.0", ("", "", ""), "")), \
             mock.patch.object(Install, "download", side_effect=AssertionError("must not download")):
            with self.assertRaisesRegex(RuntimeError, "runtime-onnx.txt"):
                job.install()

    def test_verify_models_failure_aborts_before_download_or_venv(self):
        events = []

        def failing_verify(models_dir):
            events.append(("verify_models", Path(models_dir)))
            raise ValueError("SHA256 mismatch in flow_lm_main.onnx")

        fake_mod = SimpleNamespace(verify_models=failing_verify)
        job = Install(base=self.base, backend="onnx")

        with mock.patch.object(installer, "ROOT", self.fake_root), \
             mock.patch("installer.platform.system", return_value="Darwin"), \
             mock.patch("installer.platform.machine", return_value="arm64"), \
             mock.patch("installer.platform.mac_ver", return_value=("15.0", ("", "", ""), "")), \
             mock.patch.dict(sys.modules, {"model_assets": fake_mod}), \
             mock.patch.object(Install, "download", side_effect=AssertionError("must not download")):
            with self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
                job.install()

        self.assertEqual(events, [("verify_models", self.fake_root / "onnx_models")])
        self.assertFalse((self.base / "runtime-onnx-v1").exists())

    def test_failed_fresh_onnx_install_cleans_up_partial_venv(self):
        self._install_fake_worker(check_marker=True, emit_ready=True, fail=True)
        wheel_path = self.tmp / "fake-uv.whl"
        wheel_hash = _make_fake_uv_wheel(wheel_path)
        events = []
        fake_mod = SimpleNamespace(verify_models=lambda d: None)
        job = Install(base=self.base, backend="onnx")
        fake_dl, fake_run = self._make_fake_runtime_runner(wheel_path, "arm64", events, job=job)

        with mock.patch.object(installer, "ROOT", self.fake_root), \
             mock.patch.dict(installer.UV_WHEELS, {"arm64": (UV_WHEELS["arm64"][0], wheel_hash)}), \
             mock.patch("installer.platform.system", return_value="Darwin"), \
             mock.patch("installer.platform.machine", return_value="arm64"), \
             mock.patch("installer.platform.mac_ver", return_value=("15.0", ("", "", ""), "")), \
             mock.patch.dict(sys.modules, {"model_assets": fake_mod}), \
             mock.patch.object(Install, "download", fake_dl), \
             mock.patch.object(Install, "run", fake_run):
            with self.assertRaisesRegex(RuntimeError, "worker failed"):
                job.install()

        # Incomplete fresh runtime-onnx-v1 must not remain on disk.
        self.assertFalse((self.base / "runtime-onnx-v1").exists())

    def test_worker_missing_ready_line_fails_and_cleans_up(self):
        self._install_fake_worker(check_marker=True, emit_ready=False, fail=False)
        wheel_path = self.tmp / "fake-uv.whl"
        wheel_hash = _make_fake_uv_wheel(wheel_path)
        events = []
        fake_mod = SimpleNamespace(verify_models=lambda d: None)
        job = Install(base=self.base, backend="onnx")
        fake_dl, fake_run = self._make_fake_runtime_runner(wheel_path, "arm64", events, job=job)

        with mock.patch.object(installer, "ROOT", self.fake_root), \
             mock.patch.dict(installer.UV_WHEELS, {"arm64": (UV_WHEELS["arm64"][0], wheel_hash)}), \
             mock.patch("installer.platform.system", return_value="Darwin"), \
             mock.patch("installer.platform.machine", return_value="arm64"), \
             mock.patch("installer.platform.mac_ver", return_value=("15.0", ("", "", ""), "")), \
             mock.patch.dict(sys.modules, {"model_assets": fake_mod}), \
             mock.patch.object(Install, "download", fake_dl), \
             mock.patch.object(Install, "run", fake_run):
            with self.assertRaisesRegex(RuntimeError, "Bereitschaft"):
                job.install()

        self.assertFalse((self.base / "runtime-onnx-v1").exists())

    def test_corrupted_existing_onnx_venv_is_recovered(self):
        # Create a broken existing venv (dangling symlink + stray file, no pyvenv.cfg).
        broken = self.base / "runtime-onnx-v1"
        (broken / "bin").mkdir(parents=True)
        (broken / "bin" / "python").symlink_to("/nonexistent/python3.12")
        (broken / "corrupt.txt").write_text("bad", encoding="utf-8")

        self._install_fake_worker(check_marker=True, emit_ready=True)
        wheel_path = self.tmp / "fake-uv.whl"
        wheel_hash = _make_fake_uv_wheel(wheel_path)
        events = []
        fake_mod = SimpleNamespace(verify_models=lambda d: None)
        job = Install(base=self.base, backend="onnx")
        fake_dl, fake_run = self._make_fake_runtime_runner(wheel_path, "arm64", events, job=job)

        with mock.patch.object(installer, "ROOT", self.fake_root), \
             mock.patch.dict(installer.UV_WHEELS, {"arm64": (UV_WHEELS["arm64"][0], wheel_hash)}), \
             mock.patch("installer.platform.system", return_value="Darwin"), \
             mock.patch("installer.platform.machine", return_value="arm64"), \
             mock.patch("installer.platform.mac_ver", return_value=("15.0", ("", "", ""), "")), \
             mock.patch.dict(sys.modules, {"model_assets": fake_mod}), \
             mock.patch.object(Install, "download", fake_dl), \
             mock.patch.object(Install, "run", fake_run):
            result = job.install()

        self.assertFalse((broken / "corrupt.txt").exists())
        self.assertTrue(Path(result["python"]).is_file())
        self.assertEqual((broken / ONNX_MARKER).read_text(encoding="utf-8"), ONNX_VARIANT)

    def test_cancel_mid_install_cleans_up_fresh_venv(self):
        self._install_fake_worker(check_marker=True, emit_ready=True)
        wheel_path = self.tmp / "fake-uv.whl"
        wheel_hash = _make_fake_uv_wheel(wheel_path)
        events = []
        fake_mod = SimpleNamespace(verify_models=lambda d: None)
        job = Install(base=self.base, backend="onnx")
        fake_dl, fake_run = self._make_fake_runtime_runner(
            wheel_path, "x86_64", events, cancel_on="pip", job=job,
        )

        with mock.patch.object(installer, "ROOT", self.fake_root), \
             mock.patch.dict(installer.UV_WHEELS, {"x86_64": (UV_WHEELS["x86_64"][0], wheel_hash)}), \
             mock.patch("installer.platform.system", return_value="Darwin"), \
             mock.patch("installer.platform.machine", return_value="x86_64"), \
             mock.patch("installer.platform.mac_ver", return_value=("14.0", ("", "", ""), "")), \
             mock.patch.dict(sys.modules, {"model_assets": fake_mod}), \
             mock.patch.object(Install, "download", fake_dl), \
             mock.patch.object(Install, "run", fake_run):
            with self.assertRaises(InterruptedError):
                job.install()

        self.assertFalse((self.base / "runtime-onnx-v1").exists())

    def test_cancel_during_reinstall_preserves_existing_complete_onnx_venv(self):
        # First do a complete install.
        self._install_fake_worker(check_marker=True, emit_ready=True)
        wheel_path = self.tmp / "fake-uv.whl"
        wheel_hash = _make_fake_uv_wheel(wheel_path)
        events = []
        fake_mod = SimpleNamespace(verify_models=lambda d: None)
        job1 = Install(base=self.base, backend="onnx")
        fake_dl1, fake_run1 = self._make_fake_runtime_runner(wheel_path, "arm64", events, job=job1)

        with mock.patch.object(installer, "ROOT", self.fake_root), \
             mock.patch.dict(installer.UV_WHEELS, {"arm64": (UV_WHEELS["arm64"][0], wheel_hash)}), \
             mock.patch("installer.platform.system", return_value="Darwin"), \
             mock.patch("installer.platform.machine", return_value="arm64"), \
             mock.patch("installer.platform.mac_ver", return_value=("15.0", ("", "", ""), "")), \
             mock.patch.dict(sys.modules, {"model_assets": fake_mod}), \
             mock.patch.object(Install, "download", fake_dl1), \
             mock.patch.object(Install, "run", fake_run1):
            job1.install()

        # Now cancel a reinstall attempt mid-way; existing complete venv must survive.
        job2 = Install(base=self.base, backend="onnx")
        fake_dl2, fake_run2 = self._make_fake_runtime_runner(
            wheel_path, "arm64", [], cancel_on="pip", job=job2,
        )
        with mock.patch.object(installer, "ROOT", self.fake_root), \
             mock.patch.dict(installer.UV_WHEELS, {"arm64": (UV_WHEELS["arm64"][0], wheel_hash)}), \
             mock.patch("installer.platform.system", return_value="Darwin"), \
             mock.patch("installer.platform.machine", return_value="arm64"), \
             mock.patch("installer.platform.mac_ver", return_value=("15.0", ("", "", ""), "")), \
             mock.patch.dict(sys.modules, {"model_assets": fake_mod}), \
             mock.patch.object(Install, "download", fake_dl2), \
             mock.patch.object(Install, "run", fake_run2):
            with self.assertRaises(InterruptedError):
                job2.install()

        self.assertTrue((self.base / "runtime-onnx-v1" / ONNX_MARKER).is_file())
        self.assertTrue((self.base / "runtime-onnx-v1" / "bin" / "python").is_file())

    def test_concurrent_lock_prevents_parallel_install(self):
        self.base.mkdir(parents=True, exist_ok=True)
        with (self.base / "setup.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            job = Install(base=self.base, backend="onnx")
            with mock.patch("installer.platform.system", return_value="Darwin"), \
                 mock.patch("installer.platform.machine", return_value="arm64"), \
                 mock.patch("installer.platform.mac_ver", return_value=("15.0", ("", "", ""), "")):
                with self.assertRaisesRegex(RuntimeError, "läuft bereits"):
                    job.install()

    def test_run_cancel_kills_process_tree_promptly(self):
        job = Install(base=self.base, backend="onnx")
        pidfile = self.tmp / "child.pid"
        cmd = f"/bin/sleep 30 & echo $! > {str(pidfile)!r}; wait"
        timer = threading.Timer(0.35, job.cancel.set)
        timer.start()
        t0 = time.monotonic()
        try:
            with self.assertRaises(InterruptedError):
                job.run("/bin/sh", "-c", cmd, timeout=10)
        finally:
            timer.cancel()
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 3.0)
        self.assertTrue(pidfile.is_file())
        child_pid = int(pidfile.read_text().strip())
        time.sleep(0.1)
        with self.assertRaises(ProcessLookupError):
            os.kill(child_pid, 0)

    def test_run_timeout_kills_process_and_raises(self):
        job = Install(base=self.base, backend="onnx")
        t0 = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, "Zeitlimit"):
            job.run("/bin/sleep", "30", timeout=0.35)
        self.assertLess(time.monotonic() - t0, 3.0)

    def test_download_checksum_mismatch_removes_part_and_target(self):
        job = Install(base=self.base, backend="onnx")
        target = self.tmp / "out.whl"

        def fake_curl(*args, timeout=900):
            out_idx = list(args).index("-o") + 1
            Path(args[out_idx]).write_bytes(b"corrupted-data")
            return ""

        with mock.patch.object(Install, "run", side_effect=fake_curl):
            with self.assertRaisesRegex(RuntimeError, "Prüfsumme"):
                job.download("https://example.invalid/x.whl", target, "0" * 64)

        self.assertFalse(target.exists())
        self.assertFalse(target.with_name(target.name + ".part").exists())


if __name__ == "__main__":
    unittest.main()
