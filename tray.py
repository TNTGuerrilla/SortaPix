"""SortaPix without a window: an icon next to the clock. Only for Windows.

python main_web.py --tray starts this with pythonw.exe, which has no window. It
does what launcher.supervise() does in a terminal, and more: it runs the server,
sends it what is chosen in the icon's menu, keeps what it prints in a log, and
has updates put in place.

Like launcher.py, this uses only Python's own library, because the packages are
exchanged while it runs. After an update it starts itself anew, so an old one
never stays beside a new server.
"""
import contextlib
import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import winreg
import zlib
from ctypes import wintypes
from pathlib import Path

import launcher

LOG = "data/logs/sortapix.log"
LOG_BYTES = 1_000_000
INTRODUCED = "data/icon-introduced"
# What the server and the other helpers may need to end by themselves.
PATIENCE_SEC = 3 * launcher.STOP_SECONDS

STARTING, RUNNING, STOPPING = "SortaPix is starting", "SortaPix", "SortaPix is stopping"
UPDATING = "SortaPix is being updated. This takes a few minutes."
ERASING = "SortaPix is stopped while stored data is erased"
# The first paragraph of a message is its title.
PORT_TAKEN = (f"SortaPix cannot start\n\nAnother program on this computer uses port {launcher.PORT}. Close that program, "
              "and start SortaPix again.")
STOPPED = "SortaPix has stopped because of an error\n\nWhat happened is in this file:\n{log}"
CANCELS_UPDATE = ("SortaPix is preparing an update\n\nStopping SortaPix now cancels that. You can install the update "
                  "again later.")
INSTALL_FAILED = "Installing it stopped because of an error. What happened is in this file: " + LOG
STILL_ENDING = "SortaPix is still ending\n\nIt was closed a moment ago. Wait a minute, and start it again."


# The log

class Log:
    """What would be shown in a terminal, in a file of limited size. The one
    before it is kept too."""

    def __init__(self, path, most=LOG_BYTES):
        self.path, self.most = Path(path), most
        self._lock, self._file = threading.Lock(), None

    def write(self, line):
        with self._lock:
            # A full disk must not stop the server, which waits for its output
            # to be read.
            with contextlib.suppress(OSError):
                if self._file is None:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    self._file = open(self.path, "a", encoding="utf-8", errors="replace")
                self._file.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
                self._file.flush()
                if self._file.tell() > self.most:
                    self._close()
                    os.replace(self.path, self.path.with_name(f"{self.path.stem}-older{self.path.suffix}"))

    def _close(self):
        if self._file is not None:
            file, self._file = self._file, None
            file.close()

    def close(self):
        with self._lock, contextlib.suppress(OSError):
            self._close()

    def follow(self, output, meant_for_us=lambda line: False):
        """Write down each line of a program's output until it ends."""
        with contextlib.suppress(OSError, ValueError):
            for raw in output:
                # Only the last state of a progress bar, which goes back to the
                # start of its line again and again.
                line = raw.decode("utf-8", "replace").rstrip().rpartition("\r")[2]
                if line.strip() and not meant_for_us(line):
                    self.write(line)


class _Printed:
    """Takes the place of sys.stdout, which a program without a window has not."""

    def __init__(self, log):
        self._log = log

    def write(self, text):
        for line in text.splitlines():
            if line.strip():
                self._log.write(line)
        return len(text)

    def flush(self):
        pass


# Running the server

def _python(name):
    beside = Path(sys.executable).with_name(name)
    return str(beside if beside.exists() else sys.executable)


def _start(root, *arguments, **options):
    """Start python.exe with a console that is not shown. With pythonw.exe,
    each program that it starts, like Tesseract, would open a window."""
    return subprocess.Popen([_python("python.exe"), "-u", *arguments], cwd=root, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW, **options)


def _step_in(line):
    """What launcher.show_progress() printed, or None. The names of photos are
    printed too, and may say anything."""
    if not line.startswith(launcher.PROGRESS):
        return None
    try:
        step = json.loads(line.removeprefix(launcher.PROGRESS))
    except (ValueError, RecursionError):
        return None
    if not isinstance(step, dict) or not isinstance(step.get("version"), str):
        return None
    if isinstance(step.get("failed"), str):
        return step
    fits = all(type(step.get(name)) is int and 0 <= step[name] <= 100 for name in ("part", "until"))
    return step if fits and isinstance(step.get("text"), str) else None


