"""Deleting the file of a photo, and getting it back.

The file moves to a folder at the top of its listed folder, so it stays on the
same drive, and is erased after 30 days:

    <folder>/.sortapix-trash/<number>/<where it was in the folder>

Each file gets a numbered box of its own, so it never replaces another one, and
its address alone says where it belongs. Where a file is about to go is noted
in the library first (Trash.Moving_To). If SortaPix ends in between, a look at
where the file is tells what is left to do.
"""
import errno
import os
import sqlite3
import stat
import threading
import time
from contextlib import contextmanager

from backend import erase, survey
from database import db, folders, photos

DAYS = 30
_DAY = 24 * 60 * 60
PATIENCE_SEC = 15  # for another file that is being moved
UNFINISHED = "This did not finish. SortaPix sorts it out within a minute or two."
_lock = threading.Lock()


class Problem(Exception):
    """Why a file was not deleted or restored, in words for the user. Nothing
    has changed then."""


def _now():
    return time.time()


@contextmanager
def moving_files():
    """One at a time, also against a folder that gets another address."""
    if not _lock.acquire(timeout=PATIENCE_SEC):
        raise Problem("SortaPix is still busy with other files. Please try again.")
    try:
        yield
    finally:
        _lock.release()


def delete(media_id):
    """Move the file of a photo to the trash. Raises Problem."""
    with moving_files():
        photo = photos.find(media_id)
        if photo is None:
            raise Problem("This photo is not in the library.")
        folder = _folder_in_use(photo.path)
        _check_unchanged(photo, folder)
        box = place = None
        try:
            box = _new_box(folder, media_id)
            place = folders.moved(photo.path, folder.path, box)
            os.makedirs(os.path.dirname(place), exist_ok=True)
            if not _note(media_id, photo.path, place):
                raise Problem("This photo has changed just now. Please try again.")
            survey.moved_by_hand[media_id] = time.monotonic()
            _move_only_this(photo, place)
        except Exception as error:
            if place is not None and _may_be_there(place):
                # It could not be moved back. With the note, it is not lost.
                print(f"[TRASH] {error!r}")
                raise Problem(UNFINISHED) from error
            if place is not None:
                try:
                    _forget_note(media_id, place)
                except sqlite3.Error as busy:
                    print(f"[TRASH] {busy!r}")  # finish_interrupted does it
                _remove_empty(place)
            if isinstance(error, OSError):
                raise Problem(_why(error, folder)) from error
            raise
        _settle(media_id, place)


def _move_only_this(photo, place):
    """Move a file to the trash, unless another photo goes with it. Two listed
    folders can lead to one place, such as a drive letter and the network
    address behind it. The second photo then looks like a copy to tidy up, but
    is the only file. Nothing but trying tells this reliably on every drive."""
    others = [row.path for row in survey.find_rows("Fingerprint = ? AND ID != ?", (photo.fingerprint, photo.id))
              if _may_be_there(row.path)]
    _move(photo.path, place)
    gone = next((path for path in others if not _may_be_there(path)), None)
    if gone is not None:
        _move(place, photo.path)
        raise Problem("This file is in the library twice, because two folders on the list lead to it, so it was not "
                      f"deleted. The other one is {gone}")


def restore(media_id):
    """Move the file of a deleted photo back. Returns where it is now, which has
    a number in its name if there is another file. Raises Problem."""
    with moving_files():
        path = next((path for _number, path, _days, moving_to in _rows(media_id) if not moving_to), None)
        parts = folders.trash_parts(path) if path else None
        if parts is None:
            raise Problem("This photo is not in the trash.")
        wanted = os.path.join(parts[0], parts[2])
        folder = _folder_in_use(wanted)
        if survey.behind_link(path, parts[0]) or not os.path.lexists(path):
            raise Problem(f"The deleted file is no longer in its place: {path}")
        try:
            if not _is_the_photo(media_id, path):
                raise Problem(f"There is another file in the place of the deleted one: {path}")
        except OSError as error:
            raise Problem(_why(error, folder)) from error
        if survey.behind_link(os.path.dirname(wanted), folder.path):
            raise Problem("The folder of this photo is a link now, so it was not restored.")
        made = []
        survey.moved_by_hand[media_id] = time.monotonic()
        try:
            _make_folders(os.path.dirname(wanted), made)
            place = _move_back(media_id, path, wanted)
        except OSError as error:
            for one in reversed(made):
                _remove_folder(one)
            raise Problem(_why(error, folder)) from error
        _settle(media_id, place)
        _remove_empty(path)
        return place


