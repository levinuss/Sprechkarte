"""One private pronunciation file shared by the test and regular installations."""
import fcntl
import json
import os
from pathlib import Path
import tempfile


class Decisions:
    def __init__(self, directory):
        self.path = Path(directory) / "aussprachen.json"
        self.entries = {}
        self.stamp = None

    def refresh(self):
        try:
            stat = self.path.stat()
        except FileNotFoundError:
            self.entries, self.stamp = {}, None
            return
        stamp = stat.st_ino, stat.st_mtime_ns
        if stamp != self.stamp:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not all(isinstance(e, dict) and
                    isinstance(e.get("active", ""), str) and e.get("state") in ("ok", "bad", "later") and isinstance(e.get("spoken"), str)
                    for e in data.values()):
                raise ValueError("Ungültiges Aussprachelexikon")
            self.entries, self.stamp = data, stamp

    def apply(self, defaults):
        self.refresh()
        return defaults | {k: v["active"] for k, v in self.entries.items() if v.get("active")}

    def change(self, term, expected, new):
        with self.path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.refresh()
            if self.entries.get(term) != expected:
                raise ValueError("In einem anderen Fenster geändert. Bitte erneut prüfen.")
            data = self.entries.copy()
            if new is None:
                data.pop(term, None)
            else:
                data[term] = new
            with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent,
                                             delete=False, encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(f.name, self.path)
            self.refresh()
