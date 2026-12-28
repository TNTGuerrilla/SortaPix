"""Which folders the library covers, and which of their subfolders.

A row in Folder is a folder someone added. It is listed, or was removed; a
removed one keeps its row, so that adding it again brings everything back. A
listed folder never holds another row, while a removed one may lie anywhere
else. FolderChoice holds the checkboxes that differ from the folder above.

Media.Excluded says for each photo whether these rules leave it out. It is
written together with them, so that pages do not have to work it out.

Folder.Uploads marks the one folder that new uploads go to. It says where in
it: "" for the folder itself, or the way to a subfolder.
"""
import os
import re
import string
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass

from analyzer.media_frames import is_video_path
from database import db

READY, AWAY, EMPTY = "ready", "away", "empty"
TRASH = ".sortapix-trash"  # at the top of a listed folder, see backend/trash.py
_NOT_DELETED = "Media.ID NOT IN (SELECT Media_ID_FKey FROM Trash)"
PROGRAM = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CAPITALS = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


class UploadsHere(ValueError):
    """A change that would take the folder for uploads out of the library."""

    def __init__(self):
        super().__init__("New uploads go here. Choose another folder for uploads first.")


@dataclass(frozen=True)
class Folder:
    id: int
    path: str
    uploads: str | None  # where uploads go, when they go to this folder or one in it
    state: str  # READY, AWAY when it cannot be opened, EMPTY when its photos are suddenly gone
    last_scan: float | None
    only_online: int  # photos that the last scan skipped, since they are only in a cloud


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


def trash_parts(path):
    """(folder that has the trash, box, where the file was in that folder) for
    the place of a deleted file, or None for any other place."""
    parts = os.fspath(path).split(os.sep)
    if TRASH not in parts or os.pardir in parts:
        return None
    at = len(parts) - 1 - parts[::-1].index(TRASH)
    top, box, way = os.sep.join(parts[:at]), parts[at + 1:at + 2], os.sep.join(parts[at + 2:])
    # The top of a drive, which had its separator taken away.
    top += os.sep if not top or top.endswith(":") else ""
    return (top, box[0], way) if way else None


def was_deleted(conn, path):
    """Whether the photo at a place has gone to the trash, or is on its way
    back, and no other file has taken its place."""
    for deleted, moving_to in conn.execute(
            "SELECT Path, Moving_To FROM Trash JOIN Media ON Media.ID = Media_ID_FKey"):
        parts = trash_parts(deleted)
        if moving_to is not None and key(path) in (key(moving_to), key(deleted)):
            return True
        if parts is not None and key(os.path.join(parts[0], parts[2])) == key(path):
            return not os.path.lexists(path)
    return False


class Rules:
    """Which places are in the library, as of when it was read."""

    def __init__(self, folders, choices):
        """folders: {path: listed}, choices: {path: included}"""
        self._listed = {key(path): listed for path, listed in folders.items()}
        self._choices = {key(path): included for path, included in choices.items()}
        self._below = None  # {place: what is chosen below it}, once it is needed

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

    def mixed(self, folder):
        """Whether something below the folder has another checkbox than it."""
        if self._below is None:
            self._below = {}
            for place in self._choices:
                for around in and_above(place):
                    if around != place:
                        self._below.setdefault(around, set()).add(self.included(place))
        return (not self.included(folder)) in self._below.get(key(folder), ())

    def any_included_under(self, folder):
        """Whether the folder, or anything below it, is in the library."""
        if self.included(folder):
            return True
        top = key(folder)
        return any(included and top in and_above(place) and self.included(place)
                   for places in (self._choices, self._listed) for place, included in places.items())


@contextmanager
def changing():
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


def moved(path, old, new):
    """Where something in the folder `old` is once that has become `new`."""
    way = path[len(old):].lstrip(os.sep)
    return os.path.join(new, way) if way else new


def choices(path):
    """[(address, included)] for the checkboxes at and below a folder."""
    conn = db._connect()
    try:
        return _choices(conn, path)
    finally:
        conn.close()


