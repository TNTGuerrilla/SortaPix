"""Who may use the library, and which devices are signed in.

Without users there is no login. Everyone who signs in can do the same, except
for deleting files. What can lock someone out or let someone in is only done on
the computer that runs SortaPix, see backend/users_terminal.py.
"""
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass

import launcher

FILE = "./data/auth.json"

MAX_NAME = 50
MIN_PASSWORD, MAX_PASSWORD = 8, 1024
SCRYPT_COST = {"n": 2 ** 15, "r": 8, "p": 3}
SCRYPT_MEMORY = 128 * 1024 * 1024

# Behind the letter of someone without a picture. The letter is dark.
COLOR_NAMES = {"#19CFFF": "Blue", "#7ED957": "Green", "#FFB74D": "Orange", "#FF8A80": "Red", "#CE93D8": "Purple",
               "#9FA8DA": "Lavender", "#4DD0B1": "Teal", "#F48FB1": "Pink", "#FFD54F": "Yellow", "#BCAAA4": "Brown"}
COLORS = tuple(COLOR_NAMES)

REMEMBERED_SECONDS = 30 * 24 * 60 * 60
SHORT_SECONDS = 8 * 60 * 60
# How long to wait for another program that is changing the file.
PATIENCE_SEC = 10

_lock = threading.RLock()
_cached = None  # (stamp of the file, state)


class Problem(Exception):
    """Something that cannot be done, in words for the person who asked."""


@dataclass(frozen=True)
class User:
    id: int
    name: str
    may_delete: bool
    color: str


def _now():
    return time.time()


# The file

def _open_private(path):
    """A new file that only the account running SortaPix can read. On Windows
    the permissions of the folder decide instead."""
    try:
        os.remove(path)  # an existing file would keep its own permissions
    except FileNotFoundError:
        pass
    handle = _open_new(path)
    _leave_to_owner(handle, path)
    return handle


def _leave_to_owner(handle, path):
    """With sudo, a file made here would be root's, and SortaPix itself could not
    read it any more. It goes to whoever has the folder. Only for a file that was
    just made: one that was there could be a link to any file of root's."""
    if os.name != "nt" and os.geteuid() == 0:
        folder = os.stat(os.path.dirname(path))
        os.fchown(handle.fileno(), folder.st_uid, folder.st_gid)


def _open_new(path):
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8")


def _open_lock(path):
    try:
        with _open_new(path) as handle:
            _leave_to_owner(handle, path)
    except FileExistsError:
        pass
    return open(path, "r+b")