def _move_back(media_id, path, wanted):
    stem, ending = os.path.splitext(wanted)
    number = 1
    while True:
        place = wanted if number == 1 else f"{stem} ({number}){ending}"
        number += 1
        if os.path.lexists(place) or not _note(media_id, path, place):
            continue
        try:
            _move(path, place)
            return place
        except FileExistsError:
            _forget_note(media_id, place)
        except OSError:
            _forget_note(media_id, place)
            raise


def _folder_in_use(path):
    folder = folders.folder_for(path)
    if folder is None:
        raise Problem("The folder of this photo is not on the list of folders any more. Add it again first.")
    if folder.state == folders.READY and not folders.opens(folder.path):
        folders.set_state(folder.id, folders.AWAY)
    elif folder.state == folders.READY:
        return folder
    raise Problem(f"This photo's folder is not connected: {folder.path}")


def _check_unchanged(photo, folder):
    """Only what the user has seen is deleted, never another file that has
    taken its place since the last scan."""
    if survey.behind_link(photo.path, folder.path):
        raise Problem("This photo is in its folder only through a link, so SortaPix does not move it.")
    changed = Problem("This file has changed since SortaPix last looked at it. Please try again after the next scan.")
    if photo.changed:
        raise changed
    try:
        os.lstat(photo.path)
        # Size and date are not enough: some programs keep both.
        if survey.fingerprint(photo.path) != photo.fingerprint:
            raise changed
    except FileNotFoundError as error:
        raise Problem(f"This photo's file was not found: {photo.path}") from error
    except OSError as error:
        raise Problem(_why(error, folder)) from error


def _why(error, folder):
    if getattr(error, "winerror", None) in (32, 33):
        return "This file is in use by another program. Please try again later."
    if error.errno == errno.EXDEV:
        return "This file is on another drive than its folder, so SortaPix cannot move it to or from the trash."
    if error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return f"SortaPix may not change this folder: {folder.path}"
    print(f"[TRASH] {error!r}")
    return "The file could not be moved."


# Files and folders

def _is_there(path):
    """Unlike os.path.lexists, a drive that fails is an error, and not a file
    that is gone."""
    try:
        os.lstat(path)
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False


def _may_be_there(path):
    try:
        return _is_there(path)
    except OSError:
        return True


def _is_right_drive(top):
    """Whether a folder has at least one of the photos that belong there. Another
    drive can have the same address meanwhile, and what is not on that one is
    not gone."""
    sql, values = folders.under(top)
    for row in survey.find_rows(f"{sql} AND Excluded = 0 AND Missing_Since IS NULL LIMIT 50", values):
        try:
            facts = os.lstat(row.path)
        except (FileNotFoundError, NotADirectoryError):
            continue
        if (facts.st_size, facts.st_mtime_ns) == (row.size, row.date):
            return True
    return False


def _new_box(folder, media_id):
    """An empty folder in the trash that nothing else uses."""
    top = os.path.join(folder.path, folders.TRASH)
    os.makedirs(top, exist_ok=True)
    if survey.behind_link(top, folder.path):
        raise Problem(f"The trash folder is a link, so SortaPix does not use it: {top}")
    number = 1
    while True:
        box = os.path.join(top, str(media_id) if number == 1 else f"{media_id}-{number}")
        try:
            os.mkdir(box)
            return box
        except FileExistsError:
            number += 1  # from a library that was started again, or another SortaPix


def _move(source, target):
    """Move a file on its drive, never over another one."""
    if os.name == "nt":
        return os.rename(source, target)  # refuses to replace a file
    try:
        os.link(source, target, follow_symlinks=False)
    except OSError as error:
        if error.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOSYS, errno.EMLINK, errno.EINVAL):
            raise
        # Not every drive can give a file a second name.
        if os.path.lexists(target):
            raise FileExistsError(errno.EEXIST, "there is a file", target) from error
        return os.rename(source, target)
    try:
        os.unlink(source)
    except OSError:
        os.unlink(target)
        raise


