"""Finds new versions and gets them ready. launcher.py puts them in place.

Nothing of the running version is changed here. An update is downloaded,
checked and unpacked in data/updates/new, and changed packages are installed
into an environment beside the current one. Then the server stops, and the
launcher takes over.
"""
import asyncio
import importlib.metadata
import json
import re
import shutil
import subprocess
import sys
import sysconfig
import threading
import time
import zipfile
import zlib
from pathlib import Path

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse

import launcher
from backend import host_link, releases, users
from backend.releases import UpdateError
from config import VERSION, save_settings, settings
from database import folders
from install import requirements

APP = launcher.ROOT
WEEK, DAY = 7 * 24 * 3600, 24 * 3600
FOLDER_IN_ZIP = "SortaPix/"
MAX_UNPACKED_BYTES = 500 * 1024 * 1024

# The rest of data/ is the user's.
PROGRAM_DATA = ("data/tag_vectors/", "data/clip_vocabulary.json", "data/detector_labels.json",
                "data/tag_thresholds.json")
USERS_FOLDERS = (".git", ".venv", "venv", "python", launcher.MODELS, "media", "static/thumbs")
USERS_SETTINGS = ("THUMBNAIL_DIR",)

# Set by the launcher. None when the server was started without it.
restart_to_install = None

router = APIRouter()
_progress = {}  # "working": what is being done now, "part": percent, "error": why the last try failed
_starting = threading.Lock()
_folder_in_use = threading.Lock()
_command, _stopped, _command_lock = None, False, threading.Lock()


def _folder():
    return APP / launcher.UPDATES


# Checking

def _state():
    state = launcher.read_json(_folder() / "state.json")
    return state if isinstance(state, dict) else {}


def check():
    """Ask GitHub now. Returns the release to offer, or None."""
    try:
        found = releases.newest(releases.fetch(), VERSION)
    except UpdateError:
        launcher.write_json(_folder() / "state.json", {**_state(), "failed": time.time()})
        raise
    launcher.write_json(_folder() / "state.json", {"checked": time.time(), "found": found and vars(found)})
    return found


def available():
    """The newer release that the last check found, or None."""
    found = _state().get("found")
    if not isinstance(found, dict):
        return None
    release = releases.read_release(*(found.get(key) for key in ("version", "url", "sha256", "page", "signature")))
    return release if release and releases.is_newer(release.version, VERSION) else None


def is_due():
    if settings.get("CHECK_FOR_UPDATES", True) is False:
        return False

    def passed(key, seconds):
        then = _state().get(key)
        # Also when the clock was set back.
        return not isinstance(then, (int, float)) or not 0 <= time.time() - then < seconds

    return passed("checked", WEEK) and passed("failed", DAY)


async def check_weekly(initial_delay=60, interval=3600):
    await asyncio.sleep(initial_delay)
    while True:
        try:
            if await asyncio.to_thread(is_due):
                await asyncio.to_thread(check)
        except Exception as e:
            print(f"[UPDATE] The weekly check for a new version failed: {e}")
        await asyncio.sleep(interval)


# Preparing

def _say(version, part, until, text):
    """An update is `part` percent done, and this step goes until `until`."""
    _progress.update(working=f"{text}.", part=part)
    launcher.show_progress(version, part, until, text)


def _users_folders():
    protected = {folder.casefold() for folder in USERS_FOLDERS}
    for folder in [sys.prefix, *(settings.get(key) for key in USERS_SETTINGS), *folders.known()]:
        path = (APP / folder).resolve() if folder else APP
        if APP.resolve() in path.parents:
            protected.add(path.relative_to(APP.resolve()).as_posix().casefold())
    return protected


def _is_program_file(name, users_folders):
    """Whether an update may write or delete this file."""
    if not isinstance(name, str) or not re.fullmatch(r'[^\\:*?"<>|\x00-\x1f]+', name):
        return False
    if any(part.strip(" .") == "" or part[-1] in " ." for part in name.split("/")):
        return False  # empty, . and .., and endings that Windows drops
    name = name.casefold()
    if name.startswith("data/"):
        return any(name == item or item.endswith("/") and name.startswith(item) for item in PROGRAM_DATA)
    return not any(name == folder or name.startswith(folder + "/") for folder in users_folders)


