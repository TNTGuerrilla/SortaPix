"""Compare a folder with the library: which files are new, changed, moved or
gone. Reads the listing of each folder, and opens only files it cannot tell
from that. Needs no models, and never changes a file."""
import os
import stat
import time
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path

import config
import launcher
from analyzer.media_frames import is_supported_media
from database import db, folders
from utils.fingerprint import fingerprint

PROGRAM = os.path.abspath(launcher.ROOT)
# Kept by a NAS or an operating system. Names with a dot in front are skipped too.
HELPERS = {"@eadir", "#recycle", "@recycle", "#snapshot", "@recently-snapshot", "$recycle.bin",
           "system volume information", "lost+found"}
# How long to find out which of the subfolders have subfolders themselves. After
# that, the rest count as having some.
LOOK_DEEPER_SEC = 1
# Windows' marks for a file whose content is fetched only when it is opened.
ONLY_ONLINE = 0x400000 | 0x40000


@dataclass
class Survey:
    new: list = field(default_factory=list)  # paths
    changed: list = field(default_factory=list)  # paths
    moved: int = 0
    back: int = 0
    missing: int = 0
    online_only: int = 0  # new ones, which are not read
    state: str = folders.READY


@dataclass
class File:
    path: str
    size: int
    date: int
    online_only: bool


@dataclass
class _Row:
    id: int
    path: str
    size: int
    date: int
    fingerprint: bytes
    missing: bool
    changed: bool
    excluded: bool

    def at(self, path):
        return replace(self, path=path)


_COLUMNS = "ID, Path, Size, File_Date, Fingerprint, Missing_Since IS NOT NULL, Changed, Excluded"


@dataclass
class Places:
    """Files, by what is at the place of a known photo: itself, itself with a
    new date, something else, or a file that cannot be read now."""
    same: list = field(default_factory=list)  # rows
    dates: list = field(default_factory=list)  # (file, row)
    differs: list = field(default_factory=list)  # (file, fingerprint, row)
    unsure: list = field(default_factory=list)  # rows
    unknown: list = field(default_factory=list)  # files at other places
    online_only: int = 0  # files at other places that are not read
    gone: list = field(default_factory=list)  # rows whose place is empty
    unread: list = field(default_factory=list)  # rows in folders that could not be read


def _own_folders():
    """Where SortaPix keeps previews and faces, which are nobody's photos."""
    return {folders.key(os.path.abspath(os.path.join(PROGRAM, folder))) for folder in (
        "data", "static", ".venv", ".venv-update", "python", "models", config.THUMBNAIL_DIR, config.PEOPLE_DIR)
        if folder}


def _is_link(entry, facts):
    # Files of a cloud service are marked in a similar way, but are no links.
    return entry.is_symlink() or getattr(facts, "st_reparse_tag", 0) == getattr(
        stat, "IO_REPARSE_TAG_MOUNT_POINT", object())


def _entries(place, wanted):
    """(entry, whether it is a folder, facts) for the folders in a place, and
    the files whose name is wanted. Raises OSError."""
    with os.scandir(place) as listing:
        for entry in listing:
            if entry.name.startswith(".") or entry.name.casefold() in HELPERS:
                continue
            is_folder = entry.is_dir()
            if not is_folder and not wanted(entry.name):
                continue
            try:
                entry.name.encode()
            except UnicodeEncodeError:
                print(f"[SCAN] Skipped a name that is not valid text: {entry.path!a}")
                continue
            facts = entry.stat(follow_symlinks=False)
            if not _is_link(entry, facts):
                yield entry, is_folder, facts


def contents(top, takes_files=lambda folder: True, enters=lambda folder: True):
    """(folder, its photos and videos, its subfolders) for `top` and everything
    in it that a scan does not skip. The files are None for a folder that
    cannot be read. Only reads the listings."""
    own = _own_folders()
    if own.intersection(folders.and_above(folders.key(top))) or folders.TRASH in os.fspath(top).split(os.sep):
        return
    waiting = [top]
    while waiting:
        place = waiting.pop()
        files, inside, takes = [], [], takes_files(place)
        try:
            for entry, is_folder, facts in _entries(place, lambda name: takes and is_supported_media(name)):
                if not is_folder:
                    online_only = bool(getattr(facts, "st_file_attributes", 0) & ONLY_ONLINE)
                    files.append(File(entry.path, facts.st_size, facts.st_mtime_ns, online_only))
                elif folders.key(entry.path) not in own and enters(entry.path):
                    inside.append(entry.path)
        except OSError as e:
            print(f"[SCAN] Could not read {place}: {e}")
            yield place, None, []
            continue
        yield place, sorted(files, key=lambda file: file.path), inside
        waiting += sorted(inside, reverse=True)


