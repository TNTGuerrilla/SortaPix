"""Which folders the library covers, and which of their subfolders.

A row in Folder is a folder someone added. It is listed, or was removed; a
removed one keeps its row, so that adding it again brings everything back. A
listed folder never holds another row, while a removed one may lie anywhere
else. FolderChoice holds the checkboxes that differ from the folder above.

Media.Excluded says for each photo whether these rules leave it out. It is
written together with them, so that pages do not have to work it out.
"""
import os
import re
import string
import time
from contextlib import contextmanager
from dataclasses import dataclass

from database import db

READY, AWAY, EMPTY = "ready", "away", "empty"
_CAPITALS = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


@dataclass(frozen=True)
class Folder:
    id: int
    path: str
    uploads: bool
    state: str  # READY, AWAY when it cannot be opened, EMPTY when its photos are suddenly gone
    last_scan: float | None


def clean(address):
    """An address someone typed or picked, in the one form that is stored.
    Raises ValueError for one that is not complete."""
    if not isinstance(address, (str, os.PathLike)):
        raise ValueError("an address must be text")
    path = os.fspath(address)
    if isinstance(address, str):
        path = path.strip()
        if len(path) > 1 and path[0] == path[-1] and path[0] in "\"'":
            path = path[1:-1].strip()
    if not path or "\0" in path:
        raise ValueError("the address is empty")
    path = os.path.expanduser(path)
    if os.name == "nt":
        path = path.replace("/", "\\")
        if re.fullmatch("[A-Za-z]:", path):
            path += "\\"
        network = re.match(r"\\\\[^\\?.][^\\]*\\[^\\]", path)
        if not network and not re.match(r"[A-Za-z]:\\", path):
            raise ValueError(f"not a complete address: {address}")
    elif not path.startswith("/"):
        raise ValueError(f"not a complete address: {address}")
    path = db.full_path(path)
    if os.path.dirname(path) == path and not path.startswith("\\\\"):
        return path  # a whole drive
    return path.rstrip(os.sep)


def key(path):
    """What two spellings of one place have in common. Has to agree with how
    the database compares, which knows no capitals beyond A to Z."""
    path = os.fspath(path)
    return path.replace("/", "\\").translate(_CAPITALS) if os.name == "nt" else path


def and_above(place):
    """The key of a place, then of every folder around it, from the inside out."""
    while True:
        yield place
        above = os.path.dirname(place)
        if above.startswith("\\\\"):
            above = above.rstrip("\\")  # the top of a network address
        if above == place or not above:
            return
        place = above


def under(folder, column="Path"):
    """(sql, values) for everything inside a folder. A range, so that it can
    use the index, and no character in a name has a meaning of its own."""
    start = os.fspath(folder)
    if not start.endswith(os.sep):
        start += os.sep
    return f"({column} > ? AND {column} < ?)", (start, start[:-1] + chr(ord(os.sep) + 1))


class Rules:
    """Which places are in the library, as of when it was read."""

    def __init__(self, folders, choices):
        """folders: {path: listed}, choices: {path: included}"""
        self._listed = {key(path): listed for path, listed in folders.items()}
        self._choices = {key(path): included for path, included in choices.items()}

    def included(self, path):
        """Whether the photo or folder at path is in the library."""
        choice = None
        for place in and_above(key(path)):
            if choice is None:
                choice = self._choices.get(place)
            if place in self._listed:
                return self._listed[place] and choice is not False
        return False

    def owner(self, path):
        """The key of the innermost row around path, listed or removed."""
        return next((place for place in and_above(key(path)) if place in self._listed), None)

    def left_out_by(self, path):
        """(key of the folder that keeps a path out of the library, "removed"
        or "unticked"). For one that is not included."""
        owner = self.owner(path)
        if self._listed.get(owner):
            return next(place for place in and_above(key(path)) if self._choices.get(place) is False), "unticked"
        return owner, "removed"

    def any_included_under(self, folder):
        """Whether the folder, or anything below it, is in the library."""
        if self.included(folder):
            return True
        top = key(folder)
        return any(included and top in and_above(place) and self.included(place)
                   for places in (self._choices, self._listed) for place, included in places.items())


@contextmanager
def _changing():
    conn = db._connect()
    try:
        # From here on, no photo can be stored under the old rules.
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    finally:
        conn.close()  # which undoes everything after an error


def _rows(conn):
    return conn.execute("SELECT ID, Path, Listed, Uploads FROM Folder").fetchall()


def _rules(conn):
    return Rules({path: bool(listed) for _id, path, listed, _uploads in _rows(conn)},
                 {path: bool(included) for path, included in conn.execute("SELECT Path, Included FROM FolderChoice")})


def rules(conn=None):
    if conn is not None:
        return _rules(conn)
    conn = db._connect()
    try:
        return _rules(conn)
    finally:
        conn.close()


