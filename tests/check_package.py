"""Check both distribution archives against their source and install metadata."""
import json
from pathlib import Path
from zipfile import ZipFile

root = Path(__file__).resolve().parents[1]
src = root / "sprechkarte"
expected = set("""
__init__.py backend.py config.json config.md decisions.py installer.py lexicon.json
manifest.json mobile.py mobile_backup.py mobile_cache.py mobile_export.py
mobile_extract.py mobile_plan.py mobile_player.js mobile_sync.py mobile_template.py
model_assets.py onnx_worker.py pocket_worker.py read.js runtime-onnx.txt setup_ui.py
speech.py spelling.py tempo.py ui.py updates.py LICENSE MODEL.md
""".split())

for web in (False, True):
    name = "Sprechkarte-AnkiWeb.ankiaddon" if web else "Sprechkarte.ankiaddon"
    with ZipFile(root / name) as archive:
        members = archive.namelist()
        assert len(members) == len(set(members)), "duplicate archive entries"
        assert set(members) == expected, set(members) ^ expected
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["package"] == "sprechkarte" and manifest["name"].strip()
        assert manifest.get("conflicts", []) == (["sprechkarte"] if web else [])
        for member in expected - {"manifest.json"}:
            folder = root if member in {"LICENSE", "MODEL.md"} else src
            data = archive.read(member)
            assert data == (folder / member).read_bytes(), member
            if member.endswith(".py"):
                compile(data, member, "exec")
            if member.endswith(".json"):
                json.loads(data)
    print("Verified", name)
