"""Deletes what SortaPix has stored about the library, for the uninstallers.

    python uninstall.py --data

Only files that SortaPix makes itself are deleted, each by its name. Someone may
have put photos into its folders, so nothing else in them is touched, and a
folder only goes once it is empty. Photos, uploads and the trash in the folders
with photos stay where they are.
"""
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FILES = ("data/media/metadata.db*", "data/auth.json*", "data/host-browsers.json*", "data/config.json",
         "data/setup-unfinished", "data/icon-introduced")
# Nothing but what SortaPix makes is ever in these.
FOLDERS = ("data/users", "data/logs", "data/updates")
# SortaPix makes only these kinds of files here.
PICTURES = {"data/people": (".jpg", ".npy", ".json"), "static/thumbs": (".jpg", ".webp", ".mp4")}


def delete_data(root=ROOT):
    """Returns the files that could not be deleted."""
    stuck = []

    def delete(file):
        try:
            file.unlink(missing_ok=True)
        except OSError:
            stuck.append(file)

    for pattern in FILES:
        for file in root.glob(pattern):
            delete(file)
    for name in FOLDERS:
        shutil.rmtree(root / name, onerror=lambda _function, path, _error: stuck.append(Path(path)))
    stuck = [path for path in stuck if path.exists()]
    for name, endings in PICTURES.items():
        for file in list((root / name).rglob("*")):
            if file.is_file() and file.suffix.lower() in endings:
                delete(file)
    for name in (*PICTURES, "data/media", "data/uploads_temp"):
        folders = [path for path in (root / name).rglob("*") if path.is_dir()]
        for folder in [*sorted(folders, key=lambda path: len(path.parts), reverse=True), root / name]:
            try:
                folder.rmdir()
            except OSError:
                pass  # something else is in it
    return stuck


if __name__ == "__main__":
    sys.exit(1 if "--data" not in sys.argv or delete_data() else 0)
