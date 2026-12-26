"""The optional login: one shared password in front of the whole app.

It is off until a password is set. Whoever can open files on the computer that
runs SortaPix is its owner, so setting the first password, or replacing a
forgotten one, takes a code that is only written there. Where a request comes
from is no proof: tunnels and reverse proxies arrive from localhost too.
"""
import getpass
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import threading
import time
import unicodedata
from datetime import datetime
from urllib.parse import quote

from starlette.datastructures import MutableHeaders
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse, RedirectResponse

AUTH_FILE = "./data/auth.json"
RESET_FILE = "./data/password-reset-code.txt"

COOKIE = "sortapix_session"
SESSION_SECONDS = 30 * 24 * 60 * 60
MIN_PASSWORD, MAX_PASSWORD = 8, 1024
SCRYPT_COST = {"n": 2 ** 15, "r": 8, "p": 3}
SCRYPT_MEMORY = 128 * 1024 * 1024

FREE_ATTEMPTS = 5
FIRST_DELAY, LONGEST_DELAY = 30, 60 * 60
FORGET_ATTEMPTS_AFTER = 24 * 60 * 60

CODE_CHARACTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no I, O, 0 or 1
CODE_SECONDS = 15 * 60
CODE_ATTEMPTS = 5

# What a visitor who is not signed in may open. Compared exactly.
OPEN_PATHS = {"/login", "/login/code", "/login/reset", "/static/style.css", "/static/favicon.ico"}
MAX_FORM_BYTES = 20_000

_lock = threading.RLock()
_cached = None  # (stamp of the file, state)
_code = None  # {"text", "expires", "attempts"}


def _now():
    return time.time()


def _open_private(path):
    """A new file that only the account running SortaPix can read. On Windows
    the permissions of the folder decide instead."""
    try:
        os.remove(path)  # an existing file would keep its own permissions
    except FileNotFoundError:
        pass
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8")


# Password and sessions

def _hash(password, salt, cost):
    text = unicodedata.normalize("NFKC", password).encode("utf-8", "surrogatepass")
    return hashlib.scrypt(text, salt=salt, maxmem=SCRYPT_MEMORY, **cost)


def _new_state(password):
    salt = secrets.token_bytes(16)
    return {"salt": salt.hex(), "hash": _hash(password, salt, SCRYPT_COST).hex(), **SCRYPT_COST, "sessions": {}}


def _is_state(state):
    try:
        return (len(bytes.fromhex(state["hash"])) == 64 and len(bytes.fromhex(state["salt"])) >= 16
                and all(type(state[key]) is int for key in ("n", "r", "p"))
                and all(isinstance(expires, (int, float)) for expires in state["sessions"].values()))
    except (TypeError, KeyError, ValueError, AttributeError):
        return False


def _load():
    """The saved login, or None while it is off. A file that cannot be read
    gives a login nobody can pass, so damage never opens the library."""
    global _cached
    with _lock:
        try:
            info = os.stat(AUTH_FILE)
            # Looked at every time, because --reset-password runs in a program
            # of its own.
            stamp = (AUTH_FILE, info.st_mtime_ns, info.st_size)
            if _cached and _cached[0] == stamp:
                return _cached[1]
            with open(AUTH_FILE, encoding="utf-8") as handle:
                state = json.load(handle)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RecursionError):
            return {"sessions": {}}
        if not _is_state(state):
            return {"sessions": {}}
        _cached = (stamp, state)
        return state


