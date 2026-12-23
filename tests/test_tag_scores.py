"""collect_detections reduces Ultralytics results to one score per label.

Fake result objects stand in for the model, so this runs without loading one.
"""
from types import SimpleNamespace

import pytest

from analyzer.tag_scores import collect_detections


def box(cls, conf):
    return SimpleNamespace(cls=cls, conf=conf)


def result(*boxes):
    return SimpleNamespace(names={0: "person", 1: "cat", 2: "bed"}, boxes=list(boxes))


def test_keeps_the_highest_confidence_per_label():
    scores = collect_detections([result(box(1, 0.4), box(1, 0.7), box(2, 0.3))])
    assert scores == {"cat": pytest.approx(0.7), "bed": pytest.approx(0.3)}


def test_person_is_left_out():
    """Faces are handled by the face models, so "person" is never a tag."""
    assert collect_detections([result(box(0, 0.99))]) == {}


def test_merges_into_existing_scores_across_calls():
    """Videos call this once per frame, keeping the best score seen."""
    scores = {"blurry": 1.0, "cat": 0.8}
    collect_detections([result(box(1, 0.5))], scores)
    collect_detections([result(box(2, 0.6))], scores)
    assert scores == {"blurry": 1.0, "cat": 0.8, "bed": pytest.approx(0.6)}


@pytest.mark.slow
def test_analyze_image_returns_scored_maps(categorize, sample_photo):
    """The real pipeline hands insert_metadata the scored shape it expects."""
    metadata = categorize.analyze_image(sample_photo("desk.jpg"))
    assert isinstance(metadata["objects"], dict) and metadata["objects"]
    assert all(0.0 < score <= 1.0 for score in metadata["objects"].values())
    assert isinstance(metadata["scenes"], dict)
    assert metadata["object_model"] == categorize.DETECTOR_NAME
    assert metadata["scene_model"] == categorize.SCENE_MODEL_NAME


@pytest.mark.slow
def test_large_videos_are_analyzed_not_skipped(categorize, tmp_path, monkeypatch):
    """No size cap: a large video must still get a row, not vanish from the
    library because analyze_video returned nothing."""
    import cv2
    import numpy as np

    path = tmp_path / "long.mp4"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10, (160, 120))
    for _ in range(30):
        writer.write(np.full((120, 160, 3), 128, dtype=np.uint8))
    writer.release()

    real_getsize = categorize.os.path.getsize
    monkeypatch.setattr(categorize.os.path, "getsize",
                        lambda p: 5 * 2**30 if str(p) == str(path) else real_getsize(p))

    metadata = categorize.analyze_video(str(path))
    assert metadata, "a large video was skipped"
    assert metadata["object_model"] == categorize.DETECTOR_NAME


@pytest.mark.slow
def test_detector_is_yoloe_26s(categorize):
    from ultralytics import YOLOE

    assert categorize.DETECTOR_NAME == "yoloe-26s"
    assert isinstance(categorize.get_yolo(), YOLOE)


@pytest.mark.slow
def test_load_yolo_refuses_when_the_vocabulary_is_missing(categorize, tmp_path, monkeypatch):
    """No bare-model fallback: a bare YOLOE detects nothing under its placeholder
    names, so a missing vocabulary must stop analysis rather than run silently."""
    monkeypatch.setattr(categorize, "VOCAB_PATH", str(tmp_path / "missing.json"))
    monkeypatch.setattr(categorize, "custom_vocab", [])

    with pytest.raises(RuntimeError, match="build_vocabulary"):
        categorize._load_yolo()


@pytest.mark.slow
def test_analyze_video_propagates_a_detector_failure(categorize, tmp_path, monkeypatch):
    """A detector failure must not be swallowed for videos. If get_yolo() ran
    inside the per-frame try/except that also catches genuine decode errors, a
    broken detector would produce an empty result instead of raising, and the
    video would be silently treated as processed."""
    import cv2
    import numpy as np

    path = tmp_path / "short.mp4"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10, (160, 120))
    for _ in range(10):
        writer.write(np.full((120, 160, 3), 128, dtype=np.uint8))
    writer.release()

    def explode():
        raise RuntimeError("no detector")

    monkeypatch.setattr(categorize, "get_yolo", explode)

    with pytest.raises(RuntimeError, match="no detector"):
        categorize.analyze_video(str(path))


@pytest.mark.slow
def test_load_yolo_refuses_when_encoding_fails(categorize, monkeypatch):
    """Typically YOLOE's one-time text-encoder download failing offline."""
    monkeypatch.setattr(categorize, "custom_vocab", [])

    def explode(weights_path, vocab):
        raise OSError("offline")

    monkeypatch.setattr(categorize.vocab_cache, "load_model_with_vocab", explode)

    with pytest.raises(RuntimeError, match="text encoder") as excinfo:
        categorize._load_yolo()
    assert isinstance(excinfo.value.__cause__, OSError)
    assert "offline" in str(excinfo.value.__cause__)
