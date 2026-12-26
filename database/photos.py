"""One photo or video of the library, by its number."""
import os
from dataclasses import dataclass

from analyzer.media_frames import is_video_path
from database import db


@dataclass(frozen=True)
class Photo:
    id: int
    path: str  # of the file, in full
    name: str
    video: bool
    modified: float
    fingerprint: bytes | None


def shown_name(path):
    return os.path.basename(path)


def usable_id(value):
    """Whether `value` can be a photo's number. SQLite integers are 64-bit, and
    a larger one would raise OverflowError deep in a query."""
    return type(value) is int and 0 < value < 2 ** 63


_COLUMNS = "Media.ID, Path, Modified, Fingerprint"
_HIDDEN = "Media.ID IN (SELECT Media_ID_FKey FROM HiddenMedia WHERE Hidden_For = 0)"


def _photo(row):
    return Photo(row[0], row[1], shown_name(row[1]), is_video_path(row[1]), row[2], row[3])


def find(media_id):
    """The photo or video with this number, or None. Finds hidden ones and ones
    whose file is gone, but none in a folder that was unticked or removed."""
    if not usable_id(media_id):
        return None
    conn = db._connect()
    try:
        row = conn.execute(f"SELECT {_COLUMNS} FROM Media WHERE ID = ? AND Excluded = 0", (media_id,)).fetchone()
    finally:
        conn.close()
    return _photo(row) if row else None


def hide(ids):
    """Take photos out of view for everyone. Returns how many were not hidden
    yet, and how many others of their stacks are still shown."""
    chosen = [(media_id,) for media_id in dict.fromkeys(ids) if usable_id(media_id)]
    conn = db._connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        before = conn.total_changes
        conn.executemany("""
            INSERT OR IGNORE INTO HiddenMedia (Media_ID_FKey) SELECT ID FROM Media WHERE ID = ? AND Excluded = 0
        """, chosen)
        hidden = conn.total_changes - before
        others = set()
        for one in chosen:
            others.update(row[0] for row in conn.execute("""
                SELECT ID FROM ShownMedia WHERE Stack_ID = (SELECT Stack_ID FROM Media WHERE ID = ?)
            """, one))
        conn.commit()
        return hidden, len(others)
    finally:
        conn.close()


def restore(ids):
    """Undo hide. Returns how many were hidden."""
    conn = db._connect()
    try:
        before = conn.total_changes
        conn.executemany("DELETE FROM HiddenMedia WHERE Media_ID_FKey = ? AND Hidden_For = 0",
                         [(media_id,) for media_id in ids if usable_id(media_id)])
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


def hidden(limit):
    """(photos hidden for everyone, the last hidden first, how many there are).
    Not those in unticked folders, which come back by ticking the folder."""
    return _some(f"Excluded = 0 AND {_HIDDEN}",
                 "(SELECT rowid FROM HiddenMedia WHERE Media_ID_FKey = Media.ID AND Hidden_For = 0) DESC", limit)


def missing(limit):
    """The same for photos whose file is gone, without the hidden ones."""
    return _some(f"Excluded = 0 AND Missing_Since IS NOT NULL AND NOT {_HIDDEN}",
                 "Missing_Since DESC, Media.ID DESC", limit)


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


def sizes(paths):
    """How many bytes each of these files had when it was analyzed."""
    paths, found = list(paths), []
    conn = db._connect()
    try:
        for i in range(0, len(paths), db.ID_CHUNK):
            chunk = paths[i:i + db.ID_CHUNK]
            found += [row[0] for row in conn.execute(
                f"SELECT Size FROM Media WHERE Path IN ({','.join('?' * len(chunk))})", chunk) if row[0]]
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
