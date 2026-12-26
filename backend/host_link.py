"""Which browsers are on the computer that runs SortaPix.

Only a program that runs there can open one with a link from create(), so a
browser that used one is on that computer. Where a request comes from is no
proof: tunnels and reverse proxies arrive from localhost too. This replaces no
login, unless the owner chose a user who is signed in there by itself.
"""
import hashlib
import json
import secrets
import threading
import time
import webbrowser

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

import launcher
from backend import auth, users

FILE = "./data/host-browsers.json"
COOKIE = "sortapix_host"
LINK_SECONDS = 15 * 60
BROWSER_SECONDS = 30 * 24 * 60 * 60

router = APIRouter()
_lock = threading.Lock()


def _now():
    return time.time()


def _load():
    """{"links": {hash: until}, "browsers": {hash: until}}. Read every time,
    because `--open` runs in a program of its own."""
    try:
        with open(FILE, encoding="utf-8") as file:
            state = json.load(file)
        return {kind: {key: until for key, until in state[kind].items() if until > _now()}
                for kind in ("links", "browsers")}
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as e:
        print(f"[HOST] Could not read {FILE}: {e}")
    return {"links": {}, "browsers": {}}


def _hash(token):
    # Only this is stored, so whoever reads a backup cannot use it.
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def create():
    """A link that makes the browser which opens it count as being here."""
    token = secrets.token_urlsafe(32)
    with _lock:
        state = _load()
        state["links"][_hash(token)] = _now() + LINK_SECONDS
        users.save_private(FILE, state)
    return f"/open?key={token}"


def _use(token, before):
    """What the browser's cookie should hold, or None for a link that does not
    work. before is what it holds now."""
    with _lock:
        state = _load()
        if state["links"].pop(_hash(token), None) is None:
            return None
        state["browsers"].pop(_hash(before), None)
        cookie = secrets.token_urlsafe(32)
        state["browsers"][_hash(cookie)] = _now() + BROWSER_SECONDS
        users.save_private(FILE, state)
        return cookie


def is_host(connection):
    """Whether a request comes from a browser on this computer."""
    cookie = connection.cookies.get(COOKIE)
    return bool(cookie) and _hash(cookie) in _load()["browsers"]


class NotOnHost(Exception):
    """Someone on another device asked for something that only works here."""

    def __init__(self, message="This only works on the computer that runs SortaPix, in the browser that SortaPix "
                               "opened there. To open it, run: python main_web.py --open"):
        super().__init__(message)


def only_on_host(request: Request):
    """For routes that open a window on this computer."""
    if not is_host(request):
        raise NotOnHost


def refuse(_request, error):
    return JSONResponse({"error": str(error)}, status_code=403)


@router.get("/open")
def open_link(request: Request, key: str = ""):
    response = RedirectResponse("/", status_code=303, headers={"cache-control": "no-store"})
    cookie = _use(key, request.cookies.get(COOKIE, ""))
    if cookie is not None:
        response.set_cookie(COOKIE, cookie, max_age=BROWSER_SECONDS, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https")
        user = users.signed_in_here()
        if user is not None and not auth.allows(request):
            auth.sign_in(response, request, user.id, remember=True, automatic=True)
    return response


def pick(kind):
    """Let whoever sits at this computer pick a "file" or "folder" in a window.
    Returns "" when they cancel."""
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    try:
        root.withdraw()
        root.attributes('-topmost', True)
        return (filedialog.askopenfilename() if kind == "file" else filedialog.askdirectory()) or ""
    finally:
        root.destroy()


def open_browser():
    """Open SortaPix in this computer's browser."""
    address = f"http://localhost:{launcher.PORT}"
    try:
        opened = webbrowser.open(address + create())
    except Exception as e:
        print(f"[HOST] {e}")
        opened = False
    if not opened:
        print(f"Open {address} in a browser.")


def open_from_terminal():
    """What `python main_web.py --open` does."""
    if not launcher.is_running():
        print("SortaPix is not running. To start it, run: python main_web.py")
    elif not launcher.has_screen():
        print(f"This computer has no screen that you can see. On another device, open its address with :{launcher.PORT} "
              "at the end.")
    else:
        open_browser()
