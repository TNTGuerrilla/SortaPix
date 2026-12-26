"""One photo or video of the library, by its number."""
import os
from dataclasses import dataclass

from analyzer.media_frames import is_video_path
from database import db, viewer
from utils.image import safe_label


@dataclass(frozen=True)
class Photo:
    id: int
    path: str  # of the file, in full
    name: str
    video: bool
    modified: float
    fingerprint: bytes | None
    changed: bool  # a scan found other content than `fingerprint`


def shown_name(path, given=None):
    """What a photo is called on pages: the name given to it in SortaPix, or
    that of its file."""
    return given or os.path.basename(path)


def usable_id(value):
    """Whether `value` can be a photo's number. SQLite integers are 64-bit, and
    a larger one would raise OverflowError deep in a query."""
    return type(value) is int and 0 < value < 2 ** 63


_COLUMNS = "Media.ID, Path, Modified, Fingerprint, Shown_Name, Changed"
# Without a viewer, what someone hid only for themselves is not even found:
# nobody knows whether it is them.
_MAY_BE_NAMED = ("(viewer() IS NOT NULL OR NOT EXISTS "
                 "(SELECT 1 FROM HiddenMedia WHERE Media_ID_FKey = Media.ID AND Hidden_For != 0))")
_KEPT = "Excluded = 0 AND Media.ID NOT IN (SELECT Media_ID_FKey FROM Trash)"
_OPEN_TO_VIEWER = f"{_KEPT} AND {_MAY_BE_NAMED}"


def _photo(row):
    return Photo(row[0], row[1], shown_name(row[1], row[4]), is_video_path(row[1]), row[2], row[3], bool(row[5]))


def find(media_id):
    """The photo or video with this number, or None. Finds hidden ones and ones
    whose file is gone, but none that was deleted, none in a folder that was
    unticked or removed, and without a viewer none that someone hid only for
    themselves."""
    if not usable_id(media_id):
        return None
    conn = db._connect()
    try:
        row = conn.execute(f"SELECT {_COLUMNS} FROM Media WHERE ID = ? AND {_OPEN_TO_VIEWER}", (media_id,)).fetchone()
    finally:
        conn.close()
    return _photo(row) if row else None


def rename(photo, name):
    """Call a photo something else, on pages and in downloads. Its file keeps
    its name, which an empty one brings back. Returns the new name. Raises
    ValueError for a name that no file could have."""
    name = name.strip()
    if name:
        safe_label(name)
        # Never another ending than the file's: a photo that contains a web
        # page would otherwise be opened as one after the download.
        kind = _kind(photo.path)
        if _kind(name) != kind:
            name = name.rstrip(". ") + os.path.splitext(photo.path)[1]
        name = safe_label(name)
    if name == os.path.basename(photo.path):
        name = ""
    conn = db._connect()
    try:
        conn.execute("UPDATE Media SET Shown_Name = ? WHERE ID = ?", (name or None, photo.id))
        conn.commit()
    finally:
        conn.close()
    return shown_name(photo.path, name)


def _kind(name):
    ending = os.path.splitext(name)[1].lower()
    return ".jpg" if ending == ".jpeg" else ending


def hide(ids, for_everyone=False):
    """Take photos out of view, for the viewer or for everyone. Returns how many
    were not hidden that way yet, and how many others of their stacks are still
    shown."""
    hidden_for = viewer.hiding_for(for_everyone)
    chosen = [(media_id,) for media_id in dict.fromkeys(ids) if usable_id(media_id)]
    conn = db._connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        before = conn.total_changes
        conn.executemany(f"""
            INSERT OR IGNORE INTO HiddenMedia (Media_ID_FKey, Hidden_For)
            SELECT ID, {hidden_for:d} FROM Media WHERE ID = ? AND {_KEPT}
        """, chosen)
        hidden = conn.total_changes - before
        if hidden_for == viewer.EVERYONE:
            # Or they would stay hidden for the viewer once restored.
            conn.executemany("DELETE FROM HiddenMedia WHERE Media_ID_FKey = ? AND Hidden_For = viewer()", chosen)
        others = set()
        for one in chosen:
            others.update(row[0] for row in conn.execute("""
                SELECT ID FROM ShownMedia WHERE Stack_ID = (SELECT Stack_ID FROM Media WHERE ID = ?)
            """, one))
        conn.commit()
        return hidden, len(others)
    finally:
        conn.close()


def restore(ids, for_everyone=False):
    """Undo hide, of the same kind. Returns how many were hidden that way."""
    hidden_for = viewer.hiding_for(for_everyone)
    conn = db._connect()
    try:
        before = conn.total_changes
        conn.executemany("DELETE FROM HiddenMedia WHERE Media_ID_FKey = ? AND Hidden_For = ?",
                         [(media_id, hidden_for) for media_id in ids if usable_id(media_id)])
        conn.commit()
        return conn.total_changes - before
    finally:
        conn.close()


