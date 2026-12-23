"""YuNet and SFace: detection, embeddings, and the two ways a face is
embedded again later."""
import threading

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


def test_partly_overlapping_boxes_score_between_none_and_all():
    assert 0.0 < faces.overlap((0, 0, 100, 100), (50, 0, 150, 100)) < 1.0


class StubModels:
    """Returns fixed detections, and the chosen face itself as its embedding."""

    def __init__(self, *found):
        self.found = [faces.Face(box=np.array(box), score=score, row=None) for box, score in found]

    def detect(self, image, min_score):
        return [face for face in self.found if face.score >= min_score]

    def embed(self, image, face):
        return face


def test_the_face_that_fits_the_users_box_beats_a_smaller_one_inside_it():
    fits, nested = (10, 10, 115, 115), (30, 30, 90, 90)
    models = StubModels((nested, 0.95), (fits, 0.6))
    chosen = faces.embed_boxed_face(models, None, (0, 0, 100, 100))
    assert tuple(chosen.box) == fits


def test_the_higher_score_decides_between_faces_that_fit_equally_well():
    left, right = (0, 0, 80, 100), (20, 0, 100, 100)
    models = StubModels((left, 0.6), (right, 0.9))
    chosen = faces.embed_boxed_face(models, None, (0, 0, 100, 100))
    assert tuple(chosen.box) == right


def test_a_box_with_no_face_in_it_is_not_embedded():
    models = StubModels(((200, 200, 300, 300), 0.95))
    assert faces.embed_boxed_face(models, None, (0, 0, 100, 100)) is None


def test_a_crop_too_small_to_trust_is_not_embedded():
    tiny = np.full((40, 40, 3), 128, dtype=np.uint8)
    assert faces.embed_crop(None, tiny) is None


def test_a_missing_or_empty_crop_is_not_embedded():
    assert faces.embed_crop(None, None) is None
    assert faces.embed_crop(None, np.empty((0, 0, 3), dtype=np.uint8)) is None


class StubDetector:
    """Records the image it is given and returns fixed rows."""

    def __init__(self, rows):
        self.rows = np.array(rows, dtype=np.float32)

    def setInputSize(self, size):
        self.size = size

    def detect(self, image):
        self.image = image
        return len(self.rows), self.rows


def models_with_detector(detector):
    models = faces.FaceModels.__new__(faces.FaceModels)
    models._detector = detector
    models._lock = threading.Lock()
    return models


def test_a_narrow_image_is_padded_without_moving_its_boxes():
    detector = StubDetector([[10, 4, 40, 20] + [15] * 10 + [0.9]])
    image = np.full((60, 1280, 3), 200, dtype=np.uint8)

    face, = models_with_detector(detector).detect(image)

    assert detector.size == (640, 64)
    assert detector.image.shape == (64, 640, 3)
    assert (detector.image[:30] == 200).all() and (detector.image[30:] == 0).all()
    assert face.box.tolist() == [20, 8, 100, 48], "padding moved the box"


def test_detections_with_non_finite_values_are_dropped():
    good = [10, 10, 40, 40] + [20] * 10 + [0.9]
    detector = StubDetector([[np.nan] * 15, [np.inf] * 14 + [1.0], good])

    found = models_with_detector(detector).detect(np.zeros((100, 100, 3), dtype=np.uint8))

    assert [face.box.tolist() for face in found] == [[10, 10, 50, 50]]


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
@pytest.mark.parametrize("height, width", [(30, 300), (32, 640), (640, 20), (14, 640)])
def test_a_very_narrow_image_has_no_phantom_faces(models, height, width):
    noise = np.random.default_rng(0)
    flat = [np.full((height, width, 3), value, dtype=np.uint8) for value in (0, 128, 255)]
    noisy = [noise.integers(0, 256, (height, width, 3), dtype=np.uint8) for _ in range(5)]
    # YuNet's result for an image this narrow can change from call to call.
    for image in (flat + noisy) * 3:
        assert models.detect(image, faces.BOXED_FACE_CONFIDENCE) == []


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
    exact. Over a wider set of 150 photos the median similarity was about
    0.88, but a single face can recover much worse than that."""
    similarities = []
    for image, face in found:
        x1, y1, x2, y2 = face.box
        crop = image[max(y1, 0):y2, max(x1, 0):x2]
        vector = faces.embed_crop(models, crop)
        if vector is not None:
            similarities.append(float(vector @ models.embed(image, face)))
    assert len(similarities) >= 0.8 * len(found)
    assert np.median(similarities) >= 0.75
    assert np.mean(np.array(similarities) > faces.MATCH_THRESHOLD) >= 0.7