class Runner:
    """Runs the server once, and what an update needs after it."""

    def __init__(self, root, log, tell, before_update=lambda: None, progress=lambda step: None):
        self.root, self.log, self.tell, self.before_update = root, log, tell, before_update
        self.progress = progress  # gets None when an update begins, and then each step
        self._lock, self._server, self._wanted = threading.Lock(), None, None
        self._early = []  # asked for before there was a server
        self.preparing = False  # whether the server is getting an update ready

    def send(self, line):
        """Ask the server for something. What comes before it is ready waits."""
        with self._lock:
            if self._wanted is not None:
                return False
            if self._server is None:
                if line not in self._early:
                    self._early.append(line)
                return True
            return self._write(line)

    def _write(self, line):
        try:
            self._server.stdin.write(f"{line}\n".encode())
            self._server.stdin.flush()
            return True
        except OSError:
            return False

    def stop(self, wanted):
        """End the server. run() then returns what was wanted. The first wish
        counts, except that quitting always does."""
        with self._lock:
            if self._wanted is None or wanted == "quit":
                self._wanted = wanted
            server = self._server
            if server is not None:
                self._write("stop")
        if server is not None:
            late = threading.Timer(PATIENCE_SEC, server.kill)
            late.daemon = True
            late.start()

    def wait(self, seconds):
        """Until the server has ended, but not for longer than this."""
        server = self._server
        if server is not None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                server.wait(seconds)

    def run(self, *options):
        """Returns "updated", what stop() was called with, or "failed"."""
        with self._lock:
            self._server, self.preparing = None, False
        launcher.recover(self.root)
        with self._lock:
            early, self._early = self._early, []
            if self._wanted is not None:
                return self._taken()
            self._server = _start(self.root, "main_web.py", "--serve", "--for-icon", *options, stdin=subprocess.PIPE)
            for line in early:
                if line != "open /" or "--open-browser" not in options:  # or it would open twice
                    self._write(line)
        server = self._server
        threading.Thread(target=self._notice_when_ready, args=(server,), daemon=True).start()
        code = self._follow(server, self._notice_update)
        cut_off, self.preparing = self.preparing and code != launcher.UPDATE_EXIT, False
        if cut_off:
            self.progress(None)  # closes the window
        if code == launcher.UPDATE_EXIT:
            self.tell(UPDATING)
            self.before_update()
            # -S leaves the packages alone, which are about to be exchanged.
            code = self._follow(_start(self.root, "-S", "main_web.py", "--install-update", "--for-icon", "--watched",
                                       stdin=subprocess.PIPE), self._notice_progress)
            if self._wanted == "quit":
                return "quit"
            if code == 0:
                self.progress({"part": 94, "until": 100, "text": "Starting SortaPix", "waiting": True})
            else:
                result = launcher.read_json(self.root / launcher.UPDATES / "result.json")
                # One that says it worked is from an earlier update.
                known = isinstance(result, dict) and not result.get("ok")
                self.progress({"failed": str(result.get("message")) if known else INSTALL_FAILED})
            return "updated"
        with self._lock:
            if self._wanted is not None:
                return self._taken()
        self.log.write(f"[ICON] The server ended with code {code}.")
        return "failed"

    def _taken(self):
        wanted, self._wanted = self._wanted, None
        return wanted

    def _notice_update(self, line):
        for text, preparing in ((launcher.PREPARING, True), (launcher.NOT_PREPARING, False)):
            if line.endswith(text):
                self.preparing = preparing
                if preparing:
                    self.progress(None)
        return self.preparing and self._notice_progress(line)

    def _notice_progress(self, line):
        step = _step_in(line)
        if step:
            self.progress(step)
        return bool(step)

    def _follow(self, program, notice=lambda line: False):
        # In a thread, because something it started could keep the output open.
        reader = threading.Thread(target=self.log.follow, args=(program.stdout, notice), daemon=True)
        reader.start()
        code = program.wait()
        reader.join(5)
        return code

    def _notice_when_ready(self, server):
        while server.poll() is None:
            if launcher.is_running():
                self.tell(RUNNING)
                return
            time.sleep(0.5)


