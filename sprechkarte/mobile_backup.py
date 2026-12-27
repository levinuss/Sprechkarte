"""Use Anki's own backup format and retention policy before changing originals."""
from pathlib import Path
from zipfile import ZipFile


def backup_collection(col, folder):
    folder = Path(folder)
    col.create_backup(backup_folder=str(folder), force=True, wait_for_completion=True)
    # Anki may reuse its last backup if the collection hasn't changed.
    latest = max(folder.glob("backup-*.colpkg"), key=lambda p: p.stat().st_mtime_ns, default=None)
    if latest is None or latest.is_symlink():
        raise RuntimeError("Anki hat keine Sammlungssicherung bereitgestellt.")
    with ZipFile(latest) as archive:
        if not {"collection.anki2", "collection.anki21", "collection.anki21b"}.intersection(archive.namelist()):
            raise RuntimeError("Die Sicherung enthält keine Anki-Sammlung.")
        if archive.testzip() is not None:
            raise RuntimeError("Die Sammlungssicherung ist beschädigt.")
    return latest