def save_private(path, value):
    """Store JSON that only the account running SortaPix can read. The file is
    always complete, whoever reads it meanwhile."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = f"{path}.tmp"
    with _open_private(temporary) as handle:
        json.dump(value, handle, indent=4)
        # Or a power cut could leave the new name with nothing in it.
        handle.flush()
        os.fsync(handle.fileno())
    put_in_place(temporary, path)


def put_in_place(temporary, path):
    """Replace a file by a complete new one."""
    once_free(lambda: os.replace(temporary, path))


def once_free(change):
    """Change a file that another program may be reading for a moment."""
    for attempt in range(10):
        try:
            change()
            break
        except PermissionError:  # Windows, while another program reads it
            if attempt == 9:
                raise
            time.sleep(0.05)


def _new_state():
    return {"on": False, "sign_in_here": None, "users": [], "sessions": {}}


def _is_state(state):
    try:
        return (type(state["on"]) is bool and type(state["sign_in_here"]) in (int, type(None))
                and all(type(user["id"]) is int and type(user["name"]) is str
                        and type(user["may_delete"]) is bool and type(user["removed"]) is bool
                        and len(bytes.fromhex(user["hash"])) == 64 and len(bytes.fromhex(user["salt"])) >= 16
                        and all(type(user[key]) is int for key in ("n", "r", "p")) for user in state["users"])
                and all(type(session["user"]) is int and type(session["until"]) in (int, float)
                        and type(session["automatic"]) is bool for session in state["sessions"].values()))
    except (TypeError, KeyError, ValueError, AttributeError):
        return False


def _load():
    """What is stored, or None for a file that cannot be read. Nobody can sign
    in then, so damage never opens the library."""
    global _cached
    with _lock:
        for _ in range(20 if os.name == "nt" else 0):
            try:
                open(FILE, "rb").close()
                break
            except PermissionError:
                time.sleep(0.01)  # another program is just replacing it
            except OSError:
                break
        try:
            info = os.stat(FILE)
            # Looked at every time, because --users is a program of its own.
            stamp = (FILE, info.st_mtime_ns, info.st_size, info.st_ino)
            if _cached and _cached[0] == stamp:
                return _cached[1]
            with open(FILE, encoding="utf-8") as handle:
                state = json.load(handle)
        except FileNotFoundError:
            return _new_state()
        except (OSError, ValueError, RecursionError):
            return None
        if not _is_state(state):
            return None
        _cached = (stamp, state)
        return state


def forget_cached():
    """Read the file again next time, as after a restart."""
    global _cached
    with _lock:
        _cached = None


@contextmanager
def _alone():
    """Keep other threads and programs from changing the file meanwhile."""
    with _lock:
        os.makedirs(os.path.dirname(FILE), exist_ok=True)
        with _open_lock(f"{FILE}.lock") as handle:
            until = time.monotonic() + PATIENCE_SEC
            while not _hold(handle):
                if time.monotonic() > until:
                    raise Problem("Another program is changing the users. Please try again.")
                time.sleep(0.02)
            try:
                yield
            finally:
                _let_go(handle)


if os.name == "nt":
    import msvcrt

    def _hold(handle):
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _let_go(handle):
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _hold(handle):
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _let_go(handle):
        fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def _changing():
    """The state, to be changed and then saved. An error saves nothing."""
    with _alone():
        forget_cached()
        state = _load()
        if state is None:
            raise Problem("The file with the users cannot be read. On the computer that runs SortaPix, "
                          f"{launcher.how_to('users')}")
        state = json.loads(json.dumps(state))  # others may be reading this one
        yield state
        state["sessions"] = {key: session for key, session in state["sessions"].items() if session["until"] > _now()}
        save_private(FILE, state)
        forget_cached()


def is_on():
    state = _load()
    return state is None or state["on"]


def is_damaged():
    return _load() is None


def start_over():
    """Set a file that cannot be read aside. There are no users then."""
    with _alone():
        if not is_damaged():
            return
        aside, number = f"{FILE}.damaged", 2
        while os.path.exists(aside):
            aside, number = f"{FILE}.damaged-{number}", number + 1
        os.rename(FILE, aside)
        forget_cached()


# Users

def _user(entry):
    # The numbers are random, so they are as good as a die for the first color.
    color = entry.get("color")
    return User(entry["id"], entry["name"], entry["may_delete"],
                color if color in COLORS else COLORS[entry["id"] % len(COLORS)])


def _listed(removed):
    state = _load()
    return [_user(entry) for entry in state["users"] if entry["removed"] == removed] if state else []


def everyone():
    return _listed(removed=False)


def removed():
    return _listed(removed=True)


def name_key(name):
    """What makes two names the same one."""
    return unicodedata.normalize("NFKC", name).casefold().strip()


def same_name(one, other):
    return name_key(one) == name_key(other)


def _named(state, name):
    return next((entry for entry in state["users"] if not entry["removed"] and same_name(entry["name"], name)), None)


def _numbered(state, user_id, removed=False):
    for entry in state["users"]:
        if entry["id"] == user_id and entry["removed"] == removed:
            return entry
    raise Problem("There is no such user.")


def _free_name(state, name):
    name = name.strip()
    if not name:
        raise Problem("Type a name.")
    if len(name) > MAX_NAME:
        raise Problem(f"Use a name of at most {MAX_NAME} characters.")
    if not name.isprintable():
        raise Problem("This name has characters that cannot be shown.")
    if _named(state, name):
        raise Problem(f"There is already a user named {_named(state, name)['name']}.")
    return name


def password_problem(password, repeat):
    """What is wrong with a new password, or None."""
    if len(password.strip()) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    if len(password) > MAX_PASSWORD:
        return f"Use at most {MAX_PASSWORD} characters."
    if password != repeat:
        return "The two passwords are not the same."
    return None


def _hash(password, salt, cost):
    text = unicodedata.normalize("NFKC", password).encode("utf-8", "surrogatepass")
    return hashlib.scrypt(text, salt=salt, maxmem=SCRYPT_MEMORY, **cost)


def _hashed(password):
    problem = password_problem(password, password)
    if problem:
        raise Problem(problem)
    salt = secrets.token_bytes(16)
    return {"salt": salt.hex(), "hash": _hash(password, salt, SCRYPT_COST).hex(), **SCRYPT_COST}


def add(name, password):
    """A new user, who may not delete files. The first one turns the login on."""
    hashed = _hashed(password)  # slow, so before anyone has to wait for it
    with _changing() as state:
        entry = {"id": 0, "name": _free_name(state, name), "may_delete": False, "removed": False, **hashed}
        # Random, so that a number never means someone else later: photos stay
        # hidden for a number even when this file is lost.
        taken = {other["id"] for other in state["users"]}
        while entry["id"] <= 1000 or entry["id"] in taken:
            entry["id"] = secrets.randbits(48)
        state["on"] = state["on"] or not state["users"]
        state["users"].append(entry)
    return _user(entry)


def add_checked(name, password, repeat):
    """A new user, from a form with the password typed twice."""
    problem = password_problem(password, repeat) if name.strip() else None
    if problem:
        raise Problem(problem)
    return add(name, password)


def check(name, password):
    """The user with this name and password, or None."""
    state = _load()
    if not state or len(password) > MAX_PASSWORD:
        return None
    entry = _named(state, name)
    # For an unknown name too, or the time would tell which names there are.
    known = entry or {"salt": "00" * 16, "hash": "00" * 64, **SCRYPT_COST}
    try:
        given = _hash(password, bytes.fromhex(known["salt"]), {key: known[key] for key in ("n", "r", "p")})
    except ValueError:  # a cost that scrypt refuses
        return None
    return _user(entry) if hmac.compare_digest(given, bytes.fromhex(known["hash"])) and entry else None


def _sign_out(state, unwanted):
    state["sessions"] = {key: session for key, session in state["sessions"].items() if not unwanted(key, session)}


def set_password(user_id, password, keep_token=None):
    """Give a user a new password, and sign out their devices except the one
    with keep_token."""
    hashed, kept = _hashed(password), _fingerprint(keep_token or "")
    with _changing() as state:
        _numbered(state, user_id).update(hashed)
        _sign_out(state, lambda key, session: session["user"] == user_id and key != kept)


def remove(user_id):
    """Take a user out. Their entry stays, so that bring_back can undo it."""
    with _changing() as state:
        entry = _numbered(state, user_id)
        if sum(not other["removed"] for other in state["users"]) == 1:
            raise Problem(f"{entry['name']} is the only user. To use SortaPix without a login, turn the login off.")
        entry["removed"] = True
        if state["sign_in_here"] == user_id:
            state["sign_in_here"] = None
        _sign_out(state, lambda _key, session: session["user"] == user_id)


def bring_back(user_id, name=None):
    with _changing() as state:
        entry = _numbered(state, user_id, removed=True)
        entry["name"] = _free_name(state, name or entry["name"])
        entry["removed"] = False
        # They are the newest one now.
        state["users"].remove(entry)
        state["users"].append(entry)


def allow_deleting(user_id, allowed):
    with _changing() as state:
        _numbered(state, user_id)["may_delete"] = bool(allowed)


def set_color(user_id, color):
    if color not in COLORS:
        raise Problem("Choose one of the colors.")
    with _changing() as state:
        _numbered(state, user_id)["color"] = color


def turn(on):
    """Turn the login on or off. The users stay either way."""
    with _changing() as state:
        if on and all(entry["removed"] for entry in state["users"]):
            raise Problem("Add a user first.")
        state["on"] = bool(on)
        if not on:
            state["sessions"] = {}


def sign_in_here(user_id):
    """Who is signed in when SortaPix opens the browser on its own computer.
    None for nobody."""
    with _changing() as state:
        if user_id is not None:
            _numbered(state, user_id)
        state["sign_in_here"] = user_id
        _sign_out(state, lambda _key, session: session["automatic"] and session["user"] != user_id)


def signed_in_here():
    state = _load()
    if not state or state["sign_in_here"] is None:
        return None
    return next((user for user in everyone() if user.id == state["sign_in_here"]), None)


# Sessions

def _fingerprint(token):
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def start_session(user_id, remember, automatic=False):
    """Sign a device in. Returns what its cookie holds, and for how many
    seconds that works."""
    token, seconds = secrets.token_urlsafe(32), REMEMBERED_SECONDS if remember else SHORT_SECONDS
    with _changing() as state:
        _numbered(state, user_id)
        state["sessions"][_fingerprint(token)] = {"user": user_id, "until": _now() + seconds, "automatic": automatic}
    return token, seconds


def end_session(token):
    with _changing() as state:
        state["sessions"].pop(_fingerprint(token), None)


def user_of(token):
    """The user who signed in with this token, or None."""
    state = _load()
    session = state["sessions"].get(_fingerprint(token)) if state and token else None
    if session is None or session["until"] <= _now():
        return None
    return next((_user(entry) for entry in state["users"] if entry["id"] == session["user"] and not entry["removed"]), None)
