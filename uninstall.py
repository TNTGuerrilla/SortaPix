"""Deletes SortaPix, for the uninstallers.

    python uninstall.py --data | --program [--folder FOLDER]

--data is what it has stored about the library, --program everything else.
Only files that SortaPix makes itself are deleted, each by its name. Someone may
have put photos into its folders, so nothing else in them is touched, and a
folder only goes once it is empty. Photos, uploads and the trash in the folders
with photos stay where they are.
"""
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FILES = ("data/media/metadata.db*", "data/auth.json*", "data/host-browsers.json*", "data/config.json",
         "data/setup-unfinished", "data/icon-introduced")
# Nothing but what SortaPix makes is ever in these.
FOLDERS = ("data/users", "data/logs", "data/updates")
# SortaPix makes only these kinds of files here.
PROGRAM_FOLDERS = (".venv", ".venv-unfinished", ".venv-update", "models", "face_models", "places365")
PICTURES = {"data/people": (".jpg", ".npy", ".source"), "static/thumbs": (".jpg", ".webm")}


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


def delete_program(root=ROOT):
    """Everything that the installer or SortaPix itself put here, but not what
    is known about the library. On Windows, the setup program does this."""
    if not (root / "release.json").is_file():
        sys.exit(f"{root} is not an installed SortaPix.")  # rather than delete from a wrong folder
    names = json.loads((root / "release.json").read_text(encoding="utf-8"))["files"]
    for name in PROGRAM_FOLDERS:
        shutil.rmtree(root / name, ignore_errors=True)
    for name in (*names, "release.json", "data/logs/install.log"):
        (root / name).unlink(missing_ok=True)
    for file in root.glob("*.pt"):
        file.unlink()
    for cache in list(root.rglob("__pycache__")):
        shutil.rmtree(cache, ignore_errors=True)
    for folder in sorted((path for path in root.rglob("*") if path.is_dir()), key=lambda path: len(path.parts), reverse=True):
        _remove_if_empty(folder)
    _remove_if_empty(root)


def _remove_if_empty(folder):
    try:
        folder.rmdir()
    except OSError:
        pass


if __name__ == "__main__":
    where = Path(sys.argv[sys.argv.index("--folder") + 1]).resolve() if "--folder" in sys.argv else ROOT
    if "--program" in sys.argv:
        delete_program(where)
    elif "--data" not in sys.argv or delete_data(where):
        sys.exit(1)
