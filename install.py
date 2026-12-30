"""Puts the packages of SortaPix in place, for the installers.

    python install.py [--card auto|none|cu126|cu128] [--status FILE] [--cancel FILE]

It makes the virtual environment .venv beside this file, installs what the
requirements files ask for, and tries whether SortaPix works with it. The status
file always holds one line for whoever shows the progress: a percentage or -1, a
bar, and what is being done. As soon as the cancel file exists, it stops. Until
everything has worked, the environment has another name, so that half of one is
never used.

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
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENVIRONMENT, UNFINISHED = ".venv", ".venv-unfinished"
CARDS = ("cu126", "cu128")
GIGABYTE = 1024 ** 3
# On the drive while installing: the downloads, and then what is in them.
NEEDED = {"none": 4 * GIGABYTE, "cu126": 11 * GIGABYTE, "cu128": 11 * GIGABYTE}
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
    def __init__(self, status=None, cancel=None):
        self._status, self._cancel, self._last = status, cancel, None

    def cancelled(self):
        return self._cancel is not None and self._cancel.exists()

    def say(self, text, percent=-1):
        if (text, percent) == self._last:
            return
        self._last = text, percent
        if self._status is None:
            print(text if percent < 0 else f"{text} {percent}%", flush=True)
            return
        partial = self._status.with_name(self._status.name + ".part")
        try:
            partial.write_text(f"{percent}|{text}", encoding="utf-8")
            os.replace(partial, self._status)
        except PermissionError:
            pass  # it is being read, and the next line comes soon


def package_in(line):
    """The name of a package from pip's line about a download, or None."""
    match = re.match(r"\s*(?:Downloading|Using cached) (?:\S*/)?([A-Za-z0-9_.]+)-\d\S*", line)
    return match and match[1].replace("_", "-")


class Pip:
    """Turns what pip prints into what is shown."""

    def __init__(self, progress):
        self._progress, self._package = progress, None

    def read(self, line):
        parts = re.match(r"Progress (\d+) of (\d+)", line)
        if parts and self._package and int(parts[2]):
            self._progress.say(f"Downloading {self._package}", min(100, 100 * int(parts[1]) // int(parts[2])))
        elif package_in(line):
            self._package = package_in(line)
            self._progress.say(f"Downloading {self._package}")
        elif line.startswith("WARNING: Retrying"):
            self._progress.say("The connection is interrupted. Trying again.")
        elif line.startswith("Installing collected packages"):
            self._progress.say("Unpacking everything. This can take several minutes.")


# Installing

def _run(command, progress, log, read=lambda line: None):
    """Its exit code. Ends it when the installation is cancelled."""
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

    threading.Thread(target=watch, daemon=True).start()
    try:
        for line in program.stdout:
            if not line.startswith("Progress "):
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
    return [*command, "install", "--disable-pip-version-check", "--no-input", "--retries", "10",
            *(["--progress-bar", "raw"] if readable else [])]


def python_in(environment):
    return environment / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def install(card, progress, root):
    """Raises NotInstalled when it does not work, and leaves nothing then."""
    environment, unfinished = root / ENVIRONMENT, root / UNFINISHED
    log_file = root / "data/logs/install.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(root).free
    if free < NEEDED[card]:
        raise NotInstalled(f"There is not enough free space. SortaPix needs {NEEDED[card] // GIGABYTE} GB on this drive "
                           f"while it is being installed, and {free / GIGABYTE:.1f} GB are free.")
    file, _base, for_card = requirements(root, None if card == "none" else int(card.removeprefix("cu")))
    if for_card:
        (root / file).write_text(for_card, encoding="utf-8")
    try:
        with open(log_file, "w", encoding="utf-8") as log:
            progress.say("Preparing Python")
            _remove(unfinished)
            if _run([sys.executable, "-m", "venv", unfinished], progress, log):
                raise NotInstalled(f"Python could not be prepared. {_reason(log_file)}")
            progress.say("Looking for the packages")
            if _run([*_pip_for(unfinished), "-r", root / file], progress, log, Pip(progress).read):
                raise NotInstalled(f"The packages could not be installed. {_reason(log_file)}")
            progress.say("Trying whether everything works")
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
    parser.add_argument("--cancel", type=Path)
    options = parser.parse_args(arguments)
    progress = Progress(options.status, options.cancel)
    try:
        install(find_card() if options.card == "auto" else options.card, progress, ROOT)
    except Exception as error:
        progress.say(str(error) if isinstance(error, NotInstalled) else f"{type(error).__name__}: {error}")
        return 2 if isinstance(error, Cancelled) else 1
    progress.say("Done", 100)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