def _unpack(file, release, target):
    """Unpack the program files and return their names."""
    not_a_release = UpdateError("The downloaded file is not a SortaPix release, so it was not used.")
    try:
        with zipfile.ZipFile(file) as archive:
            about = json.loads(archive.read(FOLDER_IN_ZIP + "release.json"))
            if about["version"] != release.version:
                raise UpdateError("The downloaded file is a different version than it should be, so it was not used.")
            needed = tuple(int(number) for number in about["python"].split("."))
            if sys.version_info[:len(needed)] < needed:
                raise UpdateError(f"SortaPix {release.version} needs Python {about['python']} or newer. This is Python "
                                  f"{sys.version_info[0]}.{sys.version_info[1]}, so it has to be installed by hand.")
            names = sorted({*about["files"], "release.json"})
            users_folders = _users_folders()
            for name in names:
                if not _is_program_file(name, users_folders):
                    raise UpdateError(f"The update contains a file that is not allowed: {name!r}. It was not used.")
            if len({name.casefold() for name in names}) < len(names):
                raise not_a_release
            members = {name: archive.getinfo(FOLDER_IN_ZIP + name) for name in names}
            if sum(member.file_size for member in members.values()) > MAX_UNPACKED_BYTES:
                raise UpdateError("The update is too large once unpacked, so it was not used.")
            for name, member in members.items():
                path = target / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, open(path, "wb") as copy:
                    shutil.copyfileobj(source, copy)
            return names
    except (zipfile.BadZipFile, zlib.error, EOFError, KeyError, TypeError, ValueError, AttributeError, RuntimeError,
            RecursionError) as e:
        raise not_a_release from e


def _environment():
    """The virtual environment and its packages folder, or None without one."""
    prefix, packages = Path(sys.prefix), Path(sysconfig.get_paths()["purelib"])
    return (prefix, packages) if sys.prefix != sys.base_prefix and prefix in packages.parents else None


def _installed_torch():
    return importlib.metadata.version("torch")


def stop_preparing():
    """For when the server stops. What installs packages would go on without it,
    and be in the way of the next try."""
    global _stopped
    with _command_lock:
        _stopped = True
        if _command is not None and _command.poll() is None:
            _command.kill()


def _run(*command):
    global _command
    log = _folder() / "packages.log"
    with open(log, "ab") as output:
        with _command_lock:
            if _stopped:
                raise UpdateError("SortaPix was stopped.")
            _command = subprocess.Popen(command, cwd=APP, stdin=subprocess.DEVNULL, stdout=output,
                                        stderr=subprocess.STDOUT)
        code = _command.wait()
    if code != 0:
        lines = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        reason = next((line for line in reversed(lines) if line.startswith("ERROR")), lines[-1] if lines else "")
        raise UpdateError(f"The new packages could not be installed. {reason}")


