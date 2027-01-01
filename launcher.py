"""Starts SortaPix, starts it again after an update, and puts updates in place.

python main_web.py runs supervise(), which keeps a small process around the
server. backend/updates.py downloads and prepares an update while the server
runs, writes data/updates/ready.json, and lets the server stop with UPDATE_EXIT.
install() then backs up, exchanges the files, and tries the new version before
it goes live. If anything fails, everything is put back.

This file uses only Python's own library, because the packages are exchanged
while it runs. It is one file, so that it can never be half old and half new.
The journal must stay readable by later versions, since a new launcher may have
to undo what an old one began.
"""
import json
import os
import queue
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
UPDATES = "data/updates"
UPDATE_EXIT = 75
PORT = 8000
MODELS = "models"

PARTIAL = ".sortapix-part"
INSTALLING = "installing"
TRIAL_SECONDS = 600
RETRIES, RETRY_SECONDS = 60, 0.5
STOP_SECONDS = 15

# True in the process that only tries out a new version. The library must then
# stay as it is, because the update may still be undone.
trying = False
# True in a server that was started by the icon next to the clock, see tray.py.
with_icon = False
# What a server prints for the icon, which asks before it stops one then.
PREPARING, NOT_PREPARING = "[ICON] An update is being prepared.", "[ICON] No update is being prepared any more."

# Followed by JSON with how far an update is. The icon shows it in a window.
PROGRESS = "[ICON] Progress: "


def show_progress(version, part=None, until=None, text=None, failed=None):
    """Tell the icon that an update is `part` percent done, and how far the step
    that begins now goes, or why it `failed`."""
    if with_icon:
        about = {"version": version, "failed": failed} if failed else {"version": version, "part": part, "until": until, "text": text}
        # In one piece, or what another thread prints could end up inside it, and
        # on a line of its own, even after a progress bar that has not ended its.
        print(f"\n{PROGRESS}{json.dumps(about)}\n", end="", flush=True)


def how_to(what):
    """What someone at this computer does to "open" SortaPix in a browser that
    counts as being here, or to change the "users"."""
    if with_icon:
        return {"open": "right-click the SortaPix icon next to the clock, and choose Open SortaPix",
                "users": "right-click the SortaPix icon next to the clock, and choose Users and passwords"}[what]
    if "SORTAPIX_COMMAND" in os.environ:  # installed on Linux
        return f"run this in a terminal: sortapix {what}"
    return {"open": "run this in the SortaPix folder: python main_web.py --open",
            "users": "run this in the SortaPix folder: python main_web.py --users"}[what]


# Files

def _again_while_in_use(change, *args):
    """Windows refuses to change a file that another program, often a virus
    scanner, has open for a moment."""
    for attempt in range(RETRIES):
        try:
            return change(*args)
        except PermissionError:
            if attempt == RETRIES - 1:
                raise
            time.sleep(RETRY_SECONDS)