def walk(top, rules, step=lambda files: None):
    """(files, folders that could not be read) of everything included under
    top. Calls `step` with the files of each folder on the way."""
    files, unreadable = [], []
    for place, found, _inside in contents(top, rules.included, rules.any_included_under):
        if found is None:
            unreadable.append(place)
        else:
            files += found
            step(found)
    return files, unreadable


def behind_link(path, listed):
    """Whether the way from a listed folder to a place in it goes through a
    link, and so out of the folder. The listed folder may be a link itself."""
    for place in folders.and_above(path):
        if folders.key(place) == folders.key(listed):
            return False
        try:
            if _is_link(Path(place), os.lstat(place)):
                return True
        except OSError:
            pass  # not there
    return False


def subfolders(path, listed):
    """[(path, whether it has subfolders too)] by name for a place in a listed
    folder, without those that a scan skips. Raises OSError."""
    if behind_link(path, listed):
        return []
    own = _own_folders()
    if own.intersection(folders.and_above(folders.key(path))):
        return []
    found = [entry.path for entry, is_folder, _facts in _entries(path, lambda name: False)
             if is_folder and folders.key(entry.path) not in own]
    until = time.monotonic() + LOOK_DEEPER_SEC
    return [(place, time.monotonic() > until or _has_subfolders(place)) for place in sorted(found, key=str.casefold)]


def _has_subfolders(path):
    try:
        return any(is_folder for _entry, is_folder, _facts in _entries(path, lambda name: False))
    except OSError:
        return False


def look(folder):
    """The state a folder is in now, without going through it."""
    try:
        with os.scandir(folder.path) as listing:
            is_empty = next(listing, None) is None
    except OSError:
        return folders.AWAY
    if not is_empty and folder.state != folders.EMPTY:
        return folders.READY
    # Without a drive there is an empty folder in its place. Some photos are
    # enough to tell that it is back.
    sql, values = folders.under(folder.path)
    known = find_rows(f"{sql} AND Excluded = 0 AND Missing_Since IS NULL ORDER BY RANDOM() LIMIT 20", values)
    return folders.READY if not known or any(os.path.lexists(row.path) for row in known) else folders.EMPTY


# {number: when} for photos that were deleted or restored. A survey may have
# looked for them just before or after that.
moved_by_hand = {}


def find_rows(sql, values=(), trashed=False):
    """What the library has stored. Of deleted photos, or of all others."""
    conn = db._connect()
    try:
        return [_Row(*row) for row in conn.execute(f"""
            SELECT {_COLUMNS} FROM Media WHERE ID {"" if trashed else "NOT"} IN (SELECT Media_ID_FKey FROM Trash) AND {sql}
        """, values)]
    finally:
        conn.close()


def _rows_by_size(sizes):
    found, sizes = defaultdict(list), sorted(sizes)
    for i in range(0, len(sizes), db.ID_CHUNK):
        chunk = sizes[i:i + db.ID_CHUNK]
        for row in find_rows(f"Size IN ({','.join('?' * len(chunk))})", chunk):
            found[row.size].append(row)
    return found


def _is_gone(row, rules, reachable):
    """Whether a photo outside the surveyed folder has lost its file. Not when
    its folder cannot be opened, as the file may still be there."""
    folder = rules.owner(row.path)
    if folder is None:
        return False
    if folder not in reachable:
        reachable[folder] = folders.opens(folder)
    return reachable[folder] and not os.path.lexists(row.path)


def content_of(file):
    """The fingerprint of a file, or None when it cannot be read just now."""
    try:
        return fingerprint(file.path)
    except OSError as e:
        print(f"[SCAN] Could not read {file.path}: {e}")
        return None


def _same_name(file, row):
    return folders.key(os.path.basename(file.path)) == folders.key(os.path.basename(row.path))


