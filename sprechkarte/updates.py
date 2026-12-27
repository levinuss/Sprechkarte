"""User-initiated release check. No network activity at startup."""
import json
import re
import subprocess

VERSION = "0.1.0"
REPO = "levinuss/Sprechkarte"
API = f"https://api.github.com/repos/{REPO}/releases"


def _fetch(url):
    response = subprocess.run(
        ["/usr/bin/curl", "-q", "--proto", "=https", "-fsSL", "--max-time", "10",
         "-H", "Accept: application/vnd.github+json", "-A", f"Sprechkarte/{VERSION}", url],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=12, check=True,
    )
    return json.loads(response.stdout)


def _app_tag(release):
    if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
        return None
    tag = release.get("tag_name")
    if isinstance(tag, str) and re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+", tag):
        return tag
    return None


def _version(tag):
    return tuple(map(int, tag.removeprefix("v").split(".")))


def _available():
    tag = _app_tag(_fetch(API + "/latest"))
    if not tag:
        # A separate model release can occupy the repository's latest slot.
        tags = filter(None, map(_app_tag, _fetch(API)))
        tag = max(tags, key=_version)
    return tag if _version(tag) > _version(VERSION) else None


def check_updates(mw):
    from aqt.utils import askUser, openLink, showInfo, showWarning, tooltip

    def finished(future):
        try:
            tag = future.result()
        except (OSError, subprocess.SubprocessError, ValueError, TypeError):
            showWarning("Die Update-Prüfung bei GitHub ist fehlgeschlagen. "
                        "Bitte versuche es später erneut.", parent=mw, title="Sprechkarte")
            return
        if not tag:
            showInfo(f"Sprechkarte {VERSION} ist aktuell.", parent=mw, title="Sprechkarte")
        elif askUser(f"Sprechkarte {tag.removeprefix('v')} ist verfügbar. Installiert ist {VERSION}.\n\n"
                     "Downloadseite auf GitHub öffnen?", parent=mw, title="Sprechkarte"):
            openLink(f"https://github.com/{REPO}/releases/tag/{tag}")

    tooltip("Sprechkarte sucht nach Updates …", parent=mw)
    mw.taskman.run_in_background(_available, finished, uses_collection=False)