def _make_folders(path, made):
    """Like os.makedirs, and notes in `made` what was missing."""
    missing = []
    while not os.path.isdir(path):
        missing.append(path)
        path = os.path.dirname(path)
    for one in reversed(missing):
        os.mkdir(one)
        made.append(one)


def _remove_folder(path):
    """Remove a folder if it is empty. Returns whether it is gone."""
    try:
        os.rmdir(path)
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _remove_empty(place):
    """Remove what is empty now around a place in the trash, up to and with the
    trash folder."""
    place = os.path.dirname(place)
    while folders.trash_parts(os.path.join(place, "x")) or os.path.basename(place) == folders.TRASH:
        if not _remove_folder(place):
            return
        place = os.path.dirname(place)


def _erase_file(path):
    try:
        os.unlink(path)
    except PermissionError:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)  # write-protected, which Windows minds
        os.unlink(path)


# What the library knows

def _rows(media_id=None):
    """[(number, path, days in the trash, moving to)] of one photo or all, the
    last deleted first."""
    conn = db._connect()
    try:
        return conn.execute("""
            SELECT Media.ID, Path, Days, Moving_To FROM Trash JOIN Media ON Media.ID = Media_ID_FKey
            WHERE ? IS NULL OR Media_ID_FKey = ? ORDER BY Since DESC, Media.ID DESC
        """, (media_id, media_id)).fetchall()
    finally:
        conn.close()


def _note(media_id, path, place):
    """Note that a photo is about to move from path to place. Returns whether
    that still holds: it is at path, and no other photo has the place."""
    conn = db._connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        noted = conn.execute("""
            INSERT INTO Trash (Media_ID_FKey, Since, Counted, Moving_To)
            SELECT ID, ?, ?, ? FROM Media WHERE ID = ? AND Path = ? AND Changed = 0
              AND NOT EXISTS (SELECT 1 FROM Media WHERE Path = ?)
            ON CONFLICT (Media_ID_FKey) DO UPDATE SET Moving_To = excluded.Moving_To
        """, (_now(), _now(), place, media_id, path, place)).rowcount
        conn.commit()
        return noted > 0
    finally:
        conn.close()


def _forget_note(media_id, place):
    """The file did not move after all."""
    conn = db._connect()
    try:
        if folders.trash_parts(place):
            conn.execute("DELETE FROM Trash WHERE Media_ID_FKey = ? AND Moving_To IS NOT NULL", (media_id,))
        else:
            conn.execute("UPDATE Trash SET Moving_To = NULL WHERE Media_ID_FKey = ?", (media_id,))
        conn.commit()
    finally:
        conn.close()


def _settle(media_id, place):
    """The file has moved, so the photo follows."""
    survey.moved_by_hand[media_id] = time.monotonic()
    for attempt in range(3):
        try:
            return _follow(media_id, place)
        except sqlite3.OperationalError:  # another program keeps the library busy
            if attempt == 2:
                raise


def _follow(media_id, place):
    conn = db._connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE Media SET Path = ?, Missing_Since = NULL WHERE ID = ?", (place, media_id))
        if folders.trash_parts(place):
            conn.execute("UPDATE Trash SET Moving_To = NULL WHERE Media_ID_FKey = ?", (media_id,))
        else:
            conn.execute("DELETE FROM Trash WHERE Media_ID_FKey = ?", (media_id,))
            conn.execute("UPDATE Media SET Excluded = ? WHERE ID = ?",
                         (not folders.rules(conn).included(place), media_id))
        conn.commit()
    finally:
        conn.close()


# The list

def _is_the_photo(media_id, path):
    """Whether a file has the content that the library knows of a deleted photo."""
    [row] = survey.find_rows("ID = ?", (media_id,), trashed=True)
    return row.fingerprint == survey.fingerprint(path)


def _in_view(path, rules):
    """Whether the place a deleted photo came from is in the library now."""
    parts = folders.trash_parts(path)
    return parts is not None and rules.included(os.path.join(parts[0], parts[2]))


def listed(limit):
    """([(photo, how many days until it is erased)], how many there are)."""
    rules = folders.rules()
    found = [(photo, days) for photo, days in photos.deleted() if _in_view(photo.path, rules)]
    return [(photo, max(0, DAYS - days)) for photo, days in found[:limit]], len(found)