def _is_sortapix():
    """Whether the program that has the port is SortaPix."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        page = opener.open(f"http://127.0.0.1:{launcher.PORT}/login", timeout=10)
    except urllib.error.HTTPError as error:
        page = error  # it is not set up yet
    except (OSError, ValueError):
        return False
    try:
        return b"<title>SortaPix" in page.read(100_000)
    except (OSError, ValueError):
        return False


# Starting with Windows

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Where Task Manager and Settings note which of those are turned off.
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
RUN_NAME = "SortaPix"
RUN_MOST = 260  # longer ones are not started


def _start_command(root):
    return subprocess.list2cmdline([_python("pythonw.exe"), str(Path(root) / "main_web.py"), "--tray", "--quiet"])


def _registry(key):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as opened:
            return winreg.QueryValueEx(opened, RUN_NAME)[0]
    except OSError:
        return None


def starts_with_windows(root):
    command, noted = _registry(RUN_KEY), _registry(APPROVED_KEY)
    if not isinstance(command, str) or command.casefold() != _start_command(root).casefold():
        return False  # also when it starts a copy in another folder
    return not (isinstance(noted, bytes) and noted and noted[0] & 1)


def set_start_with_windows(root, on):
    command = _start_command(root)
    if on and len(command) > RUN_MOST:
        raise OSError("The folder that SortaPix is in has too long an address. Windows does not start such programs "
                      "by itself.")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if on:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, command)
        else:
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteValue(key, RUN_NAME)
    with contextlib.suppress(FileNotFoundError), \
            winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY, access=winreg.KEY_SET_VALUE) as key:
        winreg.DeleteValue(key, RUN_NAME)


# The menu

def _numbers(version):
    try:
        return tuple(int(number) for number in version.split("."))
    except (AttributeError, ValueError):
        return ()


def offered_update(root):
    """The version that can be installed, or None. Copies from git have no
    release.json, and are updated with git."""
    about = launcher.read_json(root / "release.json")
    state = launcher.read_json(root / launcher.UPDATES / "state.json")
    found = state.get("found") if isinstance(state, dict) else None
    if (root / ".git").exists() or not isinstance(about, dict) or not isinstance(found, dict):
        return None
    version = found.get("version")
    return version if _numbers(version) > _numbers(about.get("version")) > () else None


LINE = (None, None, False)


def menu(state, update, with_windows):
    """[(text, what it does or None, whether it is ticked)]. LINE is a line."""
    if state not in (STARTING, RUNNING):
        return [(state, None, False)]
    return [
        ("Open SortaPix", "open /", False),
        LINE,
        *((name, f"open {page}", False) for name, page in (
            ("Map", "/map"), ("Albums", "/albums"), ("Places", "/places"), ("People", "/people"),
            ("Custom Tags", "/custom_tags"), ("Hidden", "/hidden"), ("Folders", "/folders"))),
        LINE,
        ("Detect New Media", "scan", False),
        ("Settings", "open /settings", False),
        LINE,
        *([(f"Install update {update}", "update", False)] if update else []),
        ("Users and passwords", "users", False),
        ("Start with Windows", "startup", with_windows),
        ("Restart", "restart", False),
        ("Quit", "quit", False),
    ]


# Windows

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WindowProcedure = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

WM_NULL, WM_DESTROY, WM_CLOSE, WM_ENDSESSION, WM_CONTEXTMENU = 0x0000, 0x0002, 0x0010, 0x0016, 0x007B
WM_APP = 0x8000
FROM_ICON, FROM_THREAD, FROM_SECOND_START = WM_APP + 1, WM_APP + 2, WM_APP + 3
SELECTED, SELECTED_WITH_KEY = 0x0400, 0x0401
ADD, MODIFY, DELETE, SET_VERSION = 0, 1, 2, 4
HAS_MESSAGE, HAS_ICON, HAS_TIP, HAS_NOTICE, SHOWS_TIP = 0x01, 0x02, 0x04, 0x10, 0x80
ANYONE = 0xFFFFFFFF
ALREADY_EXISTS = 183


class WindowClass(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("procedure", WindowProcedure), ("extra", ctypes.c_int),
                ("window_extra", ctypes.c_int), ("instance", wintypes.HINSTANCE), ("icon", wintypes.HICON),
                ("cursor", wintypes.HANDLE), ("background", wintypes.HBRUSH), ("menu", wintypes.LPCWSTR),
                ("name", wintypes.LPCWSTR)]


class IconData(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("window", wintypes.HWND), ("number", wintypes.UINT),
                ("flags", wintypes.UINT), ("message", wintypes.UINT), ("icon", wintypes.HICON),
                ("tip", wintypes.WCHAR * 128), ("state", wintypes.DWORD), ("state_mask", wintypes.DWORD),
                ("notice", wintypes.WCHAR * 256), ("version", wintypes.UINT), ("title", wintypes.WCHAR * 64),
                ("notice_flags", wintypes.DWORD), ("guid", ctypes.c_byte * 16), ("notice_icon", wintypes.HICON)]


def _declare(library, name, result, *arguments):
    # Without this, ctypes would cut handles off after 32 bits.
    function = getattr(library, name)
    function.restype, function.argtypes = result, arguments


for _entry in (
    (user32, "RegisterClassW", wintypes.ATOM, ctypes.POINTER(WindowClass)),
    (user32, "CreateWindowExW", wintypes.HWND, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
     ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE,
     wintypes.LPVOID),
    (user32, "DefWindowProcW", LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM),
    (user32, "DestroyWindow", wintypes.BOOL, wintypes.HWND),
    (user32, "PostQuitMessage", None, ctypes.c_int),
    (user32, "GetMessageW", wintypes.BOOL, ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT),
    (user32, "DispatchMessageW", LRESULT, ctypes.POINTER(wintypes.MSG)),
    (user32, "PostMessageW", wintypes.BOOL, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM),
    (user32, "SendMessageTimeoutW", LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
     wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)),
    (user32, "FindWindowW", wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR),
    (user32, "RegisterWindowMessageW", wintypes.UINT, wintypes.LPCWSTR),
    (user32, "SetForegroundWindow", wintypes.BOOL, wintypes.HWND),
    (user32, "AllowSetForegroundWindow", wintypes.BOOL, wintypes.DWORD),
    (user32, "SetProcessDpiAwarenessContext", wintypes.BOOL, wintypes.HANDLE),
    (user32, "GetSystemMetrics", ctypes.c_int, ctypes.c_int),
    (user32, "GetDoubleClickTime", wintypes.UINT),
    (user32, "LoadImageW", wintypes.HANDLE, wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int,
     ctypes.c_int, wintypes.UINT),
    (user32, "CreatePopupMenu", wintypes.HMENU),
    (user32, "AppendMenuW", wintypes.BOOL, wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR),
    (user32, "SetMenuDefaultItem", wintypes.BOOL, wintypes.HMENU, wintypes.UINT, wintypes.UINT),
    (user32, "TrackPopupMenu", ctypes.c_int, wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
     wintypes.HWND, wintypes.LPVOID),
    (user32, "DestroyMenu", wintypes.BOOL, wintypes.HMENU),
    (user32, "MessageBoxW", ctypes.c_int, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT),
    (shell32, "Shell_NotifyIconW", wintypes.BOOL, wintypes.DWORD, ctypes.POINTER(IconData)),
    (kernel32, "GetModuleHandleW", wintypes.HMODULE, wintypes.LPCWSTR),
    (kernel32, "CreateMutexW", wintypes.HANDLE, wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR),
    (kernel32, "CloseHandle", wintypes.BOOL, wintypes.HANDLE),
):
    _declare(*_entry)


def _message(text, kind):
    TOPMOST, IN_FRONT = 0x40000, 0x10000
    return user32.MessageBoxW(None, text, "SortaPix", kind | TOPMOST | IN_FRONT)


def _in_our_look(text, **options):
    """Shown by a program of its own, see backend/look.py. True or False is the
    answer, and None means that it could not be shown."""
    try:
        program = _start(launcher.ROOT, "-S", "main_web.py", "--message", json.dumps({"text": text, **options}),
                         "--watched", stdin=subprocess.PIPE)
        print(program.stdout.read().decode("utf-8", "replace"), end="")
        return {10: True, 11: False}.get(program.wait())
    except OSError:
        return None


def say(text):
    if _in_our_look(text) is None:
        _message(text, 0x30)


def ask(text, yes, no, safe="yes"):
    """`safe` is what Enter answers."""
    answer = _in_our_look(text, yes=yes, no=no, safe=safe)
    if answer is None:
        return _message(f"{text}\n\n{yes}?", 0x24 if safe == "yes" else 0x124) == 6
    return answer


def _name_for(root):
    """The same for each start of this copy, and another for a second copy."""
    return f"SortaPixIcon-{zlib.crc32(str(Path(root).resolve()).casefold().encode()):08x}"


class Icon:
    """The icon, its hidden window, and the menu. Everything here belongs to
    the thread that made it, except call()."""

    def __init__(self, root, choose, ending=lambda: None, closing=lambda: None, started_again=lambda state: None):
        self.root, self.choose = root, choose
        self.ending, self.closing, self.started_again = ending, closing, started_again
        self.state, self.shown = STARTING, False
        self._waiting, self._last_open = queue.SimpleQueue(), 0.0
        self._procedure = WindowProcedure(self._received)  # kept, as Windows only has its address
        self._taskbar_made = user32.RegisterWindowMessageW("TaskbarCreated")
        instance, name = kernel32.GetModuleHandleW(None), _name_for(root)
        kind = WindowClass(procedure=self._procedure, instance=instance, name=name)
        user32.RegisterClassW(ctypes.byref(kind))
        self.window = user32.CreateWindowExW(0, name, "SortaPix", 0, 0, 0, 0, 0, None, None, instance, None)
        if not self.window:
            raise ctypes.WinError(ctypes.get_last_error())
        picture = str(root / "static" / "favicon.ico")
        FROM_FILE = 0x10
        self._small, self._large = (
            user32.LoadImageW(None, picture, 1, user32.GetSystemMetrics(size), user32.GetSystemMetrics(size + 1), FROM_FILE)
            for size in (49, 11))
        self._show()

    def _data(self, flags=0, **values):
        return IconData(size=ctypes.sizeof(IconData), window=self.window, number=1, flags=flags, **values)

    def _show(self):
        """Fails while there is no taskbar yet. It says so once there is."""
        data = self._data(HAS_MESSAGE | HAS_ICON | HAS_TIP | SHOWS_TIP, message=FROM_ICON, icon=self._small, tip=self.state)
        self.shown = False
        if shell32.Shell_NotifyIconW(ADD, ctypes.byref(data)):
            self._is_shown()

    def _is_shown(self):
        """Without this, Windows would send other messages for a click."""
        self.shown = True
        shell32.Shell_NotifyIconW(SET_VERSION, ctypes.byref(self._data(version=4)))

    def set_state(self, state):
        self.state = state
        if not shell32.Shell_NotifyIconW(MODIFY, ctypes.byref(self._data(HAS_TIP | SHOWS_TIP, tip=state[:127]))):
            self._show()  # Windows was too busy the first time
        elif not self.shown:
            self._is_shown()  # it was added, although Windows had said no

    def notify(self, title, text):
        OWN_LARGE_ICON = 0x24
        data = self._data(HAS_NOTICE, title=title[:63], notice=text[:255], notice_flags=OWN_LARGE_ICON, notice_icon=self._large)
        shell32.Shell_NotifyIconW(MODIFY, ctypes.byref(data))

    def call(self, function, *arguments):
        """Have the thread of the icon do something."""
        self._waiting.put((function, arguments))
        user32.PostMessageW(self.window, FROM_THREAD, 0, 0)

    def run(self):
        """Until close()."""
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.DispatchMessageW(ctypes.byref(message))

    def close(self):
        shell32.Shell_NotifyIconW(DELETE, ctypes.byref(self._data()))
        user32.DestroyWindow(self.window)

    def _open(self):
        # Both clicks of a double-click arrive here.
        now = time.monotonic()
        if now - self._last_open > user32.GetDoubleClickTime() / 1000:
            self._last_open = now
            self._choose("open /")

    def _choose(self, what):
        if self.state in (STARTING, RUNNING):
            user32.AllowSetForegroundWindow(ANYONE)  # or the browser would stay behind other windows
            self.choose(what)

    def _received(self, window, message, first, second):
        try:
            if message == FROM_ICON:
                event = second & 0xFFFF
                if event in (SELECTED, SELECTED_WITH_KEY):
                    self._open()
                elif event == WM_CONTEXTMENU:
                    self._show_menu(*(ctypes.c_short(part & 0xFFFF).value for part in (first, first >> 16)))
                return 0
            if message == FROM_THREAD:
                function, arguments = self._waiting.get_nowait()
                function(*arguments)
                return 0
            if message == FROM_SECOND_START:
                if self.state in (STARTING, RUNNING):
                    self._choose("open /")
                else:
                    self.started_again(self.state)
                return 1
            if message == WM_CLOSE:
                self.closing()  # which closes the window at last
                return 0
            if message == self._taskbar_made:
                self._show()  # Explorer has started, or started again
                return 0
            if message == WM_ENDSESSION and first:
                self.ending()
                return 0
            if message == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            traceback.print_exc()
            return 0
        return user32.DefWindowProcW(window, message, first, second)

    def _show_menu(self, x, y):
        GREY, TICKED, SEPARATOR = 0x1, 0x8, 0x800
        RETURN_IT, RIGHT_BUTTON = 0x100, 0x2
        entries = menu(self.state, offered_update(self.root), starts_with_windows(self.root))
        shown = user32.CreatePopupMenu()
        try:
            for number, (text, what, ticked) in enumerate(entries, 1):
                flags = SEPARATOR if text is None else GREY if what is None else TICKED if ticked else 0
                # An "&" would underline the next letter instead.
                user32.AppendMenuW(shown, flags, number, text and text.replace("&", "&&"))
            if entries[0][1]:
                user32.SetMenuDefaultItem(shown, 1, 0)
            # Otherwise the menu stays open when someone clicks elsewhere.
            user32.SetForegroundWindow(self.window)
            chosen = user32.TrackPopupMenu(shown, RETURN_IT | RIGHT_BUTTON, x, y, 0, self.window, None)
            user32.PostMessageW(self.window, WM_NULL, 0, 0)
        finally:
            user32.DestroyMenu(shown)
        if chosen:
            self._choose(entries[chosen - 1][1])


# Users and passwords

class UsersWindow:
    """A program of its own, see backend/host_window.py. It asks for SortaPix to
    be stopped while it erases something."""

    def __init__(self, root, log, stop):
        self.root, self.log, self.stop = root, log, stop
        self.finished = threading.Event()  # SortaPix may start again
        self._program, self._closed = None, False

    def _is_open(self):
        return self._program is not None and self._program.poll() is None

    def send(self, line):
        with contextlib.suppress(OSError, ValueError, AttributeError):
            self._program.stdin.write(f"{line}\n".encode())
            self._program.stdin.flush()

    def show(self):
        if self._is_open():
            self.send("show")
            return
        self._closed = False
        self._program = _start(self.root, "main_web.py", "--users-window", stdin=subprocess.PIPE)
        threading.Thread(target=self._listen, args=(self._program,), daemon=True).start()

    def _listen(self, program):
        self.log.follow(program.stdout, self._obey)
        self.finished.set()
        if program.wait() != 0 and not self._closed:
            say(f"The window for users and passwords has ended because of an error\n\nWhat happened is in this file:\n"
                f"{self.log.path}")

    def _obey(self, line):
        if line == "stop":
            self.finished.clear()
            self.stop()
        elif line == "start":
            self.finished.set()
        return line in ("stop", "start")

    def close(self):
        if self._is_open():
            self._closed = True
            self._program.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self._program.wait(5)


class UpdateWindow:
    """A program of its own, see backend/update_window.py, which shows how far an
    update is. It outlives this one, which starts itself anew at the end."""

    def __init__(self, root, log):
        self.root, self.log, self._program = root, log, None

    def show(self, step):
        """None is the begin of an update. Someone who has closed the window does
        not get it again before the next one."""
        if step is None:
            self.close()
            self._program = None
            return
        with contextlib.suppress(OSError, ValueError):
            if self._program is None:
                self._program = _start(self.root, "-S", "main_web.py", "--update-window", stdin=subprocess.PIPE)
                threading.Thread(target=self.log.follow, args=(self._program.stdout,), daemon=True).start()
            self._program.stdin.write(f"{json.dumps(step)}\n".encode())
            self._program.stdin.flush()

    def close(self):
        """It then ends, unless it still has something to show."""
        if self._program is not None:
            with contextlib.suppress(OSError, ValueError):
                self._program.stdin.close()


# All of it

class App:
    def __init__(self, root, quiet=False, updated=False):
        self.root, self.quiet, self.updated = root, quiet, updated
        self.log = Log(root / LOG)
        self.icon = Icon(root, self.choose, self.end_with_windows, lambda: self.stop("quit"), self.started_again)
        self.users = UsersWindow(root, self.log, self.pause)
        self.updating = UpdateWindow(root, self.log)
        # That window may have packages open which the update exchanges.
        self.runner = Runner(root, self.log, self.tell, before_update=self.users.close,
                             progress=self.updating.show)
        self.again = None  # with which options to start anew after this one has ended
        self._wanted_again = False
        self._asking = None

    def tell(self, state):
        self.icon.call(self._tell, state)

    def _tell(self, state):
        # The server may say that it is ready while it is being stopped.
        if state != RUNNING or self.icon.state == STARTING:
            self.icon.set_state(state)

    def notify(self, title, text):
        self.icon.call(self.icon.notify, title, text)

    def stop(self, wanted, state=STOPPING):
        self.tell(state)
        self.runner.stop(wanted)

    def pause(self):
        """For erasing. The users window has asked for it."""
        if self.runner.preparing:
            self.users.finished.set()
            self.users.send("updating")
        else:
            self.stop("pause", ERASING)

    def started_again(self, state):
        """Someone has started SortaPix while it could not open a page."""
        if state == STOPPING:
            self._wanted_again = True
        else:
            self.icon.notify("SortaPix", state)

    def choose(self, what):
        """Something in the menu was chosen."""
        if what in ("restart", "quit"):
            if self.runner.preparing:
                self._beside(self._stop_after_asking, what)
            else:
                self.stop(what)
        elif what == "users":
            self.users.show()
        elif what == "startup":
            try:
                set_start_with_windows(self.root, not starts_with_windows(self.root))
            except OSError as error:
                self._beside(say, f"This could not be changed\n\n{error}")
        else:
            if self.runner.send(what) and what == "scan":
                self.icon.notify("Looking for new photos and videos", "SortaPix shows how far it is at the bottom of its menu.")

    def _beside(self, function, *arguments):
        """The icon's own thread must not wait for an answer. One at a time."""
        if self._asking is None or not self._asking.is_alive():
            self._asking = threading.Thread(target=function, args=arguments, daemon=True)
            self._asking.start()

    def _stop_after_asking(self, what):
        if ask(CANCELS_UPDATE, "Stop anyway", "Cancel", safe="no"):
            self.stop(what)

    def end_with_windows(self):
        self.runner.stop("quit")
        self.runner.wait(4)  # Windows ends programs that take longer than 5 seconds

    def work(self):
        try:
            self._work()
        except Exception as error:
            traceback.print_exc()
            say(f"SortaPix had to stop\n\n{type(error).__name__}: {error}")
        finally:
            self.runner.stop("quit")
            self.users.close()
            self.updating.close()
            self.icon.call(self.icon.close)

    def run(self):
        """Until SortaPix has ended. Returns with which options to start it anew,
        or None."""
        worker = threading.Thread(target=self.work, name="server")
        worker.start()
        self.icon.run()
        self.runner.stop("quit")  # should the window have been closed by something else
        worker.join()
        self.log.close()
        if self._wanted_again:
            return [option for option in self.again or [] if option != "--quiet"]
        return self.again

    def _is_port_taken(self):
        if not launcher.is_running():
            return False
        if not _is_sortapix():
            say(PORT_TAKEN)
        elif not self.quiet:
            # It was started in a terminal.
            self.log.follow(_start(self.root, "main_web.py", "--open", stdin=subprocess.DEVNULL).stdout)
        return True

    def _work(self):
        if self._is_port_taken():
            return
        self._introduce()
        options = [] if self.quiet else ["--open-browser"]
        while True:
            ended = self.runner.run(*options)
            options = []
            if ended == "pause":
                self.users.send("stopped")
                self.users.finished.wait()
            elif ended == "failed":
                self.tell(STOPPING)
                if self._is_port_taken() or not ask(STOPPED.format(log=self.log.path), "Start again", "Quit"):
                    return
            else:
                self.again = {"restart": ["--quiet"], "updated": ["--updated"]}.get(ended)
                return
            self.tell(STARTING)

    def _introduce(self):
        if self.updated:
            result = launcher.read_json(self.root / launcher.UPDATES / "result.json")
            if isinstance(result, dict):
                self.notify("SortaPix was updated" if result.get("ok") else "The update did not work",
                            str(result.get("message")))
        elif not (self.root / INTRODUCED).exists():
            self.notify("SortaPix is running", "This is its icon. Click it to open SortaPix, or right-click it for more. "
                                               "Windows may hide it behind the arrow next to the clock.")
            with contextlib.suppress(OSError):
                (self.root / INTRODUCED).parent.mkdir(parents=True, exist_ok=True)
                (self.root / INTRODUCED).touch()