def _forget_choices(conn, path):
    sql, values = under(path)
    conn.execute(f"DELETE FROM FolderChoice WHERE Path = ? OR {sql}", (path, *values))


def _set_choice(conn, path, included):
    _forget_choices(conn, path)
    if _rules(conn).included(path) != included:
        conn.execute("INSERT INTO FolderChoice (Path, Included) VALUES (?, ?)", (path, included))


def _apply(conn, top):
    """Write Media.Excluded for everything under `top`."""
    now = _rules(conn)
    sql, values = under(top)
    places = [row[0] for table in ("Folder", "FolderChoice")
              for row in conn.execute(f"SELECT Path FROM {table} WHERE {sql}", values)]
    # From the outside in: whatever is further in has the last word.
    for place in [top, *sorted(places, key=len)]:
        sql, values = under(place)
        excluded = not now.included(place)
        conn.execute(f"UPDATE Media SET Excluded = ? WHERE {sql} AND Excluded != ?", (excluded, *values, excluded))


def _take_over(conn, path):
    """Turn the rows inside `path` into choices, so that it can hold them.
    Returns whether one of them was for uploads."""
    before = _rules(conn)
    sql, values = under(path)
    inner = sorted(conn.execute(f"SELECT ID, Path, Listed, Uploads FROM Folder WHERE {sql}", values).fetchall(),
                   key=lambda row: len(row[1]))
    choices = [row[0] for row in conn.execute(f"SELECT Path FROM FolderChoice WHERE Path = ? OR {sql}",
                                              (path, *values))]
    for folder_id, place, listed, _uploads in inner:
        conn.execute("DELETE FROM Folder WHERE ID = ?", (folder_id,))
        if not listed:
            # Its photos were taken out of view, which only its own checkbox
            # should undo.
            conn.executemany("DELETE FROM FolderChoice WHERE Path = ?",
                             [(choice,) for choice in choices if before.owner(choice) == key(place)])
            conn.execute("INSERT INTO FolderChoice (Path, Included) VALUES (?, 0)", (place,))
    return [row[1] for row in inner if row[2]], any(row[3] for row in inner)


def add(address):
    """List a folder. Returns {"id", "path", "ticked"}, where ticked means that
    it lies in a folder that is listed already, and was ticked there."""
    path = clean(address)
    with _changing() as conn:
        rows = {key(row[1]): row for row in _rows(conn)}
        now = _rules(conn)
        around = rows.get(now.owner(path))
        if around and around[2]:
            if not now.included(path):
                _set_choice(conn, path, True)
                _apply(conn, path)
            return {"id": around[0], "path": around[1] if key(path) == key(around[1]) else path, "ticked": True}

        known = rows.get(key(path))
        choice = conn.execute("SELECT Included FROM FolderChoice WHERE Path = ?", (path,)).fetchone()
        if known is None and choice == (0,):
            # It was unticked in a folder that has been removed since.
            conn.executemany("DELETE FROM FolderChoice WHERE Path = ?", [
                (row[0],) for row in conn.execute("SELECT Path FROM FolderChoice").fetchall()
                if now.owner(row[0]) == now.owner(path) and key(path) in and_above(key(row[0]))])
        listed_inside, uploads = _take_over(conn, path)
        if known:
            folder_id, path = known[0], known[1]
            conn.execute("UPDATE Folder SET Listed = 1, State = ?, Uploads = MAX(Uploads, ?) WHERE ID = ?",
                         (READY, uploads, folder_id))
        else:
            folder_id = conn.execute("INSERT INTO Folder (Path, Uploads) VALUES (?, ?)", (path, uploads)).lastrowid
        for place in listed_inside:
            if conn.execute("SELECT 1 FROM FolderChoice WHERE Path = ?", (place,)).fetchone() is None \
                    and not _rules(conn).included(place):
                conn.execute("INSERT INTO FolderChoice (Path, Included) VALUES (?, 1)", (place,))
        _apply(conn, path)
        return {"id": folder_id, "path": path, "ticked": False}


def choose(path, included):
    """Tick or untick a folder. What is below it follows. Raises ValueError
    for a folder outside the listed ones."""
    path = clean(path)
    with _changing() as conn:
        now = _rules(conn)
        listed = {key(row[1]) for row in _rows(conn) if row[2]}
        if now.owner(path) not in listed:
            raise ValueError(f"not in a listed folder: {path}")
        _set_choice(conn, path, bool(included))
        _apply(conn, path)


def remove(folder_id):
    """Take a folder off the list. Its photos are no longer shown, and come
    back when it is added again."""
    with _changing() as conn:
        row = conn.execute("SELECT Path FROM Folder WHERE ID = ? AND Listed = 1", (folder_id,)).fetchone()
        if row is not None:
            conn.execute("UPDATE Folder SET Listed = 0 WHERE ID = ?", (folder_id,))
            _apply(conn, row[0])


