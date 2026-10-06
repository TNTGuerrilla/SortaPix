import sqlite3

import numpy as np
import pytest

from backend import similar
from database import db, stack_store

MODEL = "test-model"


@pytest.fixture
def scratch_db(tmp_path, monkeypatch):
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "metadata.db"))
    monkeypatch.setattr(db, "PERMANENT_MEDIA_DIR", str(media_dir))
    db.init_db()
    from analyzer import semantic_index
    monkeypatch.setattr(similar, "_model", lambda: MODEL)
    monkeypatch.setattr(semantic_index, "index", semantic_index.SemanticIndex())
    return media_dir


def add(name, modified, vector=None):
    conn = sqlite3.connect(db.DB_PATH)
    cur = conn.execute("INSERT INTO Media (Path, Modified, Size) VALUES (?, ?, 1)", (name, modified))
    conn.commit()
    media_id = cur.lastrowid
    conn.close()
    if vector is not None:
        v = np.array(vector, dtype=np.float32)
        db.store_embeddings_by_id(media_id, MODEL, [(0.0, v / np.linalg.norm(v))])
    return media_id


def test_similar_page_ranks_and_excludes_the_source_stack(scratch_db):
    src = add("src.jpg", 1.0, [1, 0, 0])
    mate = add("mate.jpg", 2.0, [1, 0, 0])
    near = add("near.jpg", 3.0, [0.9, 0.1, 0])
    far = add("far.jpg", 4.0, [0, 0, 1])
    stack_store.stack_together([src, mate])
    status, groups = similar.similar_page("src.jpg")
    assert status is None
    assert groups[0]["date"] == similar.SOURCE_LABEL and groups[0]["paths"] == ["src.jpg"]
    assert groups[0]["stacks"] == {"src.jpg": ["mate.jpg"]}
    assert groups[1]["paths"] == ["near.jpg", "far.jpg"]


def test_similar_status_messages(scratch_db, monkeypatch):
    add("plain.jpg", 1.0)
    assert similar.similar_page("plain.jpg")[0] == similar.NOT_INDEXED
    assert similar.similar_page("missing.jpg")[0] == similar.NOT_IN_LIBRARY
    monkeypatch.setattr(similar, "_model", lambda: None)
    assert similar.similar_page("plain.jpg")[0] == similar.SEARCH_OFF


def test_similar_lazy_offsets_count_the_source_tile(scratch_db):
    add("src.jpg", 1.0, [1, 0, 0])
    for i in range(5):
        add(f"m{i}.jpg", 10.0 + i, [1, 0.1 * (i + 1), 0])
    first = similar.similar_lazy("src.jpg", offset=1, limit=2)
    rest = similar.similar_lazy("src.jpg", offset=3, limit=10)
    got = [p for g in first + rest for p in g["paths"]]
    assert got == ["m0.jpg", "m1.jpg", "m2.jpg", "m3.jpg", "m4.jpg"]


def test_source_tile_uses_the_stored_path_not_the_query(scratch_db):
    """The query can name the photo by an absolute path; the source tile
    must still show the library's own relative path, like every other tile."""
    import os
    src = add("sub/src.jpg", 1.0, [1, 0, 0])
    mate = add("sub/mate.jpg", 2.0, [1, 0, 0])
    add("near.jpg", 3.0, [0.9, 0.1, 0])
    stack_store.stack_together([src, mate])
    status, groups = similar.similar_page(os.path.join(db.PERMANENT_MEDIA_DIR, "sub", "src.jpg"))
    assert status is None
    assert groups[0]["paths"] == ["sub/src.jpg"]
    assert groups[0]["stacks"] == {"sub/src.jpg": ["sub/mate.jpg"]}
