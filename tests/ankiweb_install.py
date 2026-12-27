"""Run after build.py with Anki's Python. Never open a user profile."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from zipfile import ZipFile
from aqt.addons import AddonManager

root = Path(__file__).resolve().parents[1]
web_id = "123456789"
archives = {"sprechkarte": "Sprechkarte.ankiaddon", web_id: "Sprechkarte-AnkiWeb.ankiaddon"}
for order in (list(archives), list(reversed(archives))):
    with TemporaryDirectory() as folder:
        manager = AddonManager.__new__(AddonManager)
        manager.mw = SimpleNamespace(pm=SimpleNamespace(addonFolder=lambda: folder))
        for package in order:
            path = root / archives[package]
            with ZipFile(path) as z:
                assert {"__init__.py", "LICENSE", "MODEL.md"} <= set(z.namelist())
                assert z.testzip() is None
            override = {"package": web_id, "mod": 123} if package == web_id else None
            result = manager.install(str(path), manifest=override, force_enable=True)
            assert manager.isEnabled(package), result
        assert result.conflicts == {order[0]}, result
        assert not manager.isEnabled(order[0])
        assert manager.addon_meta(web_id).update_enabled
        print("PASS", order)