def save_private(path, value):
    """Store JSON that only the account running SortaPix can read. The file is
    always complete, whoever reads it meanwhile."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = f"{path}.tmp"
    with _open_private(temporary) as handle:
        json.dump(value, handle, indent=4)
    for attempt in range(10):
        try:
            os.replace(temporary, path)
            break
        except PermissionError:  # Windows, while another program reads it
            if attempt == 9:
                raise
            time.sleep(0.05)


def _save(state):
    global _cached
    with _lock:
        save_private(AUTH_FILE, state)
        _cached = None


def is_on():
    return _load() is not None


def password_problem(password, repeat):
    """What is wrong with a new password, or None."""
    if len(password.strip()) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    if len(password) > MAX_PASSWORD:
        return f"Use at most {MAX_PASSWORD} characters."
    if password != repeat:
        return "The two passwords are not the same."
    return None


def set_password(password):
    """Turn the login on with this password, and sign out every device."""
    _save(_new_state(password))


def is_password(password):
    state = _load()
    if not state or "hash" not in state or len(password) > MAX_PASSWORD:
        return False
    try:
        given = _hash(password, bytes.fromhex(state["salt"]), {key: state[key] for key in ("n", "r", "p")})
    except ValueError:  # a cost that scrypt refuses
        return False
    return hmac.compare_digest(given, bytes.fromhex(state["hash"]))


def turn_off():
    with _lock:
        if os.path.exists(AUTH_FILE):
            os.remove(AUTH_FILE)


def _fingerprint(token):
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def _change_sessions(change):
    with _lock:
        state = _load()
        if not state or "hash" not in state:
            return
        sessions = {key: expires for key, expires in state["sessions"].items() if expires > _now()}
        change(sessions)
        _save({**state, "sessions": sessions})


def start_session():
    """Sign a device in and return what its cookie holds."""
    token = secrets.token_urlsafe(32)
    _change_sessions(lambda sessions: sessions.update({_fingerprint(token): _now() + SESSION_SECONDS}))
    return token


def end_session(token):
    _change_sessions(lambda sessions: sessions.pop(_fingerprint(token), None))


def allows(connection):
    """Whether this request or live-update connection may see the library."""
    state = _load()
    if state is None:
        return True
    token = connection.cookies.get(COOKIE)
    return bool(token) and state["sessions"].get(_fingerprint(token), 0) > _now()


# Guessing

class Attempts:
    """Slows down whoever keeps guessing, without locking out other devices."""

    def __init__(self):
        self._lock = threading.Lock()
        self._seen = {}  # visitor -> (attempts, blocked until, last attempt)

    @staticmethod
    def _visitor(address):
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return address
        # One IPv6 connection has a whole /64 of addresses to choose from.
        return str(ipaddress.ip_network((ip, 64), strict=False)) if ip.version == 6 else address

    def begin(self, address):
        """Seconds to wait first, or 0 when this attempt may go ahead. It is
        counted before the answer is known, so many at once do not slip by."""
        visitor = self._visitor(address)
        with self._lock:
            now = _now()
            self._seen = {key: seen for key, seen in self._seen.items() if now - seen[2] < FORGET_ATTEMPTS_AFTER}
            count, blocked_until, _ = self._seen.get(visitor, (0, 0, 0))
            if now < blocked_until:
                return math.ceil(blocked_until - now)
            count += 1
            if count >= FREE_ATTEMPTS:
                blocked_until = now + min(LONGEST_DELAY, FIRST_DELAY * 2 ** min(count - FREE_ATTEMPTS, 20))
            self._seen[visitor] = (count, blocked_until, now)
            return 0

    def succeeded(self, address):
        with self._lock:
            self._seen.pop(self._visitor(address), None)

    def clear(self):
        with self._lock:
            self._seen.clear()


attempts = Attempts()


# The code that proves someone can open files on this computer

def create_code():
    """Write a code to RESET_FILE and print it. One that still works is kept,
    so nobody can keep replacing the code the owner is typing."""
    global _code
    with _lock:
        if _code is None or _now() >= _code["expires"]:
            text = "".join(secrets.choice(CODE_CHARACTERS) for _ in range(8))
            _code = {"text": text, "expires": _now() + CODE_SECONDS, "attempts": 0}
            print(f"[LOGIN] Code for setting a new SortaPix password: {text} (valid for 15 minutes)")
        until = datetime.fromtimestamp(_code["expires"]).strftime("%H:%M")
        try:
            os.makedirs(os.path.dirname(RESET_FILE), exist_ok=True)
            with _open_private(RESET_FILE) as handle:
                handle.write(f"Code for setting a new SortaPix password: {_code['text']}\n\n"
                             f"It works until {until}. If you did not ask for it, you can ignore it:\n"
                             "nothing changes unless someone types this code.\n")
        except OSError as e:
            print(f"[LOGIN] Could not write {RESET_FILE}: {e}. Use the code printed above.")


def discard_code():
    global _code
    with _lock:
        _code = None
        try:
            os.remove(RESET_FILE)
        except FileNotFoundError:
            pass
        except OSError as e:
            print(f"[LOGIN] Could not delete {RESET_FILE}: {e}. Its code no longer works.")


def use_code(text):
    """Whether this is the current code, which then stops working."""
    given = re.sub(r"[\s-]", "", text).upper().encode("utf-8", "surrogatepass")
    with _lock:
        if _code is None:
            return False
        if _now() >= _code["expires"]:
            discard_code()
            return False
        _code["attempts"] += 1
        right = hmac.compare_digest(given, _code["text"].encode())
        if right or _code["attempts"] >= CODE_ATTEMPTS:
            discard_code()
        return right


def forget_everything():
    """Drop what is only kept in memory, as a restart does."""
    global _cached, _code
    with _lock:
        _cached = _code = None
    attempts.clear()


def reset_from_terminal():
    """What `python main_web.py --reset-password` does."""
    print("Choose a new SortaPix password. What you type is not shown.")
    try:
        while True:
            password = getpass.getpass("New password: ")
            problem = password_problem(password, password) or password_problem(
                password, getpass.getpass("Type it again: "))
            if problem is None:
                break
            print(problem)
    except (EOFError, KeyboardInterrupt):
        print("\nThe password was not changed.")
        return
    set_password(password)
    print("Done. The login is on, and every device has to sign in with the new password.")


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
        if scope["type"] == "websocket" or not is_on():
            return await self.app(scope, receive, send)

        async def send_privately(message):
            # Without this, Cloudflare and other shared caches keep photos and
            # hand them to visitors who are not signed in.
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).setdefault("cache-control", "private")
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
