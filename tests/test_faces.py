"""YuNet and SFace: detection, embeddings, and the two ways a face is
embedded again later."""
import cv2
import numpy as np
import pytest

from analyzer import faces


def test_a_box_inside_another_is_the_same_face():
    assert faces.overlap((10, 10, 110, 110), (30, 30, 90, 90)) == 1.0


def test_boxes_far_apart_in_size_are_not_the_same_face():
    assert faces.overlap((0, 0, 300, 300), (100, 100, 140, 140)) == 0.0


def test_separate_boxes_do_not_overlap():
    assert faces.overlap((0, 0, 50, 50), (60, 60, 100, 100)) == 0.0


def test_a_crop_too_small_to_trust_is_not_embedded():
    tiny = np.full((40, 40, 3), 128, dtype=np.uint8)
    assert faces.embed_crop(None, tiny) is None


@pytest.fixture(scope="module")
def models():
    return faces.load()


@pytest.fixture(scope="module")
def found(models, sample_images):
    """(image, face) for every detected face at least MIN_RECOVERABLE_CROP_PX wide."""
    pairs = [(image, face) for image in sample_images.values() for face in models.detect(image)
             if min(face.box[2] - face.box[0], face.box[3] - face.box[1]) >= faces.MIN_RECOVERABLE_CROP_PX]
    if not pairs:
        pytest.skip("no sample photo has a face large enough")
    return pairs


@pytest.mark.slow
def test_detections_are_boxes_in_the_photo_with_unit_embeddings(models, found):
    for image, face in found:
        height, width = image.shape[:2]
        x1, y1, x2, y2 = face.box
        assert x2 > x1 and y2 > y1
        assert x1 < width and y1 < height and x2 > 0 and y2 > 0
        assert face.score >= faces.FACE_CONFIDENCE
        vector = models.embed(image, face)
        assert vector.shape == (faces.EMBEDDING_DIM,)
        assert abs(float(np.linalg.norm(vector)) - 1.0) < 1e-4


@pytest.mark.slow
def test_boxes_come_back_in_the_photos_own_pixels(models, sample_images):
    """Detection runs on a copy shrunk to DETECT_LONG_SIDE. A photo and its
    half-size copy both shrink to that, so their boxes must agree once the
    half-size ones are doubled."""
    for image in sample_images.values():
        if max(image.shape[:2]) < 2 * faces.DETECT_LONG_SIDE:
            continue
        full = [face for face in models.detect(image) if face.score >= 0.85]
        if not full:
            continue
        half = models.detect(cv2.resize(image, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA))
        doubled = [face.box * 2 for face in half]
        for face in full:
            assert any(faces.overlap(face.box, box) >= 0.8 for box in doubled), face.box
        return
    pytest.skip("no large sample photo with a clear face")


@pytest.mark.slow
def test_a_boxed_face_embeds_exactly_as_analysis_does(models, found):
    for image, face in found:
        vector = faces.embed_boxed_face(models, image, face.box)
        assert vector is not None
        assert float(vector @ models.embed(image, face)) > 0.99


@pytest.mark.slow
def test_a_saved_crop_is_recovered_well_enough_to_match(models, found):
    """A tight crop has lost its surroundings, so recovery is close but not
    exact: on real photos the median similarity is about 0.88."""
    similarities = []
    for image, face in found:
        x1, y1, x2, y2 = face.box
        crop = image[max(y1, 0):y2, max(x1, 0):x2]
        vector = faces.embed_crop(models, crop)
        if vector is not None:
            similarities.append(float(vector @ models.embed(image, face)))
    assert similarities, "no crop could be recovered"
    assert np.median(similarities) > 0.8
    assert np.mean(np.array(similarities) > faces.MATCH_THRESHOLD) >= 0.8
