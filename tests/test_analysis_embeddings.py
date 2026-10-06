"""Embeddings flow from analysis into storage, and analysis activity is visible."""
import sqlite3

import cv2
import numpy as np
import pytest

from analyzer import activity
from analyzer.media_frames import iter_video_frames, load_oriented_bgr
from database import db


def test_activity_counts_nested_and_failed_runs():
    assert not activity.is_busy()
    with activity.analysis_running():
        with activity.analysis_running():
            assert activity.is_busy()
        assert activity.is_busy()
    assert not activity.is_busy()
    with pytest.raises(ValueError):
        with activity.analysis_running():
            raise ValueError("boom")
    assert not activity.is_busy()


def write_video(path, seconds, fps=10):
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (64, 48))
    for _ in range(seconds * fps):
        writer.write(np.full((48, 64, 3), 128, dtype=np.uint8))
    writer.release()


def test_video_frames_are_sampled_every_interval(tmp_path):
    path = tmp_path / "v.mp4"
    write_video(path, seconds=12)
    seconds = [sec for sec, frame in iter_video_frames(str(path), 5)]
    assert seconds == [0, 5, 10]


def test_oriented_image_loads_as_bgr(tmp_path):
    path = tmp_path / "a.jpg"
    cv2.imwrite(str(path), np.full((10, 20, 3), (255, 0, 0), dtype=np.uint8))  # blue in BGR
    image = load_oriented_bgr(str(path))
    assert image.shape == (10, 20, 3)
    assert image[5, 10, 0] > 200 and image[5, 10, 2] < 50


@pytest.fixture
def scratch_db(tmp_path, monkeypatch):
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    database = tmp_path / "metadata.db"
    monkeypatch.setattr(db, "DB_PATH", str(database))
    monkeypatch.setattr(db, "PERMANENT_MEDIA_DIR", str(media_dir))
    db.init_db()
    return {"db": str(database), "media": media_dir}


def test_insert_metadata_stores_embeddings_and_keeps_old_ones_when_absent(scratch_db):
    path = scratch_db["media"] / "a.jpg"
    path.write_bytes(b"x" * 2048)
    vector = np.array([1.0, 0.0], dtype=np.float32)
    db.insert_metadata(str(path), {"objects": {}, "embeddings": {"model": "m1", "frames": [(0.0, vector)]}})
    assert db.embedding_counts("m1") == (1, 1)

    # A re-analysis while the embedding model is not ready must not erase them.
    db.insert_metadata(str(path), {"objects": {}})
    assert db.embedding_counts("m1") == (1, 1)


@pytest.mark.slow
def test_analyze_image_includes_an_embedding(categorize, sample_photo):
    from analyzer import embeddings
    from analyzer.registry import models

    models.get(embeddings.REGISTRY_NAME, timeout=600)
    metadata = categorize.analyze_image(sample_photo("desk.jpg"))
    stored = metadata["embeddings"]
    assert stored["model"] == embeddings.current_model_name()
    assert [sec for sec, _ in stored["frames"]] == [0.0]
    assert stored["frames"][0][1].shape == (768,)


@pytest.mark.slow
def test_analysis_still_tags_when_the_embedding_model_is_unavailable(categorize, monkeypatch, sample_photo):
    from analyzer import embeddings

    monkeypatch.setattr(embeddings, "image_model_if_ready", lambda: None)
    metadata = categorize.analyze_image(sample_photo("desk.jpg"))
    assert "embeddings" not in metadata
    assert metadata["objects"], "tagging must not depend on the embedding model"