def _put(source, target):
    """Copy a file so that target is always either the old or the new one."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + PARTIAL)
    shutil.copyfile(source, partial)
    with open(partial, "rb+") as handle:
        os.fsync(handle.fileno())
    _again_while_in_use(os.replace, partial, target)


def _delete(path):
    if path.exists():
        _again_while_in_use(os.remove, path)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + PARTIAL)
    with open(partial, "w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    _again_while_in_use(os.replace, partial, path)


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _remove_empty_folders(root, names):
    for name in names:
        folder = (root / name).parent
        while folder != root:
            try:
                folder.rmdir()
            except OSError:
                break
            folder = folder.parent


# Installing

def _set_aside(packages):
    return packages.with_name(packages.name + ".old")


def _rejected(packages):
    return packages.with_name(packages.name + ".rejected")


def _exchange_packages(packages):
    current, new = Path(packages["current"]), Path(packages["new"])
    _again_while_in_use(os.rename, current, _set_aside(current))
    _again_while_in_use(os.rename, new, current)


def _restore_packages(packages):
    current = Path(packages["current"])
    if not _set_aside(current).exists():
        return  # not exchanged yet, or already put back
    rejected = _rejected(current)
    if current.exists():
        shutil.rmtree(rejected, ignore_errors=True)
        _again_while_in_use(os.rename, current, rejected)
    _again_while_in_use(os.rename, _set_aside(current), current)
    shutil.rmtree(rejected, ignore_errors=True)


def clean_up(root, packages):
    """Delete what an update leaves behind, which can be gigabytes. For the
    server, once it runs: by then the update has worked or was undone."""
    if (root / UPDATES / "journal.json").exists():
        return
    for folder in (_set_aside(packages), _rejected(packages), root / UPDATES / "new"):
        shutil.rmtree(folder, ignore_errors=True)


def _back_up(root, journal):
    backup = root / UPDATES / "backup"
    shutil.rmtree(backup, ignore_errors=True)
    if journal["packages"]:
        # From an earlier update. It would look like this one's.
        old = _set_aside(Path(journal["packages"]["current"]))
        if old.exists():
            _again_while_in_use(shutil.rmtree, old)
    existing = [name for name in [*journal["files"], *journal["remove"]] if (root / name).is_file()]
    for name in existing:
        target = backup / "files" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / name, target)
    database = root / journal["database"]
    if database.is_file():
        source, copy = sqlite3.connect(database), sqlite3.connect(backup / "metadata.db")
        try:
            source.backup(copy)
        finally:
            copy.close()
            source.close()
    return existing


def _put_back(root, journal):
    backup = root / UPDATES / "backup"
    for name in [*journal["files"], *journal["remove"]]:
        (root / (name + PARTIAL)).unlink(missing_ok=True)
        if name in journal["existing"]:
            _put(backup / "files" / name, root / name)
        else:
            _delete(root / name)
    _remove_empty_folders(root, journal["files"])
    if journal["packages"]:
        _restore_packages(journal["packages"])
    if (backup / "metadata.db").is_file():
        database = root / journal["database"]
        # What the new version may have left belongs to its own database.
        for ending in ("-wal", "-shm", "-journal"):
            _delete(database.with_name(database.name + ending))
        _put(backup / "metadata.db", database)


class UpdateFailed(Exception):
    pass


def _run_watched(root, *arguments, timeout=None, **options):
    """Run another part of SortaPix, which ends when this one does. Otherwise it
    could go on changing files while the next start puts them back."""
    program = subprocess.Popen([sys.executable, *arguments, "--watched"], cwd=root, stdin=subprocess.PIPE, **options)
    try:
        return program.wait(timeout)
    except BaseException:
        program.kill()
        program.wait()
        raise


def _try_new_version(root):
    """Start the new version where only this PC can reach it. See trial()."""
    log = root / UPDATES / "trial.log"
    try:
        with open(log, "wb") as output:
            code = _run_watched(root, str(root / "main_web.py"), "--trial", timeout=TRIAL_SECONDS, stdout=output,
                                stderr=subprocess.STDOUT)
    except subprocess.TimeoutExpired:
        raise UpdateFailed("It did not start in time.")
    if code != 0:
        lines = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        raise UpdateFailed(f"It did not start: {lines[-1] if lines else f'exit code {code}'}")


def _finish(root, journal, ok, message):
    """The journal goes last: until then, the next start undoes the update."""
    folder = root / UPDATES
    write_json(folder / "result.json", {"ok": ok, "version": journal["version"], "message": message})
    _delete(folder / "journal.json")
    print(f"[UPDATE] {message}", flush=True)


def _undo(root, journal, reason):
    if journal["stage"] == "exchange":
        show_progress(journal["version"], 94, 99, "It did not work. Putting the previous version back")
        _put_back(root, journal)
    _finish(root, journal, False, f"The update to {journal['version']} did not work, so the previous version was "
                                  f"put back. {reason}")


def install(root=ROOT):
    """Put the prepared update in place. True if the new version works."""
    (root / UPDATES).mkdir(parents=True, exist_ok=True)
    with open(root / UPDATES / INSTALLING, "w"):
        return _install(root)


def _is_installing(root):
    """Only on Windows, which does not delete a file that a program has open."""
    try:
        (root / UPDATES / INSTALLING).unlink(missing_ok=True)
        return False
    except PermissionError:
        return True


def _install(root):
    folder = root / UPDATES
    plan = read_json(folder / "ready.json")
    if plan is None:
        print("[UPDATE] No update is ready.")
        return False
    print(f"[UPDATE] Installing SortaPix {plan['version']}. Please leave this window open.", flush=True)
    journal = {**plan, "stage": "back up", "existing": []}
    write_json(folder / "journal.json", journal)
    _delete(folder / "ready.json")
    try:
        show_progress(plan["version"], 62, 68, "Backing up")
        journal["existing"] = _back_up(root, journal)
        journal["stage"] = "exchange"
        write_json(folder / "journal.json", journal)
        show_progress(plan["version"], 68, 78, "Installing")
        for name in journal["files"]:
            _put(folder / "new" / name, root / name)
        for name in journal["remove"]:
            _delete(root / name)
        _remove_empty_folders(root, journal["remove"])
        if journal["packages"]:
            _exchange_packages(journal["packages"])
        print("[UPDATE] Trying the new version.", flush=True)
        show_progress(plan["version"], 78, 94, "Trying the new version")
        _try_new_version(root)
    except (Exception, KeyboardInterrupt) as e:
        _undo(root, journal, str(e) or type(e).__name__)
        return False
    _finish(root, journal, True, f"SortaPix was updated to {journal['version']}.")
    return True


def recover(root=ROOT):
    """Undo an update that was cut off, for example by a power failure."""
    journal = read_json(root / UPDATES / "journal.json")
    if journal is not None:
        print("[UPDATE] The last update was interrupted. Putting the previous version back.", flush=True)
        _undo(root, journal, "It was interrupted.")


# Running

def is_running():
    """Whether SortaPix is running on this computer."""
    try:
        socket.create_connection(("127.0.0.1", PORT), timeout=2).close()
        return True
    except OSError:
        return False


def has_screen():
    """Whether a browser opened here would be seen by whoever started this."""
    return "SSH_CONNECTION" not in os.environ and (
        sys.platform in ("win32", "darwin") or any(os.environ.get(name) for name in ("DISPLAY", "WAYLAND_DISPLAY")))


def _in_a_terminal():
    return all(stream is not None and stream.isatty() for stream in (sys.stdin, sys.stdout))


def _run_server(root, *options):
    server = subprocess.Popen([sys.executable, str(root / "main_web.py"), "--serve", *options], cwd=root,
                              stdin=subprocess.PIPE)
    if sys.platform != "win32":
        signal.signal(signal.SIGTERM, lambda *_: server.terminate())
    while True:
        try:
            return server.wait()
        except KeyboardInterrupt:
            pass  # Ctrl+C reaches the server too, which then stops by itself


def supervise(root=ROOT):
    """Run the server until it stops for another reason than an update."""
    recover(root)
    options = ["--open-browser"] if _in_a_terminal() and has_screen() else []
    while True:
        code = _run_server(root, *options)
        if code != UPDATE_EXIT:
            return code
        options = []  # the page that asked for the update is still open
        # Read from disk again, so it is the version that prepared the update.
        # -S leaves the packages alone, which are about to be exchanged.
        _run_watched(root, "-S", str(root / "main_web.py"), "--install-update")


def when_launcher_ends(stop, obey=None):
    """Call stop() when the launcher is gone, however it ended: the server's
    input is a pipe that closes with it. Until then, obey() gets each line that
    the launcher sends."""
    # Moved away from standard input. On Windows, libraries such as numpy look at
    # that while they load, and would wait for the read below forever.
    pipe = os.dup(0)
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)

    def watch():
        try:
            with os.fdopen(pipe, "rb") as lines:
                for line in lines:
                    if obey is not None:
                        obey(line.decode("utf-8", "replace").strip())
        except OSError:
            pass
        stop()

    threading.Thread(target=watch, name="launcher-watch", daemon=True).start()


def host_for(settings):
    """Where the server listens: for the home network, or only for this
    computer."""
    return "127.0.0.1" if settings.get("OTHER_DEVICES", True) is False else "0.0.0.0"


def serve(open_browser=False, for_icon=False):
    """The server itself. Returns its exit code."""
    global with_icon
    with_icon = for_icon

    import uvicorn

    from backend import from_icon, host_link, updates
    from config import settings

    # The icon keeps a log. A line for each picture would push out the rest, and
    # addresses have in them what people searched for.
    server = uvicorn.Server(uvicorn.Config("backend.api:app", host=host_for(settings), port=PORT, access_log=not for_icon))
    updating = threading.Event()
    asked = queue.SimpleQueue()

    def stop():
        server.should_exit = True

    def stop_soon(code):
        stop()
        late = threading.Timer(STOP_SECONDS, stop_now, (code,))
        late.daemon = True
        late.start()

    def stop_for_update():
        updating.set()
        stop_soon(UPDATE_EXIT)

    def stop_now(code):
        """A video being analyzed could hold it up for minutes. The next scan
        simply starts it again, but one being saved has to be finished."""
        updates.stop_preparing()
        analyzer = sys.modules.get("analyzer.categorize")
        if analyzer is not None:
            analyzer._saving.acquire(timeout=STOP_SECONDS)
        os._exit(code)

    def when_ready():
        while not server.started:
            if server.should_exit:
                return
            time.sleep(0.1)
        if open_browser:
            host_link.open_browser()
        while True:
            from_icon.obey(asked.get())

    def obey(line):
        if line == "stop":
            stop_soon(0)
        else:
            asked.put(line)

    threading.Thread(target=when_ready, name="when-ready", daemon=True).start()
    updates.restart_to_install = stop_for_update
    when_launcher_ends(lambda: stop_soon(0), obey)
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    updates.stop_preparing()
    if updating.is_set():
        return UPDATE_EXIT
    return 0 if server.started else 3


def trial():
    """Whether this version works: it opens the library, shows a page, and can
    load everything that analysis needs. Ends the process with 0 if so."""
    global trying
    trying = True
    try:
        import urllib.request

        import uvicorn

        import backend.api  # noqa: F401 - here, so that an error names its cause

        server = uvicorn.Server(uvicorn.Config("backend.api:app", host="127.0.0.1", port=0, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        while not server.started:
            if not thread.is_alive():
                raise RuntimeError("the server stopped")
            time.sleep(0.1)
        port = server.servers[0].sockets[0].getsockname()[1]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        # The one page that is also shown to visitors who are not signed in.
        opener.open(f"http://127.0.0.1:{port}/login", timeout=60).read()
        from backend import gallery

        gallery.home_groups(50, 0)
        import analyzer.categorize  # noqa: F401 - loads torch, OpenCV and the rest
    except BaseException:
        traceback.print_exc()
        sys.stderr.flush()
        os._exit(1)
    os._exit(0)


def _run_icon(arguments, root=ROOT):
    try:
        import tray
    except Exception:
        # An update that was cut off can leave a tray.py that does not fit this
        # file. It has to be undone here, as nothing else would get that far.
        if read_json(root / UPDATES / "journal.json") is None or _is_installing(root):
            raise
        recover(root)
        subprocess.Popen([sys.executable, str(root / "main_web.py"), *arguments], cwd=root)
        return 0
    return tray.main(arguments)


def _say_in_a_box(text):
    """For programs that have no window to print in."""
    import ctypes

    ctypes.windll.user32.MessageBoxW(None, text, "SortaPix", 0x50030)


def use_utf8_output():
    """Let any file name be printed. Output that goes to a file otherwise uses
    this PC's own alphabet, and the first other name would stop the work."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _choose_place_for_models(root):
    """An installed copy keeps its models with it, so that they go with it,
    unless this computer has a place that all programs share."""
    if (root / "release.json").exists() and not {"HF_HOME", "HF_HUB_CACHE"} & set(os.environ):
        os.environ["HF_HUB_CACHE"] = str(root / MODELS)


