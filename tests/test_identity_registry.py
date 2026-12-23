"""Saved identities must be usable for matching after a restart.

Each saved crop has its embedding stored beside it. A crop without one, or
with one an earlier face model made, is recomputed at startup by detecting
the face again in the padded crop.
"""
import os

import numpy as np
import pytest

from analyzer import faces
from analyzer.identities import IdentityRegistry, registry as identity_registry
from analyzer.faces import EMBEDDING_DIM as DIM


def first_face(categorize, sample_images):
    """(image, clamped box) for the first sample face big enough to learn from."""
    models = categorize.get_faces()
    for image in sample_images.values():
        for face in models.detect(image):
            height, width = image.shape[:2]
            x1, y1, x2, y2 = face.box
            box = (max(int(x1), 0), max(int(y1), 0), min(int(x2), width), min(int(y2), height))
            if min(box[2] - box[0], box[3] - box[1]) >= categorize.MIN_RECOVERABLE_CROP_PX:
                return image, box, face
    pytest.skip("no sample image produced a face large enough")


def tight_crop(image, face):
    """The face's box cut from the image, as analysis saves it."""
    x1, y1, x2, y2 = (int(v) for v in face.box)
    return image[max(y1, 0):y2, max(x1, 0):x2]


@pytest.fixture
def private_registry(monkeypatch, categorize):
    """A registry copy, so learned faces do not leak into the shared one."""
    import analyzer.identities as identities_module

    private = IdentityRegistry()
    for label, embeddings in identity_registry.snapshot().items():
        private.extend(label, embeddings)
    monkeypatch.setattr(identities_module, "registry", private)
    monkeypatch.setattr(categorize, "identity_registry", private)
    return private


@pytest.mark.slow
def test_registry_is_populated(categorize):
    """Stored identities must leave something to match against."""
    from utils.image import iter_identity_crops

    if not any(True for _ in iter_identity_crops()):
        pytest.skip("no stored identities on disk")

    assert identity_registry.count(), (
        "face_registry is empty, so identity matching cannot work at all"
    )


@pytest.mark.slow
def test_every_stored_identity_is_matchable(categorize):
    """Every identity whose crop is large enough to trust must have loaded.

    Crops below MIN_RECOVERABLE_CROP_PX are deliberately excluded from
    recovery: at that size the embedding is mostly interpolation and does not
    reliably identify the same person. Those labels are expected to be
    missing here, not a regression.
    """
    import cv2
    from utils.image import iter_identity_crops

    recoverable_labels = set()
    for label, crop_path in iter_identity_crops():
        crop = cv2.imread(crop_path)
        if crop is None:
            continue
        height, width = crop.shape[:2]
        if min(height, width) >= categorize.MIN_RECOVERABLE_CROP_PX:
            recoverable_labels.add(label)

    if not recoverable_labels:
        pytest.skip("no stored identities on disk large enough to recover")

    missing = sorted(recoverable_labels - identity_registry.labels())
    assert not missing, f"stored identities with no usable embedding: {missing}"


@pytest.mark.slow
def test_embeddings_have_the_expected_shape(categorize):
    if not identity_registry.count():
        pytest.skip("no stored identities on disk")

    for label, embeddings in identity_registry.snapshot().items():
        assert embeddings, f"{label} has an entry but no embeddings"
        for embedding in embeddings:
            assert embedding.shape == (DIM,), f"{label}: got shape {embedding.shape}"


@pytest.mark.slow
def test_saved_identity_round_trips_its_embedding(tmp_path, monkeypatch):
    """A saved crop must carry its embedding so no re-detection is needed."""
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))

    crop = np.full((80, 70, 3), 120, dtype=np.uint8)
    embedding = np.arange(DIM, dtype=np.float32)

    image_utils.save_identity("Test Person", crop, embedding=embedding)

    loaded = image_utils.load_identity_embeddings(DIM)
    assert "Test Person" in loaded, "the saved identity did not come back"
    assert np.allclose(loaded["Test Person"][0], embedding), "the embedding changed on disk"


@pytest.mark.slow
def test_a_crop_saved_without_an_embedding_is_still_listed(tmp_path, monkeypatch):
    """Startup needs to find crops that have no embedding yet."""
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))

    crop = np.full((80, 70, 3), 120, dtype=np.uint8)
    image_utils.save_identity("Legacy Person", crop)

    labels = {label for label, _ in image_utils.iter_identity_crops()}
    assert "Legacy Person" in labels
    assert image_utils.load_identity_embeddings(DIM).get("Legacy Person") is None

    crop_path = os.path.join(str(tmp_path), "Legacy Person.jpg")
    assert not os.path.exists(image_utils.embedding_path_for(crop_path))


