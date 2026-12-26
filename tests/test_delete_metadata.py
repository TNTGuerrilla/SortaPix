"""Deleting media must find its row, whatever folder the file is in."""
import os
import sqlite3

import pytest

from conftest import at
from database import db, folders


@pytest.fixture
def scratch_db(tmp_path, monkeypatch):
    """A fresh database with two known rows, so tests never touch the live one
    and never depend on whatever happens to be in a real library."""
    target = tmp_path / "metadata.db"
    monkeypatch.setattr(db, "DB_PATH", str(target))
    db.init_db()
    (tmp_path / "media").mkdir()
    folders.add(tmp_path / "media")

    conn = sqlite3.connect(str(target))
    conn.execute(
        "INSERT INTO Media (Path, Modified, Size) VALUES (?, ?, ?)",
        (at("sample.jpg"), 1000.0, 123),
    )
    conn.execute(
        "INSERT INTO Media (Path, Modified, Size) VALUES (?, ?, ?)",
        (at("holiday/beach.jpg"), 1000.0, 456),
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
    target = at("holiday/beach.jpg")

    db.delete_metadata(target)

    assert target not in media_paths(scratch_db), (
        f"{target} survived deletion, so its rows are orphaned"
    )


def test_deletes_a_file_at_the_top_level(scratch_db):
    target = at("sample.jpg")

    db.delete_metadata(target)

    assert target not in media_paths(scratch_db)


def test_unknown_file_leaves_the_database_alone(scratch_db):
    before = media_paths(scratch_db)

    db.delete_metadata(at("no-such-file.jpg"))

    assert media_paths(scratch_db) == before


def test_deletes_a_file_whose_path_is_written_another_way(scratch_db):
    target = at("holiday/beach.jpg")

    db.delete_metadata(os.path.join(at("holiday"), "..", "holiday", "beach.jpg"))

    assert target not in media_paths(scratch_db)
