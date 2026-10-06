"""Background back-fill, with fake embeddings so no model loads."""
import asyncio
import sqlite3

import cv2
import numpy as np
import pytest

from analyzer import activity, embeddings
from backend import embedding_indexer as indexer
from database import db


@pytest.fixture
def library(tmp_path, monkeypatch):
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "metadata.db"))
    monkeypatch.setattr(db, "PERMANENT_MEDIA_DIR", str(media_dir))
    db.init_db()
    indexer._failed_ids.clear()

    monkeypatch.setattr(embeddings, "current_model_name", lambda: "fake-model")
    monkeypatch.setattr(embeddings, "active_model_name", lambda: "fake-model")
    monkeypatch.setattr(embeddings, "image_model_if_ready", lambda: {"name": "fake-model"})
    monkeypatch.setattr(embeddings, "embed_image",
                        lambda frame, loaded=None: np.array([1.0, 0.0], dtype=np.float32))
    return media_dir


def add_photo(media_dir, name, valid=True):
    path = media_dir / name
    if valid:
        cv2.imwrite(str(path), np.full((16, 16, 3), 120, dtype=np.uint8))
    else:
        path.write_bytes(b"not an image" * 200)
    db.insert_metadata(str(path), {"objects": {}})


def test_embeds_media_missing_an_embedding(library):
    add_photo(library, "a.jpg")
    add_photo(library, "b.jpg")
    assert indexer.index_batch(media_root=str(library)) == 2
    assert db.embedding_counts("fake-model") == (2, 2)
    assert indexer.index_batch(media_root=str(library)) == 0


def test_respects_the_batch_limit(library):
    for i in range(5):
        add_photo(library, f"{i}.jpg")
    assert indexer.index_batch(limit=2, media_root=str(library)) == 2


def test_does_nothing_while_analysis_runs(library):
    add_photo(library, "a.jpg")
    with activity.analysis_running():
        assert indexer.index_batch(media_root=str(library)) == 0
    assert db.embedding_counts("fake-model") == (0, 1)


def test_does_nothing_when_search_is_off(library, monkeypatch):
    monkeypatch.setattr(embeddings, "active_model_name", lambda: None)
    add_photo(library, "a.jpg")
    assert indexer.index_batch(media_root=str(library)) == 0


def test_indexes_under_the_loaded_model_not_the_live_setting(library, monkeypatch):
    """A live Settings change must not mislabel vectors from the still-loaded model."""
    monkeypatch.setattr(embeddings, "image_model_if_ready", lambda: {"name": "old-model"})
    monkeypatch.setattr(embeddings, "current_model_name", lambda: "new-model")
    add_photo(library, "a.jpg")
    assert indexer.index_batch(media_root=str(library)) == 1
    assert db.embedding_counts("old-model") == (1, 1)
    assert db.embedding_counts("new-model") == (0, 1)


def test_unreadable_file_is_skipped_for_the_rest_of_the_run(library, capsys):
    add_photo(library, "bad.jpg", valid=False)
    add_photo(library, "good.jpg")
    assert indexer.index_batch(media_root=str(library)) == 1
    assert "bad.jpg" in capsys.readouterr().out
    assert indexer.index_batch(media_root=str(library)) == 0  # not retried every round


def test_status_reports_progress_and_errors(library, monkeypatch):
    add_photo(library, "a.jpg")
    add_photo(library, "b.jpg")
    indexer.index_batch(limit=1, media_root=str(library))
    monkeypatch.setattr(embeddings, "image_model_failure", lambda: None)
    monkeypatch.setattr(embeddings, "text_model_error", lambda: RuntimeError("no download"))
    monkeypatch.setattr(embeddings, "text_model_loading", lambda: False)
    assert indexer.status() == {"enabled": True, "model": "fake-model", "indexed": 1,
                                "total": 2, "error": "no download", "starting": False}
    monkeypatch.setattr(embeddings, "text_model_loading", lambda: True)
    assert indexer.status()["starting"] is True
    monkeypatch.setattr(embeddings, "active_model_name", lambda: None)
    assert indexer.status() == {"enabled": False}


