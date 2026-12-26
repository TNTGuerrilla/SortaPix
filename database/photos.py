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
    """The photo or video with this number, or None."""
    if not usable_id(media_id):
        return None
    conn = db._connect()
    try:
        row = conn.execute("SELECT ID, Path, Modified, Fingerprint FROM Media WHERE ID = ?", (media_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return Photo(row[0], row[1], shown_name(row[1]), is_video_path(row[1]), row[2], row[3])