def match_moved(new, changed, gone):
    """{path of a file: the row whose photo is in it now}.

    new: [(file, content)], for files at places the library does not know.
    changed: [(file, content, row at its place)], where the content differs.
    gone: rows whose place is empty.

    A changed file takes part when it holds another known photo, as after
    renumbering. That goes only if the photo that was at its place is found
    too, since two rows cannot have the same place.
    """
    displaced = {file.path: (file, content, row) for file, content, row in changed}
    while True:
        free = defaultdict(list)
        for row in [*gone, *(row for _file, _content, row in displaced.values())]:
            free[row.fingerprint].append(row)
        moved, taken = {}, set()

        def give(file, row):
            moved[file.path] = row
            taken.add(row.id)

        looking = [(file, content) for file, content, _row in displaced.values()] + new
        rest = []
        for file, content in looking:
            named = [row for row in free[content] if row.id not in taken and _same_name(file, row)]
            if len(named) == 1:
                give(file, named[0])
            else:
                rest.append((file, content))
        for file, content in rest:
            # Several lost copies are told apart by their names only.
            if len(free[content]) == 1 and free[content][0].id not in taken:
                give(file, free[content][0])
        stuck = [path for path, (_file, _content, row) in displaced.items()
                 if path not in moved or row.id not in taken]
        if not stuck:
            return moved
        for path in stuck:
            del displaced[path]


def classify(files, unreadable, rows, step=lambda: None):
    """Compare files with the photos that the library has at their places.
    Calls `step` for each file that is settled by this."""
    known, seen, places = {folders.key(row.path): row for row in rows}, set(), Places()
    for file in files:
        place = folders.key(file.path)
        seen.add(place)
        row = known.get(place)
        if row is None and not file.online_only:
            places.unknown.append(file)
            continue
        step()
        if row is None:
            places.online_only += 1
        elif file.online_only:
            places.unsure.append(row)
        elif (row.size, row.date) == (file.size, file.date):
            places.same.append(row)
        else:
            content = content_of(file)
            if content is None:
                places.unsure.append(row)
            elif content == row.fingerprint:
                places.dates.append((file, row))
            else:
                places.differs.append((file, content, row))

    unread = {folders.key(place) for place in unreadable}
    for place, row in known.items():
        if place not in seen:
            (places.gone if unread.isdisjoint(folders.and_above(place)) else places.unread).append(row)
    return places


def _surely_new(files, places):
    """Those of the files that cannot be a photo the library knows, which may
    have been moved: no photo has their size. Asked for each folder, because
    photos are added and moved while the others are read."""
    files = [file for file in files if not file.online_only and folders.key(file.path) not in places]
    if not files:
        return files
    sizes, known = sorted({file.size for file in files}), set()
    conn = db._connect()
    try:
        for i in range(0, len(sizes), db.ID_CHUNK):
            chunk = sizes[i:i + db.ID_CHUNK]
            known.update(row[0] for row in conn.execute(
                f"SELECT DISTINCT Size FROM Media WHERE Size IN ({','.join('?' * len(chunk))})", chunk))
    finally:
        conn.close()
    return [file for file in files if file.size not in known]


def survey(folder, start=None, found=lambda files, changed=False: None):
    """Compare a listed folder with the library, or only the part below
    `start`, and store what does not need an analysis. `found` is called with
    the files that do. That starts during the walk, with those that cannot be
    a photo that was moved. A file may be told twice."""
    top = os.fspath(start) if start else folder.path
    if not folders.opens(folder.path):
        folders.set_state(folder.id, folders.AWAY)
        return Survey(state=folders.AWAY)

    if behind_link(top, folder.path):
        return Survey()

    started = time.monotonic()
    # Before the walk, so that a photo stored meanwhile is not taken for missing.
    inside = find_rows(*folders.under(top))
    rules = folders.rules()
    places = {folders.key(row.path) for row in inside}
    files, unreadable = walk(top, rules, lambda some: found(_surely_new(some, places)))

    # A connection can fail at any moment. What was read before that is right,
    # but what was not found proves nothing.
    if not folders.opens(folder.path):
        folders.set_state(folder.id, folders.AWAY)
        return Survey(state=folders.AWAY)
    if top == folder.path and not files and not unreadable \
            and any(not row.missing and not row.excluded for row in inside):
        folders.set_state(folder.id, folders.EMPTY)
        return Survey(state=folders.EMPTY)

    at_place = classify(files, unreadable, inside)
    same, dates, differs, unknown = at_place.same, at_place.dates, at_place.differs, at_place.unknown
    # One in a folder that is not ticked was not looked for.
    gone = [row for row in at_place.gone if not row.excluded]
    known = {row.id for row in inside if not row.excluded}
    reachable = {}
    lost = gone + [row for rows in _rows_by_size({file.size for file in unknown}).values() for row in rows
                   if row.id not in known and _is_gone(row, rules, reachable)]
    # A new file is read only if it may be one of those that lost their place.
    # Many can have the same size, as some cameras round it.
    sizes = {row.size for row in [*lost, *(row for _file, _content, row in differs)]}
    candidates = [(file, content) for file in unknown
                  if file.size in sizes and (content := content_of(file)) is not None]
    moved = match_moved(candidates, differs, lost)

    result = Survey(online_only=at_place.online_only)
    result.new = [file.path for file in unknown if file.path not in moved]
    changed = [(file, row) for file, _content, row in differs if file.path not in moved]
    result.changed = [file.path for file, _row in changed]
    found_again = {row.id for row in moved.values()}
    missing = [row for row in gone if row.id not in found_again and not row.missing]
    back = [row for row in [*same, *at_place.unsure, *(row for _file, row in [*dates, *changed])] if row.missing]
    result.moved, result.missing, result.back = len(moved), len(missing), len(back)
    at = {file.path: file for file in files}
    _store(folder, started, top == folder.path, [(at[path], row) for path, row in moved.items()], missing, back, dates,
           changed, [row for row in same if row.changed], result.online_only)
    found([at[path] for path in result.new])
    found([file for file, _row in changed], changed=True)
    return result