def forget_removed():
    """Drop the folders that are off the list, with their checkboxes. For when
    nothing is stored about their photos any more."""
    with _changing() as conn:
        now = _rules(conn)
        removed = {key(row[1]): row[0] for row in _rows(conn) if not row[2]}
        for path in [row[0] for row in conn.execute("SELECT Path FROM FolderChoice")]:
            if now.owner(path) in removed:
                conn.execute("DELETE FROM FolderChoice WHERE Path = ?", (path,))
        conn.executemany("DELETE FROM Folder WHERE ID = ?", [(folder_id,) for folder_id in removed.values()])


def listed():
    """The listed folders, by address."""
    conn = db._connect()
    try:
        return [Folder(row[0], row[1], bool(row[2]), row[3], row[4]) for row in conn.execute(
            "SELECT ID, Path, Uploads, State, Last_Scan FROM Folder WHERE Listed = 1 ORDER BY Path COLLATE NOCASE")]
    finally:
        conn.close()


def known():
    """The address of every folder someone added, removed ones included."""
    conn = db._connect()
    try:
        return [row[0] for row in conn.execute("SELECT Path FROM Folder")]
    finally:
        conn.close()


def get(folder_id):
    """A listed folder by its number, or None."""
    return next((folder for folder in listed() if folder.id == folder_id), None)


def folder_for(path):
    """The listed folder that a place lies in, ticked or not, or None."""
    owner = rules().owner(path)
    return next((folder for folder in listed() if key(folder.path) == owner), None)


def set_state(folder_id, state):
    conn = db._connect()
    try:
        conn.execute("UPDATE Folder SET State = ? WHERE ID = ?", (state, folder_id))
        conn.commit()
    finally:
        conn.close()


def accept_empty(folder_id):
    """Believe that the photos of an empty folder are gone for good. They are
    taken out of view, and come back if they are ever found again."""
    with _changing() as conn:
        row = conn.execute("SELECT Path FROM Folder WHERE ID = ? AND State = ?", (folder_id, EMPTY)).fetchone()
        if row is not None:
            sql, values = under(row[0])
            conn.execute(f"UPDATE Media SET Missing_Since = ? WHERE {sql} AND Excluded = 0 AND Missing_Since IS NULL",
                         (time.time(), *values))
            conn.execute("UPDATE Folder SET State = ? WHERE ID = ?", (READY, folder_id))


def opens(path):
    """Whether a folder is there and can be read. Can take long when it is on
    a computer that does not answer."""
    try:
        with os.scandir(path):
            return True
    except OSError:
        return False


def connected(paths):
    """Those of the paths that lie in a folder that is connected, as far as is
    known. Does not look at the disk."""
    now, ready = rules(), {key(folder.path) for folder in listed() if folder.state == READY}
    return [path for path in paths if now.owner(path) in ready]


def on_network(path):
    """Whether a folder is on another computer."""
    if os.name == "nt":
        import ctypes

        drive = os.path.splitdrive(path)[0]
        return drive.startswith("\\\\") or ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == 4
    try:
        with open("/proc/mounts", encoding="utf-8", errors="surrogateescape") as file:
            return mounted_over_network(path, file.read())
    except OSError:
        return False


def mounted_over_network(path, mounts):
    """The same from Linux's list of what is mounted where."""
    around, kind = "", ""
    for line in mounts.splitlines():
        _source, place, its_kind = line.split(" ")[:3]
        place = re.sub(r"\\([0-7]{3})", lambda code: chr(int(code[1], 8)), place).rstrip("/")
        if len(place) >= len(around) and (path + "/").startswith(place + "/"):
            around, kind = place, its_kind
    return kind in ("nfs", "nfs4", "cifs", "smb3") or kind.startswith("fuse.")


def reachable():
    """(sql, values) for the photos in Media whose files can be opened now."""
    ranges = [under(folder.path, "Media.Path") for folder in listed() if folder.state == READY]
    if not ranges:
        return "0", ()
    return (f"(Media.Excluded = 0 AND Media.Missing_Since IS NULL AND ({' OR '.join(sql for sql, _ in ranges)}))",
            tuple(value for _, values in ranges for value in values))


def counts(paths):
    """{path: how many photos in it are in the library}"""
    conn = db._connect()
    try:
        found = {}
        for path in map(os.fspath, paths):
            sql, values = under(path)
            found[path] = conn.execute(
                f"SELECT COUNT(*) FROM Media WHERE {sql} AND Excluded = 0 AND Missing_Since IS NULL",
                values).fetchone()[0]
        return found
    finally:
        conn.close()
