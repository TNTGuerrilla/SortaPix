"""Saved identities must be usable for matching after a restart.

Re-deriving identity embeddings at startup by re-detecting a face in the saved
crop does not work: save_identity writes a tight crop with no margin, and SCRFD
needs surrounding context, so detection returns nothing for typical crop sizes.
The registry would load no embeddings, nothing would match, and every scan
would mint fresh "Person N" labels.

So the embedding is persisted at the moment of detection, when it is already
computed, and crops stored without one are recovered by upscaling and padding.
"""
import os

import numpy as np
import pytest

from analyzer.identities import registry as identity_registry
from analyzer.faces import EMBEDDING_DIM as DIM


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

    Crops below MIN_RECOVERABLE_CROP_PX (e.g. a 43x51 stored crop) are
    deliberately excluded from recovery: at that size the embedding is mostly
    interpolation and does not reliably identify the same person. Those
    labels are expected to be missing here, not a regression.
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
            assert embedding.shape == (512,), f"{label}: got shape {embedding.shape}"


@pytest.mark.slow
def test_embedding_recovered_from_a_crop_matches_the_original(categorize, sample_images):
    """Recovery has to be faithful, or backfilled identities would mismatch."""
    for name, image in sample_images.items():
        faces = categorize.get_face_app().get(image)
        if not faces:
            continue
        face = faces[0]
        x1, y1, x2, y2 = face.bbox.astype(int)
        crop = image[max(y1, 0):y2, max(x1, 0):x2]

        recovered = categorize.embed_face_crop(crop)
        assert recovered is not None, f"{name}: could not recover an embedding from its own crop"

        original = face.normed_embedding
        similarity = float(
            np.dot(original, recovered)
            / (np.linalg.norm(original) * np.linalg.norm(recovered))
        )
        assert similarity > 0.9, (
            f"{name}: recovered embedding only {similarity:.3f} similar to the original, "
            f"well short of the ~0.95 fidelity padding-only recovery is expected to give"
        )
        return
    pytest.skip("no sample image produced a face")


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
def test_learning_a_face_persists_it_for_next_startup(tmp_path, monkeypatch, categorize, sample_images):
    """Corrections made in the UI must be written to disk, not lost on restart."""
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))
    # Give the test its own registry copy, or "Taught Person" leaks into the
    # session-scoped real face_registry that later tests and the app share.
    from analyzer.identities import IdentityRegistry
    import analyzer.identities as identities_module

    private = IdentityRegistry()
    for label, embeddings in identity_registry.snapshot().items():
        private.extend(label, embeddings)
    monkeypatch.setattr(identities_module, "registry", private)
    monkeypatch.setattr(categorize, "identity_registry", private)

    crop = None
    for image in sample_images.values():
        faces = categorize.get_face_app().get(image)
        if faces:
            x1, y1, x2, y2 = faces[0].bbox.astype(int)
            crop = image[max(y1, 0):y2, max(x1, 0):x2]
            break
    if crop is None:
        pytest.skip("no sample image produced a face")

    assert categorize.learn_face("Taught Person", crop) is True

    reloaded = image_utils.load_identity_embeddings(512)
    assert "Taught Person" in reloaded, (
        "the learned face was not written to disk, so it dies with the process"
    )


@pytest.mark.slow
def test_identify_face_returns_the_best_match_not_the_first(categorize, monkeypatch):
    """Whichever identity happens to be first in the registry must not win.

    Returning the first entry above the threshold assigns essentially arbitrary
    names: a face with a near-perfect match could be labelled as whichever
    weaker identity happened to be listed earlier.
    """
    target = np.zeros(512, dtype=np.float32)
    target[0] = 1.0

    decoy = np.zeros(512, dtype=np.float32)   # about 0.5 similar, clears the threshold
    decoy[0] = 0.5
    decoy[1] = 0.866

    from analyzer.identities import IdentityRegistry

    fake_registry = IdentityRegistry()
    fake_registry.add("Decoy Listed First", decoy)
    fake_registry.add("Correct Person", target)
    monkeypatch.setattr(categorize, "identity_registry", fake_registry)

    assert categorize.identify_face(None, seen_labels=None, embedding=target) == "Correct Person"


@pytest.mark.slow
def test_identify_face_still_rejects_a_stranger(categorize, monkeypatch):
    """Best match must not mean "closest of a bad bunch"."""
    known = np.zeros(512, dtype=np.float32)
    known[0] = 1.0
    stranger = np.zeros(512, dtype=np.float32)
    stranger[1] = 1.0

    from analyzer.identities import IdentityRegistry

    fake_registry = IdentityRegistry()
    fake_registry.add("Known Person", known)
    monkeypatch.setattr(categorize, "identity_registry", fake_registry)
    monkeypatch.setattr(categorize, "taken_person_indices", set())
    monkeypatch.setattr(categorize, "save_identity", lambda *a, **k: None)

    result = categorize.identify_face(None, seen_labels=None, embedding=stranger)
    assert result != "Known Person", "an unrelated face was matched to a known identity"
