"""MediaEmbedding storage. Every test uses a scratch database."""
import sqlite3

import numpy as np
import pytest

from database import db


@pytest.fixture
def scratch_db(tmp_path, monkeypatch):
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    database = tmp_path / "metadata.db"
    monkeypatch.setattr(db, "DB_PATH", str(database))
    monkeypatch.setattr(db, "PERMANENT_MEDIA_DIR", str(media_dir))
    db.init_db()
    return {"db": str(database), "media": media_dir}


def add_media(scratch, name):
    path = scratch["media"] / name
    path.write_bytes(b"x" * 2048)
    db.insert_metadata(str(path), {"objects": {}})
    conn = sqlite3.connect(scratch["db"])
    media_id = conn.execute("SELECT ID FROM Media WHERE Path = ?", (name,)).fetchone()[0]
    conn.close()
    return media_id


def unit(*values):
    vector = np.array(values, dtype=np.float32)
    return vector / np.linalg.norm(vector)


def test_pack_round_trip_is_normalized_float16():
    blob = db.pack_vector(np.array([3.0, 4.0], dtype=np.float32))
    restored = db.unpack_vector(blob)
    assert restored.dtype == np.float16
    assert restored.astype(np.float32) == pytest.approx([0.6, 0.8], abs=1e-3)


def test_store_replaces_rows_for_that_model_only(scratch_db):
    media = add_media(scratch_db, "a.jpg")
    db.store_embeddings_by_id(media, "m1", [(0.0, unit(1, 0))])
    db.store_embeddings_by_id(media, "m2", [(0.0, unit(0, 1))])
    db.store_embeddings_by_id(media, "m1", [(0.0, unit(1, 1)), (5.0, unit(1, 0))])

    ids, secs, matrix = db.load_embedding_matrix("m1")
    assert ids.tolist() == [media, media]
    assert secs.tolist() == [0.0, 5.0]
    assert matrix.shape == (2, 2)
    assert db.load_embedding_matrix("m2")[0].tolist() == [media]


def test_generation_changes_on_every_write(scratch_db):
    media = add_media(scratch_db, "a.jpg")
    before = db.embedding_generation()
    db.store_embeddings_by_id(media, "m1", [(0.0, unit(1, 0))])
    after_store = db.embedding_generation()
    db.delete_embeddings_except("other")
    assert before < after_store < db.embedding_generation()


def test_delete_except_keeps_only_the_current_model(scratch_db):
    media = add_media(scratch_db, "a.jpg")
    db.store_embeddings_by_id(media, "old", [(0.0, unit(1, 0))])
    db.store_embeddings_by_id(media, "new", [(0.0, unit(0, 1))])
    assert db.delete_embeddings_except("new") == 1
    assert db.load_embedding_matrix("old")[0].tolist() == []
    assert db.delete_embeddings_except(None) == 1  # off: nothing is kept


def test_missing_and_counts(scratch_db):
    done = add_media(scratch_db, "done.jpg")
    todo = add_media(scratch_db, "todo.jpg")
    db.store_embeddings_by_id(done, "m1", [(0.0, unit(1, 0))])
    assert db.media_missing_embeddings("m1", 10) == [(todo, "todo.jpg")]
    assert db.embedding_counts("m1") == (1, 2)
    assert db.embedding_counts("m2") == (0, 2)


def test_empty_matrix_is_none(scratch_db):
    ids, secs, matrix = db.load_embedding_matrix("nothing")
    assert ids.tolist() == [] and secs.tolist() == [] and matrix is None


def test_rows_go_when_the_media_is_deleted(scratch_db):
    media = add_media(scratch_db, "a.jpg")
    db.store_embeddings_by_id(media, "m1", [(0.0, unit(1, 0))])
    db.delete_metadata("a.jpg")
    assert db.load_embedding_matrix("m1")[0].tolist() == []


def test_path_and_id_lookups(scratch_db):
    a = add_media(scratch_db, "a.jpg")
    b = add_media(scratch_db, "b.jpg")
    assert db.media_paths_by_id([b, a, 999]) == {a: "a.jpg", b: "b.jpg"}
    assert db.media_ids_for_paths(["a.jpg", "missing.jpg"]) == {a}
    assert db.media_ids_for_paths([]) == set()


def test_deleting_media_bumps_the_generation(scratch_db):
    """Otherwise the index keeps a deleted photo's vectors until the next write."""
    media = add_media(scratch_db, "a.jpg")
    db.store_embeddings_by_id(media, "m1", [(0.0, unit(1, 0))])
    before = db.embedding_generation()
    db.delete_metadata("a.jpg")
    assert db.embedding_generation() > before


def test_cleanup_of_invalid_paths_cascades_and_bumps_the_generation(scratch_db):
    good = add_media(scratch_db, "good.jpg")
    conn = sqlite3.connect(scratch_db["db"])
    bad = conn.execute("INSERT INTO Media (Path, Modified, Size) VALUES ('..\\bad.jpg', 0, 1)").lastrowid
    conn.execute("INSERT INTO Color (Description) VALUES ('red')")
    conn.execute("INSERT INTO MediaXREFColor (Media_ID_FKey, Color_ID_FKey) VALUES (?, 1)", (bad,))
    conn.commit()
    conn.close()
    db.store_embeddings_by_id(bad, "m1", [(0.0, unit(1, 0))])
    db.store_embeddings_by_id(good, "m1", [(0.0, unit(0, 1))])
    before = db.embedding_generation()

    db.cleanup_invalid_paths()

    assert db.embedding_generation() > before
    assert db.load_embedding_matrix("m1")[0].tolist() == [good]
    conn = sqlite3.connect(scratch_db["db"])
    assert conn.execute("SELECT COUNT(*) FROM MediaXREFColor").fetchone()[0] == 0
    conn.close()


def test_storing_for_deleted_media_is_refused(scratch_db):
    """The indexer may embed a photo that is deleted meanwhile; no orphan rows."""
    media = add_media(scratch_db, "a.jpg")
    db.delete_metadata("a.jpg")
    with pytest.raises(sqlite3.IntegrityError):
        db.store_embeddings_by_id(media, "m1", [(0.0, unit(1, 0))])
    assert db.load_embedding_matrix("m1")[0].tolist() == []


def test_counts_ignore_orphan_rows(scratch_db):
    media = add_media(scratch_db, "a.jpg")
    db.store_embeddings_by_id(media, "m1", [(0.0, unit(1, 0))])
    conn = sqlite3.connect(scratch_db["db"])  # foreign keys off: an old orphan
    conn.execute("INSERT INTO MediaEmbedding (Media_ID_FKey, Model, Frame_Sec, Vector) VALUES (999, 'm1', 0, ?)",
                 (db.pack_vector(unit(1, 0)),))
    conn.commit()
    conn.close()
    assert db.embedding_counts("m1") == (1, 1)
