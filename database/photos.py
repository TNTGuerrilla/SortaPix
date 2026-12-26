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


def find(media_id):
    """The photo or video with this number, or None. Finds hidden ones and ones
    whose file is gone, but none in a folder that was unticked or removed."""
    if not usable_id(media_id):
        return None
    conn = db._connect()
    try:
        row = conn.execute("SELECT ID, Path, Modified, Fingerprint FROM Media WHERE ID = ? AND Excluded = 0",
                           (media_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return Photo(row[0], row[1], shown_name(row[1]), is_video_path(row[1]), row[2], row[3])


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
