import json
import os

import psutil

# Raised for each release. See tools/build_release.py.
VERSION = "1.1.3"

# Centralized config values
CONFIG_FILE = "./data/config.json"
RAM_BUFFER = 3000 * 1024 * 1024  # 3000 MB
DB_PATH = "./data/media/metadata.db"
PEOPLE_DIR = "./data/people"
# Where the installer of Tesseract for Windows puts it.
TESSERACT_USUAL_PLACE = r"C:\Program Files\Tesseract-OCR\tesseract.exe"


def resolve_analysis_threads(configured=None, cpu_count=None):
    """Threads a single inference call may use.

    0, None, or a negative value means auto, which leaves one core free for the
    OS and the web server and clamps at 4, where measured throughput peaks.
    """
    try:
        if configured and int(configured) > 0:
            return int(configured)
    except (TypeError, ValueError):
        print(f"[CONFIG WARN] ANALYSIS_THREADS value {configured!r} is not a number; using auto.")
    cores = cpu_count if cpu_count is not None else (os.cpu_count() or 2)
    return max(1, min(4, cores - 1))


def resolve_analysis_workers(configured=None, cpu_count=None, total_memory=None, graphics_card=False):
    """Photos, or frames of a video, to analyze at once.

    0, None, or a negative value means auto. Measured on photos: with 4
    processor threads a second worker gains nothing, with 8 three workers are
    about twice as fast, and past 8 workers nothing more is gained. A graphics
    card takes over enough work for 3 and 6. Each worker may need 1 GB for a
    large photo, on top of 4 GB for the models and the rest of the PC.
    """
    try:
        if configured and int(configured) > 0:
            return int(configured)
    except (TypeError, ValueError):
        print(f"[CONFIG WARN] ANALYSIS_WORKERS value {configured!r} is not a number; using auto.")
    cores = cpu_count if cpu_count is not None else (os.cpu_count() or 2)
    memory = total_memory if total_memory is not None else psutil.virtual_memory().total
    # Rounded, since a PC sold with 8 GB reports a little less.
    workers = cores * 3 // 4 if graphics_card else cores // 2 - 1
    return max(1, min(8, workers, round(memory / 1024 ** 3) - 4))


def load_settings():
    tesseract_path = TESSERACT_USUAL_PLACE if os.path.exists(TESSERACT_USUAL_PLACE) else None

    default = {
        "THUMBNAIL_DIR": "./static/thumbs",
        "TESSERACT_PATH": tesseract_path,
        "ANALYSIS_THREADS": 0,
        # Photos to analyze at once. 0 picks a number that suits the PC. Takes
        # effect on restart.
        "ANALYSIS_WORKERS": 0,
        # Run the models on an NVIDIA graphics card if there is one. See
        # analyzer/graphics_card.py. Takes effect on restart.
        "USE_GPU": True,
        # Description search model size: off, light, standard, or large. See
        # analyzer/embeddings.py. Takes effect on restart.
        "EMBEDDING_SEARCH": "standard",
        # Domain names SortaPix may be opened under, besides localhost, IP
        # addresses and home network names. "*" accepts any. See
        # backend/hosts.py. Applies immediately.
        "ALLOWED_HOSTS": [],
        # Whether other devices in the home network can open SortaPix, or only
        # this computer. Takes effect on restart.
        "OTHER_DEVICES": True,
        # Ask GitHub once a week whether there is a new version. See
        # backend/updates.py. Applies immediately.
        "CHECK_FOR_UPDATES": True,
    }
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r") as f:
            saved = json.load(f)
        # Saved before Tesseract was installed, as the setup wizard does.
        if not saved.get("TESSERACT_PATH"):
            saved.pop("TESSERACT_PATH", None)
        return {**default, **saved}
    return default

def save_settings(new_settings):
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    with open(CONFIG_FILE, "w") as f:
        json.dump(new_settings, f, indent=4)

    # Refresh the shared dict in place so already-imported modules (and the
    # Settings page) see the new values instead of the ones loaded at startup.
    settings.clear()
    settings.update(load_settings())

# Load settings on startup
settings = load_settings()

THUMBNAIL_DIR = settings["THUMBNAIL_DIR"]


def find_tesseract():
    """The program that reads text, or None to let the system look for it.
    Looked up each time, so that installing it needs no restart."""
    for path in (settings.get("TESSERACT_PATH"), TESSERACT_USUAL_PLACE):
        if path and os.path.exists(path):
            return path
    return None


ANALYSIS_THREADS = resolve_analysis_threads(settings.get("ANALYSIS_THREADS"))
