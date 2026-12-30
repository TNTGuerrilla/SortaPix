"""Until SortaPix is set up, only the computer that runs it gets in.

Setting up means adding a folder, and then adding users or choosing to go on
without a login. Whoever came first could otherwise do that for the owner, or
look at the photos before there is a login.
"""
import os
import socket
import threading

from starlette.requests import HTTPConnection
from starlette.responses import HTMLResponse, JSONResponse

import launcher
from backend import auth, host_link, users
from database import folders

# There from the first look at the setup until it is done, so that a restart
# between its steps opens nothing.
FILE = "./data/setup-unfinished"

WAIT = "SortaPix is not set up yet. Finish the setup on the computer it runs on."
WAITING_PAGE = """<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>SortaPix - Not set up yet</title></head>
<body style="font-family: sans-serif; max-width: 40em; margin: 4em auto; padding: 0 1em; line-height: 1.5;">
<h1>SortaPix is not set up yet</h1>
<p>Finish the setup on the computer it runs on, in the browser window that SortaPix opened there.</p>
<p>Is that window gone? {again}</p>
</body>
</html>"""

AGAIN_IN_TERMINAL = """In the SortaPix folder on that computer, run <code>python main_web.py --open</code>.
If that computer has no screen, run <code>python main_web.py --link</code>, and open the link it shows on this device."""


def _waiting_page():
    again = f"On that computer, {launcher.how_to('open')}." if launcher.with_icon else AGAIN_IN_TERMINAL
    return WAITING_PAGE.format(again=again)


_finished = False
_lock = threading.RLock()


def finished():
    """Whether the setup is done. Once it is, it stays so."""
    global _finished
    if _finished:
        return True
    with _lock:
        # A folder that was taken off the list counts: someone did set this up.
        if (users.is_on() or not os.path.exists(FILE)) and folders.known():
            finish()
            _finished = True
        return _finished


def finish():
    def remove():
        try:
            os.remove(FILE)
        except FileNotFoundError:
            pass

    with _lock:
        users.once_free(remove)


def _begin():
    with _lock:
        # Asked again, as another request may have finished it meanwhile.
        if not finished() and not os.path.exists(FILE):
            os.makedirs(os.path.dirname(FILE), exist_ok=True)
            open(FILE, "w").close()


def may_set_up(connection):
    """Whether this browser may do what the setup needs before there is a login:
    it is on this computer, or opened a link that was printed here."""
    return host_link.is_host(connection) or (host_link.is_invited(connection) and not finished())


class SetUpFirst:
    """ASGI middleware, because @app.middleware does not see WebSockets."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (scope["type"] not in ("http", "websocket") or scope["path"] in auth.OPEN_PATHS
                or launcher.trying or finished() or users.is_on()):
            return await self.app(scope, receive, send)
        connection = HTTPConnection(scope)
        if may_set_up(connection):
            _begin()
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        headers = {"cache-control": "no-store"}
        if scope["method"] == "GET" and "text/html" in connection.headers.get("accept", ""):
            response = HTMLResponse(_waiting_page(), status_code=403, headers=headers)
        else:
            response = JSONResponse({"error": WAIT}, status_code=403, headers=headers)
        await response(scope, receive, send)


def _own_address():
    """The address of this computer in its network."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))  # sends nothing
            return probe.getsockname()[0]
    except OSError:
        return socket.gethostname()


def link_from_terminal():
    """What `python main_web.py --link` does."""
    if not launcher.is_running():
        print("SortaPix is not running. To start it, run: python main_web.py")
        return
    address = f"http://{_own_address()}:{launcher.PORT}"
    if finished() or users.is_on():
        print(f"SortaPix is set up already. Open {address} in a browser.")
        return
    print(f"To set up SortaPix, open this on another device in your network:\n\n    {address}{host_link.create('guests')}\n\n"
          f"The link works once, for {host_link.LINK_SECONDS // 60} minutes. Keep it to yourself.")
