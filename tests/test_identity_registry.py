"""Saved identities must be usable for matching after a restart.

Each saved crop has its embedding stored beside it. A crop without one, or
with one an earlier face model made, is recomputed at startup by detecting
the face again in the padded crop.
"""
import asyncio
import os
import types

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


@pytest.fixture(scope="module")
def recoverable_crop(categorize, sample_images):
    """A tight crop the face models can embed again on its own. A few lose too
    much context; which ones is covered in tests/test_faces.py."""
    models = categorize.get_faces()
    for image in sample_images.values():
        for face in models.detect(image):
            crop = tight_crop(image, face)
            if faces.embed_crop(models, crop) is not None:
                return crop
    pytest.skip("no sample face could be recovered from its crop")


# Not decodable as an image or as a saved array.
JUNK = b"not a real file"
SMALL_CROP = np.full((40, 40, 3), 120, dtype=np.uint8)   # too small to recompute from


def unit_vector(index):
    vector = np.zeros(DIM, dtype=np.float32)
    vector[index] = 1.0
    return vector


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
    """Every identity that can be loaded or recomputed must have loaded.

    A crop below MIN_RECOVERABLE_CROP_PX, or one in which no face is found
    again, cannot be recomputed. A label with only such crops and no usable
    stored embedding is expected to be missing.
    """
    from utils.image import iter_identity_crops, read_crop, read_identity_embedding

    models = categorize.get_faces()
    recoverable_labels = {
        label for label, crop_path in iter_identity_crops()
        if read_identity_embedding(crop_path, DIM) is not None
        or faces.embed_crop(models, read_crop(crop_path)) is not None
    }
    if not recoverable_labels:
        pytest.skip("no stored identities on disk that can be loaded or recomputed")

    # Counted before asserting, so a failure does not print people's names.
    missing = len(recoverable_labels - identity_registry.labels())
    assert missing == 0, f"{missing} of {len(recoverable_labels)} usable identities did not load"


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

    path = image_utils.save_identity("Test Person", crop, embedding=embedding)

    assert ("Test Person", path) in list(image_utils.iter_identity_crops())
    loaded = image_utils.read_identity_embedding(path, DIM)
    assert loaded is not None, "the saved identity did not come back"
    assert np.allclose(loaded, embedding), "the embedding changed on disk"


@pytest.mark.slow
def test_a_crop_saved_without_an_embedding_is_still_listed(tmp_path, monkeypatch):
    """Startup needs to find crops that have no embedding yet."""
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))

    crop = np.full((80, 70, 3), 120, dtype=np.uint8)
    crop_path = image_utils.save_identity("Legacy Person", crop)

    labels = {label for label, _ in image_utils.iter_identity_crops()}
    assert "Legacy Person" in labels
    assert image_utils.read_identity_embedding(crop_path, DIM) is None
    assert not os.path.exists(image_utils.embedding_path_for(crop_path))


@pytest.mark.slow
def test_an_embedding_of_another_length_is_not_loaded(tmp_path, monkeypatch):
    """Embeddings from another face model cannot be compared with this one's."""
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))

    crop = np.full((80, 70, 3), 120, dtype=np.uint8)
    path = image_utils.save_identity("Old Model Person", crop, embedding=np.ones(512, dtype=np.float32))

    assert image_utils.read_identity_embedding(path, DIM) is None


@pytest.mark.slow
def test_an_embedding_from_another_model_is_recomputed_at_startup(tmp_path, monkeypatch, categorize,
                                                                  recoverable_crop):
    """After a face model change, every saved person must still match."""
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))
    path = image_utils.save_identity("Old Model Person", recoverable_crop,
                                     embedding=np.ones(512, dtype=np.float32))

    registry = IdentityRegistry()
    assert categorize.load_identities(categorize.get_faces(), registry) == 1

    assert "Old Model Person" in registry.labels()
    assert np.load(image_utils.embedding_path_for(path)).shape == (DIM,), (
        "the recomputed embedding was not written back, so it is redone every start"
    )


@pytest.mark.slow
def test_an_unreadable_embedding_is_recomputed_at_startup(tmp_path, monkeypatch, categorize,
                                                          recoverable_crop):
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))
    path = image_utils.save_identity("Damaged Person", recoverable_crop)
    with open(image_utils.embedding_path_for(path), "wb") as handle:
        handle.write(JUNK)
    assert image_utils.read_identity_embedding(path, DIM) is None

    registry = IdentityRegistry()
    assert categorize.load_identities(categorize.get_faces(), registry) == 1

    assert "Damaged Person" in registry.labels()
    assert image_utils.read_identity_embedding(path, DIM) is not None


