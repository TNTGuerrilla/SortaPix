"""Puts the packages of SortaPix in place, for the installers.

    python install.py [--card auto|none|cu126|cu128] [--status FILE] [--lines FILE] [--cancel FILE]

It makes the virtual environment .venv beside this file, installs what the
requirements files ask for, and tries whether SortaPix works with it. The status
file always holds one line for whoever shows the progress, with bars between: a
percentage, how long it still takes, and what is being done. The other one gets a line for everything that was done.
As soon as the cancel file exists, it stops. Until everything has worked, the
environment has another name, so that half of one is never used. An environment
that has the right packages already is kept.

This file uses only Python's own library, because it runs before any package is
there.
"""
import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent
ENVIRONMENT, UNFINISHED = ".venv", ".venv-unfinished"
CARDS = ("cu126", "cu128")
GIGABYTE = 1024 ** 3
# On the drive while installing: the downloads, and then what is in them.
NEEDED = {"none": 4 * GIGABYTE, "cu126": 11 * GIGABYTE, "cu128": 11 * GIGABYTE}
# About how many MB the packages are to download.
EXPECTED = {"none": 400, "cu126": 2850, "cu128": 3200}
# Where the bar is when each part begins, in percent.
LOOKING, UNPACKING, TRYING = 2, 50, 95
HIDDEN = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


class NotInstalled(Exception):
    """With a text for the person who installs."""


class Cancelled(NotInstalled):
    pass


# The requirements

def requirements(folder, cuda):
    """What the requirements files in this folder ask for. An older CUDA
    version than the given one is raised to it, because the RTX 50 series
    needs a newer one than the others."""
    def text(name):
        file = folder / name
        return file.read_text(encoding="utf-8") if file.is_file() else ""

    if cuda is None:
        file = "requirements.txt"
        if sys.platform == "linux" and platform.machine() == "x86_64" and (folder / "requirements-cpu.txt").is_file():
            file = "requirements-cpu.txt"
        return file, text("requirements.txt"), text(file) if file != "requirements.txt" else ""
    card = re.sub(r"(?<=[/+])cu(\d+)\b", lambda match: f"cu{max(cuda, int(match[1]))}", text("requirements-gpu.txt"))
    return "requirements-gpu.txt", text("requirements.txt"), card


def card_for(compute_capability):
    """Which packages an NVIDIA card needs, by the number that nvidia-smi
    calls compute_cap. "none" for cards that are too old."""
    try:
        number = float(compute_capability)
    except ValueError:
        return "none"
    return "cu128" if number >= 12 else "cu126" if number >= 5 else "none"


def find_card():
    try:
        answer = subprocess.run(["nvidia-smi", "--query-gpu=compute_cap", "--format=csv,noheader"], timeout=30,
                                capture_output=True, text=True, stdin=subprocess.DEVNULL, **HIDDEN)
    except (OSError, subprocess.TimeoutExpired):
        return "none"
    cards = [card_for(line.strip()) for line in answer.stdout.splitlines()] if answer.returncode == 0 else []
    return max(cards, key=("none", *CARDS).index, default="none")


# Showing how far it is

class Progress:
    """show() is for the text above a bar, note() for a list of what was done.
    Without files for them, the list goes to the terminal."""

    def __init__(self, status=None, cancel=None, lines=None):
        self._status, self._cancel, self._last, self._percent = status, cancel, None, 0
        self._lines = open(lines, "w", encoding="utf-8") if lines else None

    def cancelled(self):
        return self._cancel is not None and self._cancel.exists()

    def say(self, text, percent):
        self.note(text)
        self.show(text, percent)

    def note(self, text):
        print(text, file=self._lines or sys.stdout, flush=True)

    def show(self, text, percent, detail=""):
        percent = self._percent = max(self._percent, percent)
        if self._status is None or (text, percent, detail) == self._last:
            return
        self._last = text, percent, detail
        partial = self._status.with_name(self._status.name + ".part")
        try:
            partial.write_text(f"{percent}|{detail}|{text}", encoding="utf-8")
            os.replace(partial, self._status)
        except PermissionError:
            self._last = None  # it is being read, and the next line comes soon

    def close(self):
        if self._lines:
            self._lines.close()


def in_words(seconds):
    if seconds < 45:
        return "Less than a minute"
    if seconds < 90:
        return "About a minute"
    if seconds < 57.5 * 60:
        return f"About {seconds / 60:.0f} minutes"
    return "About an hour" if seconds < 5400 else f"About {seconds / 3600:.0f} hours"


UNITS = {"bytes": 1e-6, "kB": 1e-3, "MB": 1, "GB": 1e3}


def _same(name):
    """Packages are written in several ways, such as MarkupSafe and markupsafe."""
    return re.sub(r"[-_.]+", "-", name).lower()