def _without_taken(conn, moved):
    """[(file, row)] for the moved photos whose new place is free. A copy there
    may have been added as a photo of its own meanwhile."""
    going = {row.id: (file, row) for file, row in moved}
    there = {row.id: conn.execute("SELECT ID FROM Media WHERE Path = ?", (file.path,)).fetchone() for file, row in moved}
    # Free is also a place that another of them leaves, as long as it does.
    while stuck := [media_id for media_id in going if there[media_id] and there[media_id][0] not in going]:
        for media_id in stuck:
            del going[media_id]
    return list(going.values())


def _store(folder, started, whole, moved, missing, back, dates, changed, unchanged, online_only):
    conn = db._connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        rules = folders.rules(conn)
        # What was deleted or restored during the survey, or is just on its way,
        # is left alone.
        deleted, coming = {media_id for media_id, when in list(moved_by_hand.items()) if when >= started}, set()
        for media_id, moving_to in conn.execute("SELECT Media_ID_FKey, Moving_To FROM Trash"):
            deleted.add(media_id)
            coming.add(folders.key(moving_to or ""))
        moved = [(file, row) for file, row in moved if row.id not in deleted and folders.key(file.path) not in coming]
        dates, changed = ([(file, row) for file, row in some if row.id not in deleted] for some in (dates, changed))
        missing, back, unchanged = ([row for row in some if row.id not in deleted] for some in (missing, back, unchanged))
        moved = _without_taken(conn, moved)
        # Two photos may have changed places, so all leave theirs first.
        conn.executemany("UPDATE Media SET Path = '?' || ID WHERE ID = ?", [(row.id,) for _file, row in moved])
        for file, row in moved:
            conn.execute("""
                UPDATE Media SET Path = ?, File_Date = ?, Missing_Since = NULL, Changed = 0, Excluded = ? WHERE ID = ?
            """, (file.path, file.date, not rules.included(file.path), row.id))
        conn.executemany("UPDATE Media SET File_Date = ?, Size = ?, Changed = 0 WHERE ID = ?",
                         [(file.date, file.size, row.id) for file, row in dates])
        conn.executemany("UPDATE Media SET Changed = 1 WHERE ID = ?", [(row.id,) for _file, row in changed])
        conn.executemany("UPDATE Media SET Changed = 0 WHERE ID = ?", [(row.id,) for row in unchanged])
        conn.executemany("UPDATE Media SET Missing_Since = NULL WHERE ID = ?", [(row.id,) for row in back])
        conn.executemany("UPDATE Media SET Missing_Since = ? WHERE ID = ?", [(time.time(), row.id) for row in missing])
        conn.execute("UPDATE Folder SET State = ? WHERE ID = ?", (folders.READY, folder.id))
        if whole:
            conn.execute("UPDATE Folder SET Last_Scan = ?, Only_Online = ? WHERE ID = ?",
                         (time.time(), online_only, folder.id))
        conn.commit()
    finally:
        conn.close()