@pytest.mark.slow
@pytest.mark.parametrize("label", ["Zo\u00eb Example", "\u4f8b\u3048 \u592a\u90ce"],
                         ids=["accented", "non-latin"])
def test_a_person_with_a_non_ascii_name_is_recomputed_at_startup(tmp_path, monkeypatch, categorize,
                                                                 recoverable_crop, ascii_only_opencv,
                                                                 label):
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))
    # Saved under a plain name and then renamed, as renaming "Person 1" does.
    path = image_utils.save_identity("Person 1", recoverable_crop,
                                     embedding=np.ones(512, dtype=np.float32))
    renamed = str(tmp_path / f"{label}.jpg")
    os.rename(path, renamed)
    os.rename(image_utils.embedding_path_for(path), image_utils.embedding_path_for(renamed))

    registry = IdentityRegistry()
    assert categorize.load_identities(categorize.get_faces(), registry) == 1

    assert registry.labels() == {label}
    assert image_utils.read_identity_embedding(renamed, DIM) is not None


@pytest.mark.slow
def test_an_unreadable_crop_is_logged_apart_from_one_without_a_face(tmp_path, monkeypatch, capsys):
    import analyzer.categorize as categorize
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))
    image_utils.save_identity("Small Person", SMALL_CROP)
    (tmp_path / "Damaged Person.jpg").write_bytes(JUNK)
    capsys.readouterr()

    assert categorize.load_identities(None, IdentityRegistry()) == 0

    lines = capsys.readouterr().out.splitlines()
    small, = [line for line in lines if "Small Person" in line]
    damaged, = [line for line in lines if "Damaged Person" in line]
    assert "No face recoverable" in small
    assert "Could not read" in damaged


def merge_people(monkeypatch, tmp_path, source, target):
    """Merge two saved people through the endpoint, without the database."""
    import analyzer.identities as identities_module
    import backend.api as api

    async def body():
        return {"source": source, "target": target}

    monkeypatch.setattr(api, "PEOPLE_DIR", str(tmp_path))
    monkeypatch.setattr(api.db, "rename_tag", lambda old, new: False)
    monkeypatch.setattr(identities_module, "registry", IdentityRegistry())
    request = types.SimpleNamespace(json=body, headers={"content-type": "application/json"})
    response = asyncio.run(api.merge_people(request))
    assert response.status_code == 200


@pytest.fixture
def two_people(tmp_path, monkeypatch):
    """Two saved people whose crops are too small to recompute from."""
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))
    image_utils.save_identity("Source Person", SMALL_CROP, embedding=unit_vector(0))
    image_utils.save_identity("Target Person", SMALL_CROP, embedding=unit_vector(1))
    return tmp_path


def reload_identities():
    import analyzer.categorize as categorize

    registry = IdentityRegistry()
    categorize.load_identities(None, registry)
    return registry


@pytest.mark.slow
@pytest.mark.parametrize("damage", ["other model", "unreadable"])
def test_a_merge_keeps_the_only_usable_embedding(two_people, monkeypatch, damage):
    """The merged person must still match after a restart."""
    target_npy = two_people / "Target Person.npy"
    if damage == "other model":
        np.save(target_npy, np.ones(512, dtype=np.float32))
    else:
        target_npy.write_bytes(JUNK)

    merge_people(monkeypatch, two_people, "Source Person", "Target Person")

    registry = reload_identities()
    assert registry.best_match(unit_vector(0), faces.MATCH_THRESHOLD)[0] == "Target Person"
    assert not (two_people / "Source Person.npy").exists()


@pytest.mark.slow
def test_a_merge_keeps_a_usable_target_embedding(two_people, monkeypatch):
    merge_people(monkeypatch, two_people, "Source Person", "Target Person")

    stored, = reload_identities().snapshot()["Target Person"]
    assert np.array_equal(stored, unit_vector(1))
    assert not (two_people / "Source Person.npy").exists()


@pytest.mark.slow
def test_a_merge_of_two_unusable_embeddings_does_not_fail(two_people, monkeypatch):
    for name in ("Source Person", "Target Person"):
        (two_people / f"{name}.npy").write_bytes(JUNK)

    merge_people(monkeypatch, two_people, "Source Person", "Target Person")

    assert reload_identities().count() == 0


@pytest.mark.slow
def test_learning_a_face_persists_it_for_next_startup(tmp_path, monkeypatch, categorize, sample_images,
                                                     private_registry):
    """Corrections made in the UI must be written to disk, not lost on restart."""
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))
    image, box, _ = first_face(categorize, sample_images)

    assert categorize.learn_face("Taught Person", image, box) is True

    reloaded = IdentityRegistry()
    assert categorize.load_identities(categorize.get_faces(), reloaded) == 0
    assert "Taught Person" in reloaded.labels(), (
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
