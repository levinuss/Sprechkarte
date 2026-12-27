"""Model downloads stay outside the add-on and are validated before use."""
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sprechkarte"))
import installer
import model_assets


class ModelTest(unittest.TestCase):
    def test_download_reuse_and_repair(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            job = installer.Install(base)
            asset = "assets/test"
            package = base / "source.zip"
            with ZipFile(package, "w") as archive:
                archive.writestr(asset, b"valid")
                archive.writestr("../outside", b"ignored")
            def download(url, dest, expected):
                self.assertEqual(url, installer.MODEL_URL)
                self.assertEqual(expected, installer.MODEL_HASH)
                dest.write_bytes(package.read_bytes())
            with patch.object(installer, "ROOT", base), patch.object(model_assets, "MODEL_FILES",
                    {asset: installer.sha256(b"valid").hexdigest()}), patch.object(job, "download", side_effect=download) as fetch:
                def run():
                    with tempfile.TemporaryDirectory(dir=base) as tmp:
                        job.ensure_model(Path(tmp))
                run()
                run()
                self.assertEqual(fetch.call_count, 1)
                self.assertFalse((base/"outside").exists())
                path = base / "model-v1" / asset
                path.write_bytes(b"corrupt")
                with ZipFile(package, "w") as archive:
                    archive.writestr(asset, b"invalid")
                with self.assertRaises(RuntimeError):
                    run()
                self.assertEqual(path.read_bytes(), b"corrupt")
                with ZipFile(package, "w") as archive:
                    archive.writestr(asset, b"valid")
                run()
                self.assertEqual(path.read_bytes(), b"valid")
