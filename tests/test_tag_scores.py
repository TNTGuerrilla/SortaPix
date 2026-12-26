"""collect_detections reduces Ultralytics results to one score per label.

Fake result objects stand in for the model, so this runs without loading one.
"""
from types import SimpleNamespace

import pytest

from analyzer.tag_scores import DETECTOR_LINE, collect_detections, merge_scores, to_confidence
from utils import tag_policy

LABELS = {"Cat": "cat", "Bed": "bed"}


@pytest.fixture(autouse=True)
def no_strict_tags(monkeypatch):
    monkeypatch.setattr(tag_policy, "_overrides", {})


def box(cls, conf):
    return SimpleNamespace(cls=cls, conf=conf)


def result(*boxes):
    return SimpleNamespace(names={0: "Person", 1: "Cat", 2: "Bed"}, boxes=list(boxes))


@pytest.fixture(autouse=True)
def scratch_people(monkeypatch, tmp_path):
    """Analyzing a photo saves the faces in it, which are not for this library."""
    import utils.image

    monkeypatch.setattr(utils.image, "PEOPLE_DIR", str(tmp_path))


def test_keeps_the_highest_confidence_per_tag():
    scores = collect_detections([result(box(1, 0.4), box(1, 0.7), box(2, 0.3))], LABELS)
    assert scores == {"cat": to_confidence("cat", 0.7), "bed": to_confidence("bed", 0.3)}


def test_a_class_without_a_tag_is_left_out():
    """Faces are handled by the face models, so "person" is never a tag."""
    assert collect_detections([result(box(0, 0.99))], LABELS) == {}


def test_merges_into_existing_scores_across_calls():
    """Videos call this once per frame, keeping the best score seen."""
    scores = {"blurry": 1.0, "cat": 0.9}
    collect_detections([result(box(1, 0.5))], LABELS, scores)
    collect_detections([result(box(2, 0.6))], LABELS, scores)
    assert scores == {"blurry": 1.0, "cat": 0.9, "bed": to_confidence("bed", 0.6)}


def test_merge_keeps_the_better_score():
    scores = {"cat": 0.6, "bed": 0.9}
    merge_scores(scores, {"cat": 0.8, "bed": 0.7, "moon": 0.5})
    assert scores == {"cat": 0.8, "bed": 0.9, "moon": 0.5}


@pytest.mark.parametrize("strict", [None, 0.7])
def test_a_detection_is_shown_from_the_line_up(monkeypatch, strict):
    monkeypatch.setattr(tag_policy, "_overrides", {"cat": strict} if strict else {})
    at = [to_confidence("cat", detected) for detected in (0.1, DETECTOR_LINE - 0.001, DETECTOR_LINE, 0.5, 1.0)]
    assert at == sorted(at) and at[-1] == pytest.approx(1.0)
    assert [tag_policy.is_displayed("cat", score, "ai") for score in at] == [False, False, True, True, True]
    assert at[0] >= tag_policy.STORE_FLOOR  # found by searching for it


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
def test_the_detector_and_the_tagger_both_name_things(categorize, sample_photo):
    """The detector does not know what a tractor is."""
    from analyzer.media_frames import load_oriented_bgr

    path = sample_photo("tractor.jpg")
    detected = categorize.detect_objects(load_oriented_bgr(path))
    assert "wheel" in detected or "tire" in detected
    assert "tractor" not in detected
    assert categorize.analyze_image(path)["objects"]["tractor"] >= 0.5


@pytest.mark.slow
def test_tags_do_not_depend_on_description_search(categorize, sample_photo, monkeypatch):
    monkeypatch.setattr(categorize.embeddings, "image_model_if_ready", lambda: None)
    metadata = categorize.analyze_image(sample_photo("tractor.jpg"))
    assert "tractor" in metadata["objects"] and "embeddings" not in metadata


@pytest.mark.slow
def test_a_blur_in_which_nothing_is_detected_gets_no_guesses(categorize, tmp_path):
    import cv2
    import numpy as np

    path = tmp_path / "blur.png"
    ramp = np.linspace(60, 160, 640).astype(np.uint8)
    cv2.imwrite(str(path), np.dstack([np.tile(ramp, (480, 1))] * 3))
    assert categorize.analyze_image(str(path))["objects"] == {"blurry": 1.0}


@pytest.mark.slow
def test_the_labels_must_fit_the_detector(categorize, tmp_path, monkeypatch):
    """A class under another name would be dropped without a word."""
    labels = tmp_path / "labels.json"
    labels.write_text('{"Cat": "cat", "Earring": "earring"}', encoding="utf-8")
    monkeypatch.setattr(categorize, "LABELS_PATH", str(labels))
    with pytest.raises(RuntimeError, match="Earring"):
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
def test_load_yolo_refuses_when_the_download_fails(categorize, monkeypatch):
    def explode(url, path, sha256):
        raise OSError("offline")

    monkeypatch.setattr(categorize, "download_if_missing", explode)

    with pytest.raises(RuntimeError, match="could not be downloaded: offline"):
        categorize._load_yolo()


def test_tagging_does_not_need_clip():
    """It installs from GitHub and needs Git, so nothing may depend on it."""
    import subprocess
    import sys

    script = ("import sys; sys.modules['clip'] = None; from analyzer import categorize as c; import numpy as np; "
              "model, labels = c._load_yolo(); model(np.zeros((64, 64, 3), dtype=np.uint8), verbose=False); "
              "print('fine')")
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120)
    assert result.stdout.splitlines()[-1:] == ["fine"], result.stderr
