"""Which browsers are on the computer that runs SortaPix.

Only a program that runs there can open one with a link from create(), so a
browser that used one is on that computer. Where a request comes from is no
proof: tunnels and reverse proxies arrive from localhost too. This replaces no
login, unless the owner chose a user who is signed in there by itself.
"""
import hashlib
import html
import json
import secrets
import threading
import time
import webbrowser

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

import launcher
from backend import auth, users

FILE = "./data/host-browsers.json"
COOKIE = "sortapix_host"
LINK_SECONDS = 15 * 60
BROWSER_SECONDS = 30 * 24 * 60 * 60
# Where a link may lead. Nowhere else, as anyone can change an address.
PAGES = ("/", "/albums", "/places", "/people", "/map", "/custom_tags", "/hidden", "/folders", "/settings")
# "browsers" are on this computer. "guests" opened a link that was printed here,
# and may set SortaPix up from another device. Each has links of its own.
LINKS = {"browsers": "links", "guests": "guest links"}
KINDS = (*LINKS, *LINKS.values())
# A printed link is sent around, and a chat program may look at it for a preview.
# So it is used up by this button only. After a click on another website, the
# browser also sends no strict cookie before something was pressed here.
BUTTON_PAGE = """<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>SortaPix - Setup</title></head>
<body style="font-family: sans-serif; max-width: 40em; margin: 4em auto; padding: 0 1em; line-height: 1.5;">
<h1>Set up SortaPix</h1>
<p>You choose the folders with your photos, and who may see them. Do this on the device that you hold now: the link works once.</p>
<form method="post" action="/open"><input type="hidden" name="key" value="{key}">
<button style="padding: 0.8em 1.6em; font-size: 1em;">Start</button></form>
</body>
</html>"""

router = APIRouter()
_lock = threading.Lock()


def _now():
    return time.time()


def _load():
    """For each kind of KINDS, {hash: until}. Read every time, because `--open`
    runs in a program of its own."""
    try:
        with open(FILE, encoding="utf-8") as file:
            state = json.load(file)
        return {kind: {key: until for key, until in state.get(kind, {}).items() if until > _now()} for kind in KINDS}
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as e:
        print(f"[HOST] Could not read {FILE}: {e}")
    return {kind: {} for kind in KINDS}


def _hash(token):
    # Only this is stored, so whoever reads a backup cannot use it.
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def create(kind="browsers"):
    """A link that makes the browser which opens it one of this kind."""
    token = secrets.token_urlsafe(32)
    with _lock:
        state = _load()
        state[LINKS[kind]][_hash(token)] = _now() + LINK_SECONDS
        users.save_private(FILE, state)
    return f"/open?key={token}"


def _use(token, before):
    """(the kind of browser this makes it, what its cookie should hold), or
    (None, None) for a link that changes nothing. before is what it holds now."""
    with _lock:
        state = _load()
        kind = next((kind for kind, links in LINKS.items() if state[links].pop(_hash(token), None)), None)
        if kind is None:
            return None, None
        if kind == "guests" and _hash(before) in state["browsers"]:
            kind = cookie = None  # it may do more already
        else:
            for browsers in LINKS:
                state[browsers].pop(_hash(before), None)
            cookie = secrets.token_urlsafe(32)
            state[kind][_hash(cookie)] = _now() + BROWSER_SECONDS
        users.save_private(FILE, state)
        return kind, cookie


def _is_one_of(kind, connection):
    cookie = connection.cookies.get(COOKIE)
    return bool(cookie) and _hash(cookie) in _load()[kind]


def is_host(connection):
    """Whether a request comes from a browser on this computer."""
    return _is_one_of("browsers", connection)


def is_invited(connection):
    """Whether a request comes from a browser that opened a printed link."""
    return _is_one_of("guests", connection)


class NotOnHost(Exception):
    """Someone on another device asked for something that only works here."""

    def __init__(self, message=None):
        super().__init__(message or "This only works on the computer that runs SortaPix, in the browser that SortaPix "
                                    f"opened there. To open it, {launcher.how_to('open')}")


def only_on_host(request: Request):
    """For routes that open a window on this computer."""
    if not is_host(request):
        raise NotOnHost


def refuse(_request, error):
    return JSONResponse({"error": str(error)}, status_code=403)


@router.get("/open")
def open_link(request: Request, key: str = "", next: str = "/"):
    if _hash(key) in _load()[LINKS["guests"]]:
        return HTMLResponse(BUTTON_PAGE.format(key=html.escape(key)), headers={"cache-control": "no-store"})
    return use_link(request, key, next)


@router.post("/open")
def use_link(request: Request, key: str = Form(""), next: str = Form("/")):
    response = RedirectResponse(next if next in PAGES else "/", status_code=303, headers={"cache-control": "no-store"})
    kind, cookie = _use(key, request.cookies.get(COOKIE, ""))
    if cookie is not None:
        response.set_cookie(COOKIE, cookie, max_age=BROWSER_SECONDS, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https")
        user = users.signed_in_here() if kind == "browsers" else None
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


def open_browser(page="/"):
    """Open SortaPix in this computer's browser, at one of PAGES."""
    address = f"http://localhost:{launcher.PORT}"
    try:
        opened = webbrowser.open(address + create() + (f"&next={page}" if page != "/" and page in PAGES else ""))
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