def main(arguments):
    """What main_web.py does. Returns the exit code."""
    global with_icon
    use_utf8_output()
    # Everything is found relative to this folder, wherever the terminal is.
    os.chdir(ROOT)
    _choose_place_for_models(ROOT)
    if "--users" in arguments:
        from backend import users_terminal

        users_terminal.run()
        return 0
    if "--erase" in arguments:
        from backend.erase import run_from_terminal

        run_from_terminal()
        return 0
    if "--open" in arguments:
        from backend.host_link import open_from_terminal

        open_from_terminal()
        return 0
    if "--link" in arguments:
        from backend.first_start import link_from_terminal

        link_from_terminal()
        return 0
    if "--other-devices" in arguments:
        from config import save_settings, settings

        answer = arguments[arguments.index("--other-devices") + 1:][:1]
        if answer not in (["yes"], ["no"]):
            return 1
        save_settings({**settings, "OTHER_DEVICES": answer == ["yes"]})
        return 0
    if "--quit" in arguments or "--start-with-windows" in arguments:
        if sys.platform != "win32":
            return 1
        import tray

        if "--quit" in arguments:
            return 0 if tray.quit_running(ROOT) else 1
        tray.set_start_with_windows(ROOT, True)
        return 0
    if "--tray" in arguments:
        if sys.platform == "win32":
            try:
                return _run_icon(arguments)
            except Exception as error:
                traceback.print_exc()
                _say_in_a_box(f"SortaPix cannot start. {type(error).__name__}: {error}")
                return 1
        print("The icon next to the clock is only made for Windows. SortaPix runs in this terminal instead.")
    if "--users-window" in arguments:
        from backend import host_window

        host_window.run()
        return 0
    if "--serve" in arguments:
        return serve(open_browser="--open-browser" in arguments, for_icon="--for-icon" in arguments)
    if "--update-window" in arguments:
        from backend import update_window

        update_window.run()
        return 0
    if "--watched" in arguments:
        when_launcher_ends(lambda: os._exit(1))
    if "--message" in arguments:
        from backend import look

        return look.message(arguments[arguments.index("--message") + 1])
    if "--trial" in arguments:
        return trial()
    if "--install-update" in arguments:
        with_icon = "--for-icon" in arguments
        return 0 if install() else 1
    return supervise()