def _some(condition, order, limit):
    conn = db._connect()
    try:
        rows = conn.execute(f"SELECT {_COLUMNS} FROM Media WHERE {condition} ORDER BY {order} LIMIT ?", (limit,))
        return ([_photo(row) for row in rows],
                conn.execute(f"SELECT COUNT(*) FROM Media WHERE {condition}").fetchone()[0])
    finally:
        conn.close()


def hidden(limit, for_everyone=False):
    """(photos the viewer hid only for themselves, or those hidden for everyone,
    the last hidden first, how many there are). Not those in unticked folders,
    which come back by ticking the folder."""
    row = f"FROM HiddenMedia WHERE Media_ID_FKey = Media.ID AND Hidden_For = {viewer.hiding_for(for_everyone):d}"
    return _some(f"{_OPEN_TO_VIEWER} AND EXISTS (SELECT 1 {row})", f"(SELECT rowid {row}) DESC", limit)


def hidden_only_for_someone():
    """(photos, people) that someone hid only for themselves, for a page that
    may not say which."""
    conn = db._connect()
    try:
        return conn.execute(f"""
            SELECT (SELECT COUNT(DISTINCT Media_ID_FKey) FROM HiddenMedia JOIN Media ON Media.ID = Media_ID_FKey
                    WHERE Hidden_For != 0 AND {_KEPT}),
                   (SELECT COUNT(DISTINCT Person_ID_FKey) FROM HiddenPerson WHERE Hidden_For != 0)
        """).fetchone()
    finally:
        conn.close()


def missing(limit):
    """The same for photos whose file is gone, without the hidden ones."""
    return _some(f"{_KEPT} AND Missing_Since IS NOT NULL AND NOT EXISTS "
                 f"(SELECT 1 FROM HiddenMedia WHERE Media_ID_FKey = Media.ID AND {viewer.HIDDEN})",
                 "Missing_Since DESC, Media.ID DESC", limit)


def deleted():
    """[(photo, for how many days)] whose file is in the trash, the last deleted
    first."""
    conn = db._connect()
    try:
        return [(_photo(row), row[6]) for row in conn.execute(f"""
            SELECT {_COLUMNS}, Days FROM Media JOIN Trash ON Media_ID_FKey = Media.ID
            WHERE Moving_To IS NULL AND {_MAY_BE_NAMED} ORDER BY Since DESC, Media.ID DESC
        """)]
    finally:
        conn.close()


def not_shown():
    """The numbers of everything that is in the library but out of view."""
    conn = db._connect()
    try:
        return {row[0] for row in conn.execute("SELECT ID FROM Media WHERE ID NOT IN (SELECT ID FROM ShownMedia)")}
    finally:
        conn.close()


def is_shown(media_id):
    conn = db._connect()
    try:
        return conn.execute("SELECT 1 FROM ShownMedia WHERE ID = ?", (media_id,)).fetchone() is not None
    finally:
        conn.close()


def content_at(path):
    """The fingerprint stored for the file at path, or None."""
    conn = db._connect()
    try:
        row = conn.execute("SELECT Fingerprint FROM Media WHERE Path = ?", (db.full_path(path),)).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def has_content(fingerprint):
    """Whether any photo of the library has this fingerprint."""
    conn = db._connect()
    try:
        return conn.execute("SELECT 1 FROM Media WHERE Fingerprint = ?", (fingerprint,)).fetchone() is not None
    finally:
        conn.close()


def facts(ids):
    """[(whether it is a video, its size in bytes, when it was taken)] as known
    since the analysis."""
    ids, found = list(ids), []
    conn = db._connect()
    try:
        for i in range(0, len(ids), db.ID_CHUNK):
            chunk = ids[i:i + db.ID_CHUNK]
            found += [(is_video_path(path), size, modified) for path, size, modified in conn.execute(
                f"SELECT Path, Size, Modified FROM Media WHERE ID IN ({','.join('?' * len(chunk))})", chunk)]
    finally:
        conn.close()
    return found


def may_be_seen(fingerprint):
    """Whether something made from this content may be shown: it is in a photo
    in view, or in none that the library knows."""
    conn = db._connect()
    try:
        known = conn.execute("SELECT EXISTS (SELECT 1 FROM Media WHERE Fingerprint = ?1), "
                             "EXISTS (SELECT 1 FROM ShownMedia WHERE Fingerprint = ?1)", (fingerprint,)).fetchone()
        return known != (1, 0)
    finally:
        conn.close()