def _choices(conn, path):
    sql, values = under(path)
    return conn.execute(f"SELECT Path, Included FROM FolderChoice WHERE Path = ? OR {sql} ORDER BY Path",
                        (path, *values)).fetchall()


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
    Returns (those that were listed, where uploads go if to one of them)."""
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
    uploads = next((_inside(place, inside) for _id, place, _listed, inside in inner if inside is not None), None)
    return [row[1] for row in inner if row[2]], None if uploads is None else _way_to(uploads, path)


def _inside(folder, way):
    return os.path.join(folder, way) if way else folder


def _way_to(path, folder):
    way = os.path.relpath(path, folder)
    return "" if way == os.curdir else way


def add(address, chosen=()):
    """List a folder. `chosen` has a (path, included) for each checkbox that was
    changed before, in that order. Returns {"id", "path", "ticked"}, where
    ticked means that it lies in a folder that is listed already, and was
    ticked there. Raises ValueError for a checkbox outside the folder, and
    UploadsHere."""
    with changing() as conn:
        return _add_with(conn, address, chosen)


def rules_after_adding(address, chosen=()):
    """The rules as they would be after add(). Adds nothing."""
    conn = db._connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        _add_with(conn, address, chosen)
        return _rules(conn)
    finally:
        conn.close()  # which undoes it


def _add_with(conn, address, chosen):
    path = clean(address)
    chosen = [(clean(place), included) for place, included in chosen]
    if any(key(path) not in and_above(key(place)) for place, _included in chosen):
        raise ValueError("a checkbox outside the folder")
    added = _add(conn, path)
    for place, included in chosen:
        _choose(conn, place, included)
    return added


def _add(conn, path):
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
        conn.execute("UPDATE Folder SET Listed = 1, State = ?, Uploads = ? WHERE ID = ?",
                     (READY, uploads, folder_id))
    else:
        folder_id = conn.execute("INSERT INTO Folder (Path, Uploads) VALUES (?, ?)", (path, uploads)).lastrowid
    for place in listed_inside:
        if conn.execute("SELECT 1 FROM FolderChoice WHERE Path = ?", (place,)).fetchone() is None \
                and not _rules(conn).included(place):
            conn.execute("INSERT INTO FolderChoice (Path, Included) VALUES (?, 1)", (place,))
    _apply(conn, path)
    return {"id": folder_id, "path": path, "ticked": False}


def _uploads_go_to(conn):
    """The marked folder for uploads, or None."""
    return next((_inside(path, way) for _id, path, _listed, way in _rows(conn) if way is not None), None)


def choose(path, included):
    """Tick or untick a folder. What is below it follows. Raises ValueError
    for a folder outside the listed ones, and UploadsHere."""
    path = clean(path)
    with changing() as conn:
        _choose(conn, path, included)


def _choose(conn, path, included):
    now = _rules(conn)
    listed = {key(row[1]) for row in _rows(conn) if row[2]}
    if now.owner(path) not in listed:
        raise ValueError(f"not in a listed folder: {path}")
    uploads = _uploads_go_to(conn)
    if not included and uploads is not None and key(path) in and_above(key(uploads)):
        raise UploadsHere
    _set_choice(conn, path, bool(included))
    _apply(conn, path)


def remove(folder_id):
    """Take a folder off the list. Its photos are no longer shown, and come
    back when it is added again. Raises UploadsHere."""
    with changing() as conn:
        row = conn.execute("SELECT Path, Uploads FROM Folder WHERE ID = ? AND Listed = 1", (folder_id,)).fetchone()
        if row is not None:
            if row[1] is not None:
                raise UploadsHere
            conn.execute("UPDATE Folder SET Listed = 0 WHERE ID = ?", (folder_id,))
            _apply(conn, row[0])


def check_new_place(folder_id, path):
    """Raises ValueError when a listed folder cannot be pointed at a place."""
    conn = db._connect()
    try:
        rows = _rows(conn)
        own = next((row[1] for row in rows if row[0] == folder_id and row[2]), None)
        if own is None:
            raise ValueError("This folder is not on the list.")
        if key(own) == key(path):
            raise ValueError("The folder is there already.")
        if any(row[2] and row[0] != folder_id
               and (key(path) in and_above(key(row[1])) or key(row[1]) in and_above(key(path))) for row in rows):
            raise ValueError("This folder is on the list already, or shares photos with one that is.")
        (sql, values), (own_sql, own_values) = under(path), under(own)
        if conn.execute(f"SELECT 1 FROM Media WHERE {sql} AND NOT {own_sql} LIMIT 1", (*values, *own_values)).fetchone():
            raise ValueError("SortaPix knows photos in this folder from before. Add it with Add Folder instead.")
    finally:
        conn.close()


def move(conn, folder_id, new):
    """Point a folder at another place, with its checkboxes and its trash. For
    after its photos were moved, and check_new_place."""
    old = conn.execute("SELECT Path FROM Folder WHERE ID = ?", (folder_id,)).fetchone()[0]
    sql, values = under(old)
    for media_id, path, moving_to in conn.execute(f"""
            SELECT Media.ID, Path, Moving_To FROM Trash JOIN Media ON Media.ID = Media_ID_FKey WHERE {sql}
            """, values).fetchall():
        conn.execute("UPDATE Media SET Path = ? WHERE ID = ?", (moved(path, old, new), media_id))
        conn.execute("UPDATE Trash SET Moving_To = ? WHERE Media_ID_FKey = ?",
                     (moving_to and moved(moving_to, old, new), media_id))
    kept = [(moved(path, old, new), included) for path, included in _choices(conn, old)]
    _forget_choices(conn, old)
    _forget_choices(conn, new)
    # Removed ones, of which nothing is stored.
    sql, values = under(new)
    conn.execute(f"DELETE FROM Folder WHERE ID != ? AND (Path = ? OR {sql})", (folder_id, new, *values))
    conn.executemany("INSERT INTO FolderChoice (Path, Included) VALUES (?, ?)", kept)
    conn.execute("UPDATE Folder SET Path = ?, State = ? WHERE ID = ?", (new, READY, folder_id))
    _apply(conn, new)


def _home():
    return os.path.expanduser("~")


def _pictures():
    """The user's own folder for pictures, wherever Windows was told to keep it."""
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as names:
                return os.path.expandvars(winreg.QueryValueEx(names, "My Pictures")[0])
        except OSError:
            pass
    return os.path.join(_home(), "Pictures")


