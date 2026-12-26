"""The login in front of the whole app: who may pass, and how often someone may
guess. It is off until there is a user, see backend/users.py. Where a request
comes from is no proof: tunnels and reverse proxies arrive from localhost too.
"""
import ipaddress
import math
import re
import threading
import time
from urllib.parse import quote

from starlette.datastructures import MutableHeaders
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse, RedirectResponse

from backend import users
from database import viewer

COOKIE = "sortapix_session"

FREE_ATTEMPTS = 5
FIRST_DELAY, LONGEST_DELAY = 30, 60 * 60
FORGET_ATTEMPTS_AFTER = 24 * 60 * 60

# What a visitor who is not signed in may open. Compared exactly. The links to
# /open work once, and are only made on the computer that runs SortaPix.
OPEN_PATHS = {"/login", "/open", "/static/style.css", "/static/favicon.ico"}
MAX_FORM_BYTES = 20_000


def _now():
    return time.time()


def user_of(connection):
    """The user behind this request or live-update connection. None for nobody,
    and while the login is off."""
    return users.user_of(connection.cookies.get(COOKIE)) if users.is_on() else None


def allows(connection):
    """Whether this request or live-update connection may see the library."""
    return not users.is_on() or user_of(connection) is not None


def viewer_of(connection):
    """For whom this connection looks at the library, see database/viewer.py."""
    user = user_of(connection)
    return user.id if user is not None else None


def sign_in(response, request, user_id, remember, automatic=False):
    """Make the browser that gets this response signed in."""
    token, seconds = users.start_session(user_id, remember, automatic)
    response.set_cookie(COOKIE, token, max_age=seconds, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https")


# Guessing

class Attempts:
    """Slows down whoever keeps guessing, without locking out other devices."""

    def __init__(self):
        self._lock = threading.Lock()
        self._seen = {}  # visitor -> ({name: attempts}, blocked until, last attempt)

    @staticmethod
    def _visitor(address):
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return address
        # One IPv6 connection has a whole /64 of addresses to choose from.
        return str(ipaddress.ip_network((ip, 64), strict=False)) if ip.version == 6 else address

    def begin(self, address, name=""):
        """Seconds to wait first, or 0 when this attempt may go ahead. It is
        counted before the answer is known, so many at once do not slip by."""
        visitor, name = self._visitor(address), users.name_key(name)[:users.MAX_NAME + 1]
        with self._lock:
            now = _now()
            self._seen = {key: seen for key, seen in self._seen.items() if now - seen[2] < FORGET_ATTEMPTS_AFTER}
            counts, blocked_until, _ = self._seen.get(visitor, ({}, 0, 0))
            if now < blocked_until:
                return math.ceil(blocked_until - now)
            counts = {**counts, name: counts.get(name, 0) + 1}
            count = sum(counts.values())
            if count >= FREE_ATTEMPTS:
                blocked_until = now + min(LONGEST_DELAY, FIRST_DELAY * 2 ** min(count - FREE_ATTEMPTS, 20))
            self._seen[visitor] = (counts, blocked_until, now)
            return 0

    def succeeded(self, address, name=""):
        """Forget the attempts at this name. Those at others still count, or
        someone with a name of their own could guess theirs in between."""
        visitor, name = self._visitor(address), users.name_key(name)[:users.MAX_NAME + 1]
        with self._lock:
            counts, _blocked_until, last = self._seen.get(visitor, ({}, 0, 0))
            counts = {other: count for other, count in counts.items() if other != name}
            self._seen[visitor] = (counts, 0, last)
            if not counts:
                del self._seen[visitor]

    def clear(self):
        with self._lock:
            self._seen.clear()


attempts = Attempts()


def forget_everything():
    """Drop what is only kept in memory, as a restart does."""
    users.forget_cached()
    attempts.clear()


# In front of the app

def _page_address(scope):
    query = scope.get("query_string", b"")
    raw = scope.get("raw_path") or quote(scope["path"]).encode()
    return (raw + (b"?" + query if query else b"")).decode("latin-1")


def safe_target(address):
    """The address when it is a page of this app, or else the homepage."""
    return address if re.fullmatch(r"/(?![/\\])[\x21-\x5b\x5d-\x7e]*", address or "") else "/"


class LoginRequired:
    """ASGI middleware, because @app.middleware does not see WebSockets."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        connection = HTTPConnection(scope)
        is_open = scope["type"] == "http" and scope["path"] in OPEN_PATHS
        if not is_open and not allows(connection):
            return await self._refuse(connection, scope, receive, send)
        if is_open and scope["method"] == "POST":
            # Anyone can send these, and a form is read into memory whole.
            length = connection.headers.get("content-length", "")
            if not length.isdecimal() or int(length) > MAX_FORM_BYTES:
                status = 413 if length.isdecimal() else 411
                return await JSONResponse({"error": "This form is too large."}, status)(scope, receive, send)
        with viewer.seeing(viewer_of(connection)):
            await self._let_in(scope, receive, send)

    async def _let_in(self, scope, receive, send):
        if scope["type"] == "websocket" or not users.is_on():
            return await self.app(scope, receive, send)

        async def send_privately(message):
            # Without this, Cloudflare and other shared caches keep photos and
            # hand them to visitors who are not signed in.
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                kept = headers.get("cache-control")
                if kept is None or kept == "no-cache":
                    headers["cache-control"] = f"private, {kept}" if kept else "private"
            await send(message)

        await self.app(scope, receive, send_privately)

    @staticmethod
    async def _refuse(connection, scope, receive, send):
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        headers = {"cache-control": "no-store"}
        if scope["method"] == "GET" and "text/html" in connection.headers.get("accept", ""):
            target = quote(_page_address(scope), safe="")
            response = RedirectResponse(f"/login?next={target}", status_code=303, headers=headers)
        else:
            response = JSONResponse({"error": "Please sign in first."}, status_code=401, headers=headers)
        await response(scope, receive, send)
