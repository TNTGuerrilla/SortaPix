"""Point a folder at the place it has moved to: a new drive letter, a renamed
NAS, or another disk. The new place is compared with the library first, and
nothing changes until someone has seen the result."""
import threading
import time
from dataclasses import dataclass, field

from backend import survey, trash
from database import folders

CHANGED_MEANWHILE = "The library has changed since then. Please compare again."
THERE, GONE, UNKNOWN = "there", "gone", "unknown"

_comparisons = {}  # folder number: the last one


@dataclass
class _Comparison:
    folder_id: int
    address: str
    working: bool = True
    checked: int = 0  # files so far
    recognized: int = 0
    not_found: int = 0
    new: int = 0
    error: str | None = None
    before: tuple = ()  # what the library held
    photos: list = field(default_factory=list)  # what each row becomes


class _Replaced(Exception):
    """Another comparison of the same folder was started."""


def _library(folder_id):
    """Everything that a comparison relies on."""
    folder = folders.get(folder_id)
    if folder is None:
        raise ValueError(CHANGED_MEANWHILE)
    sql, values = folders.under(folder.path)
    return folder.path, survey.find_rows(f"{sql} ORDER BY ID", values), folders.choices(folder.path)


def start(folder_id, address):
    """Compare a listed folder with an address in the background. Raises
    ValueError when it cannot be moved there."""
    address = folders.clean(address)
    folders.check_new_place(folder_id, address)
    comparison = _comparisons[folder_id] = _Comparison(folder_id, address)
    threading.Thread(target=_run, args=(comparison,), name="compare-folder", daemon=True).start()


def progress(folder_id):
    """How far the last comparison of a folder is, or None without one."""
    now = _comparisons.get(folder_id)
    return now and {name: getattr(now, name) for name in (
        "working", "checked", "recognized", "not_found", "new", "error")}


def _run(comparison):
    try:
        _compare(comparison)
    except _Replaced:
        pass
    except Exception as e:
        print(f"[FOLDERS] Could not compare {comparison.address}: {e!r}")
        comparison.error = "Comparing the folders did not work. Please try again."
    finally:
        comparison.working = False


def _compare(comparison):
    def step(files=1):
        if _comparisons.get(comparison.folder_id) is not comparison:
            raise _Replaced
        comparison.checked += files

    new = comparison.address
    comparison.before = old, rows, _choices = _library(comparison.folder_id)
    rules = folders.rules()
    # All of it, since a photo may now lie in a folder that is not ticked.
    files, unreadable = survey.walk(new, folders.Rules({new: True}, {}))
    rows = [row.at(folders.moved(row.path, old, new)) for row in rows]
    found = survey.classify(files, unreadable, rows, step)

    lost = [*found.gone, *(row for _file, _content, row in found.differs)]
    sizes, candidates = {row.size for row in lost}, []
    for file in found.unknown:
        step(1)
        content = survey.content_of(file) if file.size in sizes else None
        if content is not None:
            candidates.append((file, content))
    moved = survey.match_moved(candidates, found.differs, found.gone)
    if not folders.opens(new):
        comparison.error = "SortaPix cannot open the new folder any more. Check that the computer it is on is turned on."
        return

    found_again = {row.id for row in moved.values()}
    at = {file.path: file for file in files}
    photos = [(row, row.path, row.size, row.date, 0, THERE) for row in found.same]
    photos += [(row, file.path, file.size, file.date, 0, THERE) for file, row in
               [*found.dates, *((at[path], row) for path, row in moved.items())]]
    photos += [(row, row.path, row.size, row.date, row.changed, THERE) for row in found.unsure]
    photos += [(row, row.path, row.size, row.date, 1, THERE) for _file, _content, row in found.differs
               if row.id not in found_again]
    photos += [(row, row.path, row.size, row.date, row.changed, GONE) for row in found.gone
               if row.id not in found_again]
    photos += [(row, row.path, row.size, row.date, row.changed, UNKNOWN) for row in found.unread]

    shown = [(row, state) for row, *_rest, state in photos if not row.excluded]
    comparison.recognized = sum(state == THERE for _row, state in shown)
    comparison.not_found = sum(state != THERE and not row.missing for row, state in shown)
    comparison.new = sum(file.path not in moved and rules.included(folders.moved(file.path, new, old))
                         for file in found.unknown)
    comparison.photos = photos
    if comparison.not_found and not comparison.recognized:
        comparison.error = "None of the photos in the library were found there. Is this the right folder?"


def move(folder_id):
    """Do what the last comparison found, all of it or nothing. Raises
    ValueError when there is none that still holds."""
    comparison = _comparisons.get(folder_id)
    if comparison is None or comparison.working or comparison.error:
        raise ValueError("Choose the new place of the folder first.")
    try:
        with trash.moving_files():
            _move(comparison)
    except trash.Problem as problem:
        raise ValueError(str(problem)) from problem
    _comparisons.pop(folder_id, None)


def _move(comparison):
    folder_id, new, now = comparison.folder_id, comparison.address, time.time()
    with folders.changing() as conn:
        folders.check_new_place(folder_id, new)
        if _library(folder_id) != comparison.before:
            raise ValueError(CHANGED_MEANWHILE)
        # Two photos may have changed places, so all leave theirs first.
        conn.executemany("UPDATE Media SET Path = '?' || ID WHERE ID = ?",
                         [(row.id,) for row, *_rest in comparison.photos])
        conn.executemany("""
            UPDATE Media SET Path = ?, Size = ?, File_Date = ?, Changed = ?, Missing_Since = CASE ?
                WHEN 'there' THEN NULL WHEN 'gone' THEN COALESCE(Missing_Since, ?) ELSE Missing_Since END
            WHERE ID = ?
        """, [(path, size, date, changed, state, now, row.id)
              for row, path, size, date, changed, state in comparison.photos])
        folders.move(conn, folder_id, new)