def _start_without_window(root, *options):
    """A new one of this program, which does not end with this one."""
    subprocess.Popen([_python("pythonw.exe"), str(root / "main_web.py"), "--tray", "--unseen", *options], cwd=root,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)


def _tell_the_first(name):
    """Have the one that runs already open the browser. Whether it will."""
    window, answer = user32.FindWindowW(name, None), ctypes.c_size_t()
    if not window:
        return False
    user32.AllowSetForegroundWindow(ANYONE)
    # Not posted, as it would be lost if that window is just being closed.
    NOT_IF_IT_HANGS = 0x2
    user32.SendMessageTimeoutW(window, FROM_SECOND_START, 0, 0, NOT_IF_IT_HANGS, 5000, ctypes.byref(answer))
    return bool(answer.value)


def quit_running(root, seconds=60):
    """End the icon of this copy and its server, for the installer. Whether
    none runs any more."""
    name, until = _name_for(root), time.monotonic() + seconds
    while True:
        ctypes.set_last_error(0)
        only_one = kernel32.CreateMutexW(None, False, f"Local\\{name}")
        runs = ctypes.get_last_error() == ALREADY_EXISTS
        kernel32.CloseHandle(only_one)
        if not runs or time.monotonic() > until:
            return not runs
        window = user32.FindWindowW(name, None)
        if window:
            user32.PostMessageW(window, WM_CLOSE, 0, 0)
        time.sleep(0.5)