@pytest.mark.slow
def test_an_embedding_of_another_length_is_not_loaded(tmp_path, monkeypatch):
    """Embeddings from another face model cannot be compared with this one's."""
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))

    crop = np.full((80, 70, 3), 120, dtype=np.uint8)
    path = image_utils.save_identity("Old Model Person", crop, embedding=np.ones(512, dtype=np.float32))

    assert image_utils.read_identity_embedding(path, DIM) is None
    assert image_utils.load_identity_embeddings(DIM).get("Old Model Person") is None


@pytest.mark.slow
def test_an_embedding_from_another_model_is_recomputed_at_startup(tmp_path, monkeypatch, categorize,
                                                                  sample_images):
    """After a face model change, every saved person must still match."""
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))
    models = categorize.get_faces()
    # A few tight crops lose too much context to re-detect, so use one that
    # recovers; which crops those are is covered in tests/test_faces.py.
    crop = next((tight_crop(image, face) for image in sample_images.values()
                 for face in models.detect(image)
                 if faces.embed_crop(models, tight_crop(image, face)) is not None), None)
    if crop is None:
        pytest.skip("no sample face could be recovered from its crop")
    path = image_utils.save_identity("Old Model Person", crop, embedding=np.ones(512, dtype=np.float32))

    registry = IdentityRegistry()
    assert categorize.load_identities(models, registry) == 1

    assert "Old Model Person" in registry.labels()
    assert np.load(image_utils.embedding_path_for(path)).shape == (DIM,), (
        "the recomputed embedding was not written back, so it is redone every start"
    )


@pytest.mark.slow
def test_learning_a_face_persists_it_for_next_startup(tmp_path, monkeypatch, categorize, sample_images,
                                                     private_registry):
    """Corrections made in the UI must be written to disk, not lost on restart."""
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))
    image, box, _ = first_face(categorize, sample_images)

    assert categorize.learn_face("Taught Person", image, box) is True

    reloaded = image_utils.load_identity_embeddings(DIM)
    assert "Taught Person" in reloaded, (
        "the learned face was not written to disk, so it dies with the process"
    )


@pytest.mark.slow
def test_learning_a_face_uses_the_embedding_analysis_would(tmp_path, monkeypatch, categorize,
                                                          sample_images, private_registry):
    """A correction must teach the same embedding the face gets during analysis."""
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))
    image, box, face = first_face(categorize, sample_images)

    assert categorize.learn_face("Taught Person", image, box) is True

    learned = private_registry.snapshot()["Taught Person"][-1]
    analysed = categorize.get_faces().embed(image, face)
    assert float(np.dot(learned, analysed)) > 0.99


@pytest.mark.slow
def test_identify_face_returns_the_best_match_not_the_first(categorize, monkeypatch):
    """Whichever identity happens to be first in the registry must not win.

    Returning the first entry above the threshold assigns essentially arbitrary
    names: a face with a near-perfect match could be labelled as whichever
    weaker identity happened to be listed earlier.
    """
    target = np.zeros(DIM, dtype=np.float32)
    target[0] = 1.0

    decoy = np.zeros(DIM, dtype=np.float32)   # about 0.5 similar, clears the threshold
    decoy[0] = 0.5
    decoy[1] = 0.866

    fake_registry = IdentityRegistry()
    fake_registry.add("Decoy Listed First", decoy)
    fake_registry.add("Correct Person", target)
    monkeypatch.setattr(categorize, "identity_registry", fake_registry)

    assert categorize.identify_face(None, seen_labels=None, embedding=target) == "Correct Person"


@pytest.mark.slow
def test_identify_face_still_rejects_a_stranger(categorize, monkeypatch):
    """Best match must not mean "closest of a bad bunch"."""
    known = np.zeros(DIM, dtype=np.float32)
    known[0] = 1.0
    stranger = np.zeros(DIM, dtype=np.float32)
    stranger[1] = 1.0

    fake_registry = IdentityRegistry()
    fake_registry.add("Known Person", known)
    monkeypatch.setattr(categorize, "identity_registry", fake_registry)
    monkeypatch.setattr(categorize, "taken_person_indices", set())
    monkeypatch.setattr(categorize, "save_identity", lambda *a, **k: None)

    result = categorize.identify_face(None, seen_labels=None, embedding=stranger)
    assert result != "Known Person", "an unrelated face was matched to a known identity"