def _is_in_onedrive(path):
    synced = {key(clean(os.environ[name])) for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")
              if os.environ.get(name)}
    return any(place in synced or re.fullmatch("onedrive( - .*)?", os.path.basename(place))
               for place in and_above(key(clean(path))))


def default_uploads():
    """Where uploads go until someone chooses: a folder of their own with the
    user's pictures, unless those are copied to the cloud."""
    pictures = _pictures()
    place = os.path.join(_home() if _is_in_onedrive(pictures) else pictures, "SortaPix")
    # The program may be kept in a folder of that name.
    return place + " uploads" if key(PROGRAM) == key(place) else place


def uploads_folder(create=False):
    """Where new uploads go. With create, the default is made and listed if
    nobody has chosen a folder. Raises OSError when that fails."""
    chosen = next((folder.uploads for folder in listed() if folder.uploads), None)
    if chosen is not None or not create:
        return chosen or default_uploads()
    place = default_uploads()
    os.makedirs(place, exist_ok=True)
    folder_id = add(place)["id"]
    _mark_for_uploads(folder_id, place)
    return place


def _mark_for_uploads(folder_id, place):
    with changing() as conn:
        path = conn.execute("SELECT Path FROM Folder WHERE ID = ?", (folder_id,)).fetchone()[0]
        conn.execute("UPDATE Folder SET Uploads = NULL")
        conn.execute("UPDATE Folder SET Uploads = ? WHERE ID = ?", (_way_to(place, path), folder_id))
        if not _rules(conn).included(place):
            _set_choice(conn, place, True)
            _apply(conn, place)


def use_for_uploads(folder_id):
    """Send new uploads to a listed folder, and tick it. Raises ValueError
    when nothing can be saved in it."""
    folder = get(folder_id)
    if folder is None:
        raise ValueError("This folder is not on the list.")
    try:
        with tempfile.TemporaryFile(dir=folder.path):
            pass
    except OSError as e:
        raise ValueError("SortaPix cannot write to this folder.") from e
    _mark_for_uploads(folder.id, folder.path)


