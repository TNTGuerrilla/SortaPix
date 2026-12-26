"""Shared fixtures. Model loading is session-scoped because loading every
model through the registry costs several seconds."""
import os
import shutil
import sqlite3
import sys
import zlib
from contextlib import contextmanager
from pathlib import Path

# Intel OpenMP (torch) spins idle worker threads for 200 ms by default, which
# pegs cores while waiting. Zero makes them sleep at once. Must precede torch.
os.environ.setdefault("KMP_BLOCKTIME", "0")

# Model inference spawns well over 100 threads; at normal priority they starve
# the desktop. Below-normal still uses every core but yields to interactive apps.
if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    BELOW_NORMAL_PRIORITY_CLASS = 0x4000
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _kernel32.SetPriorityClass(_kernel32.GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS)

import cv2
import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
# categorize.py resolves yolov8s-oiv7.pt, data/, and places365/ relatively.
os.chdir(REPO_ROOT)

# A local, untracked folder of sample photos. Tests that need real images skip
# when it is absent. Content tests look for desk.jpg (a desk with computer
# monitors), car.jpg, tractor.jpg (an old rusty tractor), and santa.jpg.
SAMPLE_DIR = REPO_ROOT / "tests/samples"


@pytest.fixture(scope="session")
def sample_images():
    """Every JPEG in the local sample photo folder, decoded once, keyed by filename."""
    if not SAMPLE_DIR.is_dir():
        pytest.skip("local sample photo folder not found")
    images = {}
    for name in sorted(os.listdir(SAMPLE_DIR)):
        if name.lower().endswith((".jpg", ".jpeg")):
            img = cv2.imread(str(SAMPLE_DIR / name))
            if img is not None:
                images[name] = img
    if not images:
        pytest.skip("no sample JPEGs found in the local sample photo folder")
    return images


@pytest.fixture(scope="session")
def sample_photo():
    """Path to a named photo in the local sample photo folder; skips when absent."""
    def find(name):
        path = SAMPLE_DIR / name
        if not path.is_file():
            pytest.skip(f"sample photo not present: {name}")
        return str(path)
    return find


@pytest.fixture(autouse=True)
def login_files(monkeypatch, tmp_path_factory):
    """Keep the tests away from this library's own password, and let them hash
    quickly. The login starts out off."""
    from backend import auth, host_link, users

    folder = tmp_path_factory.mktemp("login")
    monkeypatch.setattr(auth, "AUTH_FILE", str(folder / "auth.json"))
    monkeypatch.setattr(auth, "RESET_FILE", str(folder / "password-reset-code.txt"))
    monkeypatch.setattr(users, "FILE", str(folder / "auth.json"))
    monkeypatch.setattr(users, "SCRYPT_COST", {"n": 16, "r": 8, "p": 1})
    monkeypatch.setattr(host_link, "FILE", str(folder / "host-browsers.json"))
    monkeypatch.setattr(auth, "SCRYPT_COST", {"n": 16, "r": 8, "p": 1})
    auth.forget_everything()
    yield folder
    auth.forget_everything()


@pytest.fixture(scope="session")
def empty_library_file(tmp_path_factory):
    """An empty library database, made once because creating one is slow."""
    from database import db

    path = tmp_path_factory.mktemp("library") / "metadata.db"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(db, "DB_PATH", str(path))
        db.init_db()
    return path


def at(name):
    """The path of a photo in the first listed folder, as the library stores it."""
    from database import folders

    return os.path.join(folders.listed()[0].path, *name.split("/"))


class PhotoLibrary:
    """A scratch library with one listed folder, and photos to put in it."""

    def __init__(self, root):
        self.root = root
        self.folder = root / "photos"

    def write(self, name, color=(200, 80, 40)):
        """A small photo in the folder, without a row. Returns its path."""
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        noise = np.random.default_rng(zlib.crc32(name.encode())).integers(0, 255, (40, 60, 3), dtype=np.uint8)
        picture = cv2.addWeighted(np.full((40, 60, 3), color, np.uint8), 0.5, noise, 0.5, 0)
        path.write_bytes(cv2.imencode(".jpg", picture)[1].tobytes())
        return path

    def add(self, name, **columns):
        """A small photo and its row. Returns its number."""
        from database import db
        from utils.fingerprint import fingerprint

        path = self.write(name) if not (self.folder / name).exists() else self.folder / name
        facts = path.stat()
        values = {"Path": str(path), "Modified": facts.st_mtime, "Size": facts.st_size,
                  "File_Date": facts.st_mtime_ns, "Fingerprint": fingerprint(path), **columns}
        conn = db._connect()
        try:
            media_id = conn.execute(f"INSERT INTO Media ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                                    list(values.values())).lastrowid
            conn.commit()
        finally:
            conn.close()
        return media_id

    def row(self, media_id):
        """Every column of one photo, by name."""
        from database import db

        conn = db._connect()
        try:
            conn.row_factory = sqlite3.Row
            found = conn.execute("SELECT * FROM Media WHERE ID = ?", (media_id,)).fetchone()
            return dict(found) if found else None
        finally:
            conn.close()


@pytest.fixture
def photo_library(tmp_path, monkeypatch):
    from database import folders

    library = PhotoLibrary(tmp_path)
    library.folder.mkdir()
    for name, module in (("people", "utils.image.PEOPLE_DIR"), ("previews", "config.THUMBNAIL_DIR")):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(module, str(tmp_path / name))
    folders.add(library.folder)
    return library


@contextmanager
def _untouched(folder):
    def everything():
        return {str(path.relative_to(folder)): (path.stat().st_mtime_ns, path.read_bytes()) if path.is_file() else None
                for path in Path(folder).rglob("*")}

    before = everything()
    yield
    assert everything() == before, "a file in the folder was changed"


@pytest.fixture
def untouched():
    """A context manager that fails if any file in a folder is written,
    renamed, added or removed."""
    return _untouched


@pytest.fixture(autouse=True)
def scratch_library_file(monkeypatch, tmp_path_factory, empty_library_file):
    """Keep every test away from this library's own database, and from the
    user's own folder for pictures."""
    from database import db, folders

    pictures = tmp_path_factory.mktemp("pictures")
    monkeypatch.setattr(folders, "default_uploads", lambda: str(pictures / "SortaPix"))
    path = tmp_path_factory.mktemp("database") / "metadata.db"
    shutil.copy(empty_library_file, path)
    monkeypatch.setattr(db, "DB_PATH", str(path))


@pytest.fixture
def ascii_only_opencv(monkeypatch):
    """cv2.imread and cv2.imwrite as OpenCV ships them on Windows, where they
    cannot open a non-ASCII path. Importing Ultralytics replaces both with
    versions that can, so without this a test's result would depend on what
    had been imported before it ran."""
    read, write = cv2.imread, cv2.imwrite
    monkeypatch.setattr(cv2, "imread", lambda path, *args: (
        read(path, *args) if str(path).isascii() else None))
    monkeypatch.setattr(cv2, "imwrite", lambda path, *args: (
        write(path, *args) if str(path).isascii() else False))


@pytest.fixture(scope="session")
def categorize():
    """The real analyzer module, with all models loaded."""
    import analyzer.categorize as module
    from analyzer.registry import models

    models.start()
    models.wait_all(timeout=300)
    return module