def test_locked_database_is_retried_not_marked_failed(library, monkeypatch):
    add_photo(library, "a.jpg")
    real_store = db.store_embeddings_by_id
    calls = []

    def flaky(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real_store(*args, **kwargs)

    monkeypatch.setattr(db, "store_embeddings_by_id", flaky)

    assert indexer.index_batch(media_root=str(library)) == 0
    media_id = db.media_missing_embeddings("fake-model", 1)[0][0]
    assert media_id not in indexer._failed_ids

    assert indexer.index_batch(media_root=str(library)) == 1
    assert db.embedding_counts("fake-model") == (1, 1)


def test_run_indexer_drops_other_models_then_indexes(library, monkeypatch):
    add_photo(library, "a.jpg")
    media_id = db.media_missing_embeddings("fake-model", 1)[0][0]
    db.store_embeddings_by_id(media_id, "old-model", [(0.0, np.array([0.0, 1.0], np.float32))])
    monkeypatch.setattr(indexer, "index_batch", lambda **kw: 0)

    async def stop(_seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(indexer.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(indexer.run_indexer())
    assert db.embedding_counts("old-model") == (0, 1)


def test_media_deleted_while_embedding_is_skipped_quietly(library, monkeypatch, capsys):
    add_photo(library, "gone.jpg")
    add_photo(library, "kept.jpg")
    real_embed = embeddings.embed_image
    deleted = []

    def embed_then_delete(frame, loaded=None):
        if not deleted:
            deleted.append(True)
            db.delete_metadata(str(library / "gone.jpg"))
        return real_embed(frame, loaded)

    monkeypatch.setattr(embeddings, "embed_image", embed_then_delete)
    capsys.readouterr()
    assert indexer.index_batch(media_root=str(library)) == 1
    assert not indexer._failed_ids
    assert "ERROR" not in capsys.readouterr().out
    assert db.embedding_counts("fake-model") == (1, 1)


def test_a_failed_startup_cleanup_does_not_stop_the_indexer(library, monkeypatch):
    add_photo(library, "a.jpg")
    media_id = db.media_missing_embeddings("fake-model", 1)[0][0]
    db.store_embeddings_by_id(media_id, "old-model", [(0.0, np.array([0.0, 1.0], np.float32))])
    real_delete = db.delete_embeddings_except
    deletes, rounds = [], []

    def flaky_delete(model):
        deletes.append(model)
        if len(deletes) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real_delete(model)

    monkeypatch.setattr(db, "delete_embeddings_except", flaky_delete)
    monkeypatch.setattr(indexer, "index_batch", lambda **kw: rounds.append(kw) or 0)

    async def sleep(_seconds):
        if len(rounds) >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(indexer.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(indexer.run_indexer())
    assert len(rounds) == 2          # kept indexing after the failed cleanup
    assert len(deletes) == 2         # and retried the cleanup on a later round
    assert db.embedding_counts("old-model") == (0, 1)


def test_a_video_is_interrupted_between_frames_and_not_stored(library, monkeypatch):
    import threading

    (library / "clip.mp4").write_bytes(b"x" * 2048)
    db.insert_metadata(str(library / "clip.mp4"), {"objects": {}})
    stop = threading.Event()
    embedded = []

    def frames(path, interval):
        for sec in range(0, 100, interval):
            if sec == 10:
                stop.set()  # shutdown arrives mid-video
            yield sec, np.zeros((4, 4, 3), np.uint8)

    monkeypatch.setattr(indexer, "iter_video_frames", frames)
    monkeypatch.setattr(embeddings, "embed_image",
                        lambda frame, loaded=None: embedded.append(1) or np.array([1.0, 0.0], np.float32))

    assert indexer.index_batch(media_root=str(library), stop=stop) == 0
    assert len(embedded) == 2        # frames 0 and 5, then it stopped
    assert not indexer._failed_ids
    assert db.embedding_counts("fake-model") == (0, 1)


def test_new_analysis_interrupts_a_video(library, monkeypatch):
    (library / "clip.mp4").write_bytes(b"x" * 2048)
    db.insert_metadata(str(library / "clip.mp4"), {"objects": {}})
    busy = []

    def frames(path, interval):
        for sec in range(0, 100, interval):
            if sec == 5:
                busy.append(True)
            yield sec, np.zeros((4, 4, 3), np.uint8)

    monkeypatch.setattr(indexer, "iter_video_frames", frames)
    monkeypatch.setattr(activity, "is_busy", lambda: bool(busy))
    assert indexer.index_batch(media_root=str(library)) == 0
    assert not indexer._failed_ids


def test_run_indexer_stops_its_worker_when_cancelled(library, monkeypatch):
    seen = {}

    def batch(stop=None, **kw):
        seen["stop"] = stop
        return 0

    monkeypatch.setattr(indexer, "index_batch", batch)

    async def stop_now(_seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(indexer.asyncio, "sleep", stop_now)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(indexer.run_indexer())
    assert seen["stop"].is_set()


def test_media_that_cannot_be_embedded_do_not_keep_the_status_line_up(library, monkeypatch):
    add_photo(library, "bad.jpg", valid=False)
    add_photo(library, "good.jpg")
    indexer.index_batch(media_root=str(library))
    monkeypatch.setattr(embeddings, "image_model_failure", lambda: None)
    monkeypatch.setattr(embeddings, "text_model_error", lambda: None)
    monkeypatch.setattr(embeddings, "text_model_loading", lambda: False)
    state = indexer.status()
    assert (state["indexed"], state["total"]) == (1, 1)


def test_retried_cleanup_keeps_the_running_models_rows(library, monkeypatch):
    """A Settings change takes effect at the next restart, so a cleanup retried
    after one must keep the loaded model's rows, not the new setting's."""
    add_photo(library, "a.jpg")
    assert indexer.index_batch(media_root=str(library)) == 1
    monkeypatch.setattr(embeddings, "current_model_name", lambda: "some-other-size")
    assert asyncio.run(indexer._drop_other_models()) is True
    assert db.embedding_counts("fake-model") == (1, 1)


def test_status_survives_a_huge_failed_set(library, monkeypatch):
    """More failed ids than SQLite allows in one IN list must not break /search."""
    add_photo(library, "a.jpg")
    media_id = db.media_missing_embeddings("fake-model", 1)[0][0]
    indexer._failed_ids.update(range(media_id + 1, media_id + 40_001))
    indexer._failed_ids.add(media_id)
    monkeypatch.setattr(embeddings, "image_model_failure", lambda: None)
    monkeypatch.setattr(embeddings, "text_model_error", lambda: None)
    monkeypatch.setattr(embeddings, "text_model_loading", lambda: False)
    state = indexer.status()
    assert (state["indexed"], state["total"]) == (0, 0)
    indexer._failed_ids.clear()


def test_embedded_media_are_scored_for_custom_tags(library, monkeypatch):
    from analyzer import custom_tags

    scored = []
    monkeypatch.setattr(custom_tags, "score_media", lambda media_id: scored.append(media_id) or 0)
    add_photo(library, "a.jpg")
    indexer.index_batch(media_root=str(library))
    assert len(scored) == 1


def test_fully_indexed_ignores_media_that_failed_to_embed(library):
    add_photo(library, "bad.jpg", valid=False)
    add_photo(library, "good.jpg")
    assert indexer.fully_indexed() is False
    indexer.index_batch(media_root=str(library))
    assert indexer.fully_indexed() is True
    add_photo(library, "new.jpg")
    assert indexer.fully_indexed() is False


def test_a_maintenance_failure_does_not_stop_the_indexer(library, monkeypatch):
    from analyzer import custom_tags

    rounds, calls = [], []
    monkeypatch.setattr(indexer, "index_batch", lambda **kw: rounds.append(kw) or 0)

    def broken(library_ready=None):
        calls.append(library_ready)
        raise RuntimeError("maintenance broke")

    monkeypatch.setattr(custom_tags, "maintain", broken)

    async def sleep(_seconds):
        if len(rounds) >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(indexer.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(indexer.run_indexer())
    assert len(rounds) == 2
    assert calls == [True, True]  # an empty library is fully indexed


def test_a_stack_maintenance_failure_does_not_stop_the_indexer(library, monkeypatch):
    from analyzer import stacking

    rounds, calls = [], []
    monkeypatch.setattr(indexer, "index_batch", lambda **kw: rounds.append(kw) or 0)

    def broken(library_ready=None):
        calls.append(library_ready)
        raise RuntimeError("stack maintenance broke")

    monkeypatch.setattr(stacking, "maintain", broken)

    async def sleep(_seconds):
        if len(rounds) >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(indexer.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(indexer.run_indexer())
    assert len(rounds) == 2
    assert calls == [True, True]  # an empty library is fully indexed


def test_a_progress_check_failure_does_not_stop_the_indexer(library, monkeypatch):
    from analyzer import custom_tags, stacking

    rounds, tag_calls, stack_calls = [], [], []
    monkeypatch.setattr(indexer, "index_batch", lambda **kw: rounds.append(kw) or 0)

    def broken():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(indexer, "fully_indexed", broken)
    monkeypatch.setattr(custom_tags, "maintain", lambda library_ready=None: tag_calls.append(library_ready))
    monkeypatch.setattr(stacking, "maintain", lambda library_ready=None: stack_calls.append(library_ready) or 0)

    async def sleep(_seconds):
        if len(rounds) >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(indexer.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(indexer.run_indexer())
    assert len(rounds) == 2
    assert tag_calls == [False, False]
    assert stack_calls == [False, False]


def test_a_custom_tag_failure_does_not_stop_indexing(library, monkeypatch):
    from analyzer import custom_tags

    def boom(media_id):
        raise RuntimeError("custom tags broke")

    monkeypatch.setattr(custom_tags, "score_media", boom)
    add_photo(library, "a.jpg")
    add_photo(library, "b.jpg")
    assert indexer.index_batch(media_root=str(library)) == 2