def forget_removed():
    """Drop the folders that are off the list, with their checkboxes. For when
    nothing is stored about their photos any more."""
    with changing() as conn:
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
        return [Folder(row[0], row[1], None if row[2] is None else _inside(row[1], row[2]), row[3], row[4], row[5])
                for row in conn.execute(
            "SELECT ID, Path, Uploads, State, Last_Scan, Only_Online FROM Folder WHERE Listed = 1 "
            "ORDER BY Path COLLATE NOCASE")]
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
    with changing() as conn:
        row = conn.execute("SELECT Path FROM Folder WHERE ID = ? AND State = ?", (folder_id, EMPTY)).fetchone()
        if row is not None:
            sql, values = under(row[0])
            conn.execute(f"UPDATE Media SET Missing_Since = ? WHERE {sql} AND Excluded = 0 AND Missing_Since IS NULL "
                         f"AND {_NOT_DELETED}",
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
    return (f"(Media.Excluded = 0 AND Media.Missing_Since IS NULL AND {_NOT_DELETED} "
            f"AND ({' OR '.join(sql for sql, _ in ranges)}))",
            tuple(value for _, values in ranges for value in values))


def known_subfolders(path):
    """[(path, whether it has subfolders too)] by name, as far as the library
    knows. For a folder that is not connected."""
    sql, values = under(path)
    start = values[0]
    conn = db._connect()
    try:
        # The way from here to it, and how many parts of that are no folder.
        found = [(row[0][len(start):].split(os.sep), 1) for row in conn.execute(
                     f"SELECT Path FROM Media WHERE {sql} AND {_NOT_DELETED}", values)]
        found += [(row[0][len(start):].split(os.sep), 0) for row in conn.execute(
                      f"SELECT Path FROM FolderChoice WHERE {sql}", values)]
    finally:
        conn.close()
    names = {}
    for parts, files in found:
        if len(parts) > files:
            name, deeper = names.get(key(parts[0]), (parts[0], False))
            names[key(parts[0])] = name, deeper or len(parts) > files + 1
    return [(start + name, deeper) for name, deeper in sorted(names.values(), key=lambda one: one[0].casefold())]


_IN_LIBRARY = f"Excluded = 0 AND Missing_Since IS NULL AND {_NOT_DELETED}"


def counts(paths):
    """{path: (how many photos and videos in it are in the library, how large
    they are in bytes, how many of them are directly in it)}"""
    return counts_and_stored(paths, ())[0]


def counts_and_stored(paths, files):
    """(counts(paths), those of the files that are in the library), as they
    were at the same moment."""
    conn = db._connect()
    try:
        conn.execute("BEGIN")
        stored = {file for file in files if conn.execute(
            f"SELECT 1 FROM Media WHERE Path = ? AND {_IN_LIBRARY}", (file,)).fetchone()}
        found = {}
        for path in map(os.fspath, paths):
            sql, values = under(path)
            found[path] = conn.execute(
                f"SELECT COUNT(*), COALESCE(SUM(Size), 0), COALESCE(SUM(instr(substr(Path, ?), ?) = 0), 0) "
                f"FROM Media WHERE {sql} AND {_IN_LIBRARY}", (len(values[0]) + 1, os.sep, *values)).fetchone()
        return found, stored
    finally:
        conn.close()


def library_totals():
    """{"photos", "videos", "size"} for everything in the library."""
    conn = db._connect()
    try:
        # One group for each ending, since only few of them are videos.
        conn.create_function("ending", 1, lambda path: os.path.splitext(path)[1].lower(), deterministic=True)
        found = {"photos": 0, "videos": 0, "size": 0}
        for ending, number, size in conn.execute(
                f"SELECT ending(Path), COUNT(*), SUM(Size) FROM Media WHERE {_IN_LIBRARY} GROUP BY 1"):
            found["videos" if is_video_path(f"file{ending}") else "photos"] += number
            found["size"] += size
        return found
    finally:
        conn.close()
