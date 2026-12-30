"""What the icon next to the clock asks for, see tray.py. Its lines come through
a pipe that only the program that started this server has, so whoever sent them
is at this computer."""
from backend import first_start, host_link, scanner, updates, users

# The server's event loop, once it runs.
loop = None


def _open(page):
    # Without a login, every other page would only say that the setup comes first.
    host_link.open_browser(page if first_start.finished() or users.is_on() else "/")


def _scan():
    if first_start.finished():
        loop.call_soon_threadsafe(scanner.request_scan)
    else:
        _open("/")


def _update():
    updates.begin()
    _open("/settings")  # which shows how far it is, or why it cannot be done


def obey(line):
    word, _, page = line.partition(" ")
    try:
        if word == "open":
            _open(page)
        elif word == "scan":
            _scan()
        elif word == "update":
            _update()
    except Exception as e:
        print(f"[ICON] {line!r} did not work: {type(e).__name__}: {e}")