def find(media_id):
    """A photo on that list, or None."""
    return next((photo for photo, _days in listed(None)[0] if photo.id == media_id), None)


# In the background

def tidy():
    finish_interrupted()
    count_days()
    empty_old()


def _is_connected(path):
    """Whether the folder of a place outside the trash is listed and opens."""
    folder = folders.folder_for(path)
    return folder is not None and folder.state == folders.READY and folders.opens(folder.path)


def count_days():
    """Raise the days in the trash, by one at most. The clock alone is not to be
    trusted with erasing a file: a Raspberry Pi has none while it is off, and
    starts in the past."""
    conn, now = db._connect(), _now()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            UPDATE Trash SET Days = Days + 1, Counted = CASE WHEN ? - Counted < ? THEN Counted + ? ELSE ? END
            WHERE Moving_To IS NULL AND ? - Counted >= ?
        """, (now, 2 * _DAY, _DAY, now, now, _DAY))
        conn.execute("UPDATE Trash SET Counted = ? WHERE Counted > ?", (now, now))  # the clock was set back
        conn.commit()
    finally:
        conn.close()


def finish_interrupted():
    """Finish or undo what SortaPix was doing with a file when it ended. What
    cannot be told now, as on a drive that is not connected, waits for the next
    time."""
    if not any(moving_to for *_, moving_to in _rows()):
        return
    with moving_files():
        for media_id, path, _days, moving_to in _rows():
            try:
                if moving_to:
                    _finish(media_id, path, moving_to)
            except (OSError, sqlite3.Error) as error:
                print(f"[TRASH] Could not finish with {path}: {error}")


def _finish(media_id, path, moving_to):
    is_delete = folders.trash_parts(moving_to) is not None
    boxed, outside = (moving_to, path) if is_delete else (path, moving_to)
    if not _is_connected(outside):
        return
    in_box, is_outside = _is_there(boxed), _is_there(outside)
    if in_box and is_outside and _is_one_file(boxed, outside):
        # It ended between giving the second name and taking the first.
        os.unlink(path)
        in_box = is_delete
    # Nothing but the photo is ever in its box, so that is what counts. A file
    # outside can be another one by now.
    if not in_box and not is_outside:
        return
    if not _is_the_photo(media_id, boxed if in_box else outside) and not _is_right_drive(folders.trash_parts(boxed)[0]):
        return
    if in_box == is_delete:
        _settle(media_id, moving_to)
    else:
        _forget_note(media_id, moving_to)
    if not in_box:
        _remove_empty(boxed)


def _is_one_file(first, second):
    """Two names for one file, as _move makes them. Not asked on Windows, where
    network drives give wrong answers, and files are moved in one step."""
    return os.name != "nt" and os.lstat(first).st_nlink > 1 and os.path.samefile(first, second)


def empty_old():
    """Erase the files that have been in the trash for 30 days, and what is known
    about them. Only in folders that are listed, ticked and connected."""
    rules, contents = folders.rules(), {row.id: row.fingerprint for row in survey.find_rows("1", trashed=True)}
    for media_id, path, days, moving_to in _rows():
        if moving_to or days < DAYS or not _in_view(path, rules):
            continue
        try:
            with moving_files():
                if [(media_id, path, days, None)] != _rows(media_id):
                    continue  # restored just now
                if not _erase_old(media_id, path):
                    continue
                erase.forget({media_id: contents.get(media_id)})
                _remove_empty(path)
                print(f"[TRASH] Erased a file that was deleted {DAYS} days ago.")
        except (OSError, sqlite3.Error, Problem) as error:
            print(f"[TRASH] Could not erase {path}: {error}")


def _erase_old(media_id, path):
    """Erase a file, before what is known about it: if this is interrupted, the
    photo is still on the list, and the rest follows the next time. Returns
    whether the file is gone for certain."""
    top, box, way = folders.trash_parts(path)
    if not _is_connected(os.path.join(top, way)) or survey.behind_link(path, top):
        return False
    if _is_there(path) and _is_the_photo(media_id, path):
        _erase_file(path)
        return True
    # Erased by hand, or another file has its place, which is not ours to erase.
    return _is_there(os.path.join(top, folders.TRASH, box)) or _is_right_drive(top)
