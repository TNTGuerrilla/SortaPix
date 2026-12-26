"""Shared fixtures. Model loading is session-scoped because loading every
model through the registry costs several seconds."""
import os
import shutil
import sys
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
    from backend import auth

    folder = tmp_path_factory.mktemp("login")
    monkeypatch.setattr(auth, "AUTH_FILE", str(folder / "auth.json"))
    monkeypatch.setattr(auth, "RESET_FILE", str(folder / "password-reset-code.txt"))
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


@pytest.fixture(autouse=True)
def scratch_library_file(monkeypatch, tmp_path_factory, empty_library_file):
    """Keep every test away from this library's own database."""
    from database import db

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