def _prepare_packages(new, version):
    """Install changed packages beside the current ones, without touching
    those. Returns what the launcher has to exchange, or None."""
    match = re.search(r"\+cu(\d+)$", _installed_torch())
    cuda = int(match[1]) if match else None
    file, base, card = requirements(new, cuda)
    if (file, base, card) == requirements(APP, cuda):
        return None
    environment = _environment()
    if environment is None:
        raise UpdateError("This update needs other Python packages, and SortaPix can only install those itself when it "
                          "runs in a virtual environment. Please update by hand.")
    prefix, packages = environment
    size = sum(path.stat().st_size for path in packages.rglob("*") if path.is_file())
    # Once as downloads and once installed.
    if shutil.disk_usage(prefix.parent).free < 2 * size:
        raise UpdateError(f"There is not enough free space for the new packages. They need about "
                          f"{2 * size / 1024 ** 3:.1f} GB on the drive with SortaPix.")
    if card:
        (new / file).write_text(card, encoding="utf-8")
    beside = _beside(prefix)
    if beside.exists():
        shutil.rmtree(beside)
    _say(version, 35, 60, "Installing packages. This can take several minutes")
    _run(sys.executable, "-m", "venv", beside)
    python = beside / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    _run(python, "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "-r", new / file)
    return {"current": str(packages), "new": str(beside / packages.relative_to(prefix))}


def _beside(prefix):
    return prefix.with_name(prefix.name + "-update")


def _old_files():
    about = launcher.read_json(APP / "release.json")
    files = about.get("files") if isinstance(about, dict) else None
    return files if isinstance(files, list) else []


def prepare(release):
    """Get a release ready, then have the launcher install it."""
    with _folder_in_use:
        folder = _folder()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "ready.json").unlink(missing_ok=True)
        (folder / "packages.log").unlink(missing_ok=True)
        new, file = folder / "new", folder / "download.zip"
        if new.exists():
            shutil.rmtree(new)
        # Of the checksum, which the download is then compared with.
        releases.check_signature(release)
        version = release.version
        _say(version, 0, 30, "Downloading")
        releases.download(release, file, lambda percent: _say(version, percent * 3 // 10, 31, f"Downloading: {percent}%"))
        _say(version, 31, 35, "Checking the download")
        names = _unpack(file, release, new)
        file.unlink()
        packages = _prepare_packages(new, version)
        users_folders, kept = _users_folders(), {name.casefold() for name in names}
        launcher.write_json(folder / "ready.json", {
            "version": release.version, "files": names, "packages": packages, "database": "data/media/metadata.db",
            "remove": sorted(name for name in _old_files()
                             if _is_program_file(name, users_folders) and name.casefold() not in kept)})
    _say(version, 60, 62, "Restarting SortaPix to finish the update")
    restart_to_install()


def clean_up():
    """Delete what the last update left behind. Called once at the start."""
    with _folder_in_use:
        if (_folder() / "journal.json").exists():
            return
        (_folder() / "ready.json").unlink(missing_ok=True)
        environment = _environment()
        if environment is not None:
            launcher.clean_up(APP, environment[1])
            shutil.rmtree(_beside(environment[0]), ignore_errors=True)


# The Settings page

def _hindrance():
    """Why this copy cannot install updates itself, or None."""
    if (APP / ".git").exists():
        return "This copy of SortaPix came from git, so update it with: git pull"
    if restart_to_install is None:
        return "To install updates from here, start SortaPix with: python main_web.py"
    return None


def _obstacle(request):
    """Why this browser cannot install an update from the Settings page, or None."""
    hindrance = _hindrance()
    if hindrance:
        return hindrance
    if not users.is_on() and not host_link.is_host(request):
        return ("The login is off, so updates can only be installed on the computer that runs SortaPix, in the browser that SortaPix opened "
                f"there. If that one is closed, {launcher.how_to('open')}")
    return None


def _last_result(offered):
    result = launcher.read_json(_folder() / "result.json")
    if not isinstance(result, dict):
        return None
    matters = VERSION if result.get("ok") else offered and offered.version
    if result.get("version") != matters:
        return None
    return {"ok": bool(result.get("ok")), "message": str(result.get("message"))}


@router.get("/updates/status")
def status(request: Request):
    offered = available()
    return {"version": VERSION, "available": offered and {"version": offered.version, "page": offered.page},
            "obstacle": _obstacle(request), "working": _progress.get("working"),
            "part": _progress.get("part"), "error": _progress.get("error"),
            "result": _last_result(offered), "automatic": settings.get("CHECK_FOR_UPDATES", True) is not False,
            "checked": _state().get("checked")}


@router.post("/updates/check")
def check_now(request: Request):
    if not _progress.get("working"):
        _progress["error"] = None
        try:
            check()
        except UpdateError as e:
            return {**status(request), "error": str(e)}
    return status(request)


def _tell_the_icon(line):
    if launcher.with_icon:
        # In one piece, or what another thread prints could end up inside it.
        print(f"{line}\n", end="", flush=True)


def _install(release):
    _tell_the_icon(launcher.PREPARING)
    try:
        prepare(release)
    except Exception as e:
        print(f"[UPDATE] The update to {release.version} could not be prepared: {type(e).__name__}: {e}")
        _progress.update(error=str(e), working=None, part=None)
        launcher.show_progress(release.version, failed=str(e) or type(e).__name__)
        _tell_the_icon(launcher.NOT_PREPARING)


def begin():
    """Install the release that the last check found, unless that is not
    possible or has begun already. For whoever is at this computer, or passed
    _obstacle()."""
    if _hindrance():
        return
    with _starting:
        release = available()
        if release and not _progress.get("working"):
            _progress.update(error=None, working="Starting.", part=0)
            threading.Thread(target=_install, args=(release,), name="update", daemon=True).start()


@router.post("/updates/install")
def install(request: Request):
    obstacle = _obstacle(request)
    if obstacle:
        return JSONResponse({"error": obstacle}, status_code=403)
    begin()
    return status(request)


@router.post("/updates/automatic")
def set_automatic(request: Request, on: str = Form(...)):
    save_settings({**settings, "CHECK_FOR_UPDATES": on == "yes"})
    return status(request)
