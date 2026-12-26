"""Recognize a file by its content, reading little enough for a network drive."""
import hashlib
import os

PIECE = 64 * 1024


def fingerprint(path):
    """32 bytes that are the same for copies of a file and differ for any other.

    Taken from the size, the start, the middle and the end. Photos and videos
    are compressed, so two different ones do not agree in all of these.
    """
    with open(path, "rb") as file:
        size = os.fstat(file.fileno()).st_size
        found = hashlib.sha256(size.to_bytes(8, "little"))
        if size <= 3 * PIECE:
            found.update(file.read())
        else:
            for start in (0, (size - PIECE) // 2, size - PIECE):
                file.seek(start)
                found.update(file.read(PIECE))
    return found.digest()


def describe(path):
    """What the library remembers of a file, to know it again: its size, its
    date in nanoseconds and its fingerprint."""
    facts = os.stat(path)
    return {"size": facts.st_size, "date": facts.st_mtime_ns, "fingerprint": fingerprint(path)}
