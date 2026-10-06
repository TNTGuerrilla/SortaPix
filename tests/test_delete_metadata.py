"""Deleting media must match the path format the database actually stores.

Media.Path is always stored with forward slashes (see insert_metadata), so
delete_metadata must apply the same backslash normalisation when it computes
the relative path. Otherwise, on Windows, a file in a subdirectory never
matches and its rows are silently left behind.
"""
import os
import sqlite3

import pytest

from database import db


@pytest.fixture
def scratch_db(tmp_path, monkeypatch):
    """A fresh database with two known rows, so tests never touch the live one
    and never depend on whatever happens to be in a real library."""
    target = tmp_path / "metadata.db"
    monkeypatch.setattr(db, "DB_PATH", str(target))
    db.init_db()

    conn = sqlite3.connect(str(target))
    conn.execute(
        "INSERT INTO Media (Path, Modified, Size) VALUES (?, ?, ?)",
        ("sample.jpg", 1000.0, 123),
    )
    conn.execute(
        "INSERT INTO Media (Path, Modified, Size) VALUES (?, ?, ?)",
        ("holiday/beach.jpg", 1000.0, 456),
    )
    conn.commit()
    conn.close()

    return str(target)


def media_paths(database):
    conn = sqlite3.connect(database)
    rows = [r[0] for r in conn.execute("SELECT Path FROM Media")]
    conn.close()
    return rows


def test_deletes_a_file_in_a_subdirectory(scratch_db):
    target = "holiday/beach.jpg"

    db.delete_metadata(os.path.join(db.PERMANENT_MEDIA_DIR, *target.split("/")))

    assert target not in media_paths(scratch_db), (
        f"{target} survived deletion, so its rows are orphaned"
    )


def test_deletes_a_file_at_the_top_level(scratch_db):
    target = "sample.jpg"

    db.delete_metadata(os.path.join(db.PERMANENT_MEDIA_DIR, target))

    assert target not in media_paths(scratch_db)


def test_unknown_file_leaves_the_database_alone(scratch_db):
    before = media_paths(scratch_db)

    db.delete_metadata(os.path.join(db.PERMANENT_MEDIA_DIR, "no-such-file.jpg"))

    assert media_paths(scratch_db) == before


def test_deletes_when_given_a_media_relative_path(scratch_db):
    """The delete endpoint passes the path in the form the database stores it,
    not an absolute one, so a bare name has to work."""
    target = "sample.jpg"

    db.delete_metadata(target)

    assert target not in media_paths(scratch_db), (
        "a media-relative path was resolved against the working directory, "
        "so the row was never found"
    )


def test_deletes_a_subdirectory_file_given_a_media_relative_path(scratch_db):
    target = "holiday/beach.jpg"

    db.delete_metadata(target)

    assert target not in media_paths(scratch_db)