class Pip:
    """Turns what pip prints, and what it unpacks, into what is shown."""

    def __init__(self, progress, expected, folder):
        self._progress, self._expected, self._folder = progress, expected, folder
        self._found, self._sizes = set(), {}
        self._comes = False  # rather than being there from earlier
        self._package, self._size, self._done = None, 0, 0  # what is downloaded now, and MB before it
        self._loaded, self._speed = 0, deque()  # MB that really came, and when, for the last seconds
        self._waiting, self._there, self._all = [], set(), 0  # while unpacking
        self._lock = threading.Lock()

    def read(self, line):
        with self._lock:
            self._read(line)

    def _read(self, line):
        file = re.match(r"\s*(Downloading|Using cached) (?:\S*/)?([^\s/]+?)(\.metadata)?(?: \((([\d.]+) (\w+))\))?\s*$", line)
        package = file and re.match(r"([A-Za-z0-9_.]+?)-(\d[^-+]*?)(?:[-+].*\.whl|\.tar\.gz|\.zip)$", unquote(file[2]))
        part = re.match(r"Progress (\d+) of (\d+)", line)
        if package:
            name = f"{package[1].replace('_', '-')} {package[2]}"
            if file[3]:
                self._note_once(f"Found {name}")
            else:
                size = float(file[5]) * UNITS.get(file[6], 0) if file[4] else 0
                self._begin(package[1].replace("_", "-"), size, file[1] == "Downloading")
                size = f" ({file[4]})" if file[4] else ""
                self._progress.note(f"Downloading {name}{size}" if file[1] == "Downloading" else
                                    f"{name} was downloaded earlier{size}")
                if file[1] == "Using cached":
                    self._show_download(1)
        elif part and self._package and int(part[2]):
            self._show_download(int(part[1]) / int(part[2]))
        elif line.startswith("WARNING: Retrying"):
            self._progress.note("The connection is interrupted. Trying again.")
        elif line.startswith("Installing collected packages: "):
            self._waiting = [name.strip() for name in line.split(":", 1)[1].split(",")]
            self._all = self._weight(self._waiting)
            self._there = {folder.name for folder in self._unpacked()}
            self._progress.note(f"Unpacking {len(self._waiting)} packages")
            self._show_unpacking()

    def _note_once(self, text):
        if text not in self._found:
            self._found.add(text)
            self._progress.note(text)

    def _begin(self, name, size, comes):
        self._done += self._size
        if self._comes:
            self._loaded += self._size
        if comes:
            self._speed.append((time.monotonic(), self._loaded))
        self._comes = comes
        self._package, self._size = name, size
        self._sizes[_same(name)] = size

    def _show_download(self, part):
        amount = f": {self._size * part:.0f} of {self._size:.0f} MB" if self._size >= 5 else ""
        done = min(1, (self._done + self._size * part) / self._expected)
        self._progress.show(f"Downloading {self._package}{amount}", LOOKING + int((UNPACKING - LOOKING) * done),
                            self._time_left(part))

    def _time_left(self, part):
        if self._comes:
            now = time.monotonic()
            self._speed.append((now, self._loaded + self._size * part))
            while now - self._speed[0][0] > 20:
                self._speed.popleft()
        if len(self._speed) < 2:
            return ""
        (began, before), (now, after) = self._speed[0], self._speed[-1]
        if now - began < 3 or after <= before:
            return ""
        left = max(self._size * (1 - part), self._expected - self._done - self._size * part)
        return f"{in_words(left * (now - began) / (after - before))} left for the downloads"

    def look(self):
        """Pip says nothing while it unpacks, so this looks what is there."""
        with self._lock:
            if not self._waiting:
                return
            for folder in self._unpacked():
                if folder.name in self._there:
                    continue
                self._there.add(folder.name)
                name, _, version = folder.name.removesuffix(".dist-info").partition("-")
                self._progress.note(f"Unpacked {name.replace('_', '-')} {version.split('+')[0]}")
                self._waiting = [other for other in self._waiting if _same(other) != _same(name)]
            self._show_unpacking()

    def _unpacked(self):
        # Pip writes this file when the rest of a package is there.
        return [file.parent for file in self._folder.glob("*.dist-info/INSTALLER")]

    def _weight(self, names):
        """How long it takes, roughly: each has some small files, and some have large ones."""
        return sum(20 + self._sizes.get(_same(name), 0) for name in names)

    def _show_unpacking(self):
        if not self._waiting:
            return
        size = self._sizes.get(_same(self._waiting[0]), 0)
        amount = f" ({size / 1000:.1f} GB)" if size >= 1000 else f" ({size:.0f} MB)" if size >= 5 else ""
        done = 1 - self._weight(self._waiting) / self._all
        self._progress.show(f"Unpacking {self._waiting[0]}{amount}", UNPACKING + int((TRYING - UNPACKING) * done))


# Installing