def _become_the_only_one(name, quiet, seconds=20):
    """Something to close at the end, or None if another one runs already."""
    until = time.monotonic() + seconds
    while True:
        ctypes.set_last_error(0)
        only_one = kernel32.CreateMutexW(None, False, f"Local\\{name}")
        if ctypes.get_last_error() != ALREADY_EXISTS:
            return only_one
        kernel32.CloseHandle(only_one)
        if quiet or _tell_the_first(name):
            return None
        if time.monotonic() > until:
            say(STILL_ENDING)
            return None
        time.sleep(0.1)  # it is starting or ending just now


def main(arguments, root=launcher.ROOT):
    quiet, updated = "--quiet" in arguments, "--updated" in arguments
    if Path(sys.executable).stem.lower() != "pythonw" and "--unseen" not in arguments:
        _start_without_window(root, *(option for option in ("--quiet", "--updated") if option in arguments))
        print("SortaPix runs without a window. Its icon is next to the clock, maybe behind the arrow there.")
        return 0
    name = _name_for(root)
    only_one = _become_the_only_one(name, quiet)
    if only_one is None:
        return 0
    PER_MONITOR = -4
    user32.SetProcessDpiAwarenessContext(PER_MONITOR)  # or the menu would be blurred
    app = App(root, quiet=quiet or updated, updated=updated)
    sys.stdout = sys.stderr = _Printed(app.log)
    again = app.run()
    kernel32.CloseHandle(only_one)
    if again is not None:
        _start_without_window(root, *again)
    return 0