def _run(command, progress, log, read=lambda line: None, look=lambda: None):
    """Its exit code. read() gets each line, and look() is called all the time.
    Ends it when the installation is cancelled."""
    program = subprocess.Popen([str(part) for part in command], cwd=ROOT, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                               errors="replace", env={**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"},
                               **HIDDEN)
    ended = threading.Event()

    def watch():
        while not ended.wait(0.3):
            if progress.cancelled():
                _end(program)
                return
            look()

    threading.Thread(target=watch, daemon=True).start()
    try:
        for line in program.stdout:
            if not line.startswith(("Progress ", "Requirement already satisfied")):
                log.write(line)
                log.flush()
            read(line)
        code = program.wait()
    finally:
        ended.set()
    if progress.cancelled():
        raise Cancelled("The installation was cancelled.")
    return code


def _end(program):
    """Also the programs that it has started. On Windows the python.exe of an
    environment only starts the real one."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(program.pid)], capture_output=True, **HIDDEN)
    else:
        program.kill()


def _reason(log):
    lines = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    return next((line for line in reversed(lines) if line.startswith("ERROR")), lines[-1] if lines else "")


def _pip_for(environment):
    """How to install packages there, and whether the progress can be read.
    The pip that Python came with is often newer than the one it puts into an
    environment, and is missing on some Linux systems."""
    for command in ([sys.executable, "-m", "pip", "--python", python_in(environment)],
                    [python_in(environment), "-m", "pip"]):
        answer = subprocess.run([str(part) for part in [*command, "--version"]], capture_output=True, text=True,
                                stdin=subprocess.DEVNULL, **HIDDEN)
        version = re.match(r"pip (\d+)\.(\d+)", answer.stdout)
        if answer.returncode == 0 and version:
            break
    readable = version is not None and (int(version[1]), int(version[2])) >= (24, 1)
    # Without --no-compile it prepares every file for a faster start, which
    # takes long. Python does that itself for those that are really used.
    return [*command, "install", "--disable-pip-version-check", "--no-input", "--retries", "10", "--no-compile",
            *(["--progress-bar", "raw"] if readable else [])]


def python_in(environment):
    return environment / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def packages_in(environment):
    folders = environment.glob("Lib/site-packages" if sys.platform == "win32" else "lib/python*/site-packages")
    return next(folders, environment / "site-packages")


def _fits(environment, card, file, progress, log):
    """Whether this environment has all packages already, and works."""
    if not python_in(environment).exists():
        return False
    # Pip is content with torch for a card where one for the processor is asked for.
    torch = next(packages_in(environment).glob("torch-*.dist-info"), None)
    for_card = torch and re.search(r"\+(cu\d+)", torch.name)
    if torch and (for_card[1] if for_card else "none") != card:
        return False
    missing = []
    progress.say("Looking whether the packages are there already", 0)
    code = _run([*_pip_for(environment), "--no-index", "--dry-run", "-r", file], progress, log,
                lambda line: line.startswith("Would install") and missing.append(line))
    if code or missing:
        return False
    progress.say("The packages are there already. Trying whether they work", TRYING)
    return not _run([python_in(environment), environment.parent / "main_web.py", "--trial"], progress, log)


def install(card, progress, root):
    """Raises NotInstalled when it does not work, and leaves nothing then."""
    environment, unfinished = root / ENVIRONMENT, root / UNFINISHED
    log_file = root / "data/logs/install.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    file, _base, for_card = requirements(root, None if card == "none" else int(card.removeprefix("cu")))
    if for_card:
        (root / file).write_text(for_card, encoding="utf-8")
    try:
        with open(log_file, "w", encoding="utf-8") as log:
            if _fits(environment, card, root / file, progress, log):
                return
            free = shutil.disk_usage(root).free
            if free < NEEDED[card]:
                raise NotInstalled(f"There is not enough free space. SortaPix needs {NEEDED[card] // GIGABYTE} GB on "
                                   f"this drive while it is being installed, and {free / GIGABYTE:.1f} GB are free.")
            progress.say("Preparing Python", 0)
            _remove(unfinished)
            if _run([sys.executable, "-m", "venv", unfinished], progress, log):
                raise NotInstalled(f"Python could not be prepared. {_reason(log_file)}")
            progress.say("Looking for the packages", LOOKING)
            pip = Pip(progress, EXPECTED[card], packages_in(unfinished))
            if _run([*_pip_for(unfinished), "-r", root / file], progress, log, pip.read, pip.look):
                raise NotInstalled(f"The packages could not be installed. {_reason(log_file)}")
            progress.say("Trying whether everything works", TRYING)
            if _run([python_in(unfinished), root / "main_web.py", "--trial"], progress, log):
                raise NotInstalled(f"SortaPix does not work on this computer. {_reason(log_file)}")
        _remove(environment)
        os.rename(unfinished, environment)
    except BaseException:
        shutil.rmtree(unfinished, ignore_errors=True)
        raise


def _remove(folder):
    if folder.exists():
        shutil.rmtree(folder)


def main(arguments):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--card", choices=("auto", "none", *CARDS), default="auto")
    parser.add_argument("--status", type=Path)
    parser.add_argument("--lines", type=Path)
    parser.add_argument("--cancel", type=Path)
    options = parser.parse_args(arguments)
    progress = Progress(options.status, options.cancel, options.lines)
    try:
        install(find_card() if options.card == "auto" else options.card, progress, ROOT)
    except Exception as error:
        progress.say(str(error) if isinstance(error, NotInstalled) else f"{type(error).__name__}: {error}", 0)
        return 2 if isinstance(error, Cancelled) else 1
    else:
        progress.say("Done", 100)
        return 0
    finally:
        progress.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
