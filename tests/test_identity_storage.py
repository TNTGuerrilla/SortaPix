"""Tests for the on-disk identity storage helpers in utils/image.py.

Kept separate from tests/test_identities.py, which is scoped to the
IdentityRegistry matching logic. These tests exercise save_identity_reference
itself, a plain filesystem operation with no registry involved.
"""
import asyncio
import os
import types

import numpy as np
import pytest


@pytest.mark.slow
def test_a_failed_reference_write_leaves_no_placeholder(tmp_path, monkeypatch):
    """A failed write must not leave a zero-byte JPEG that warns on every start."""
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))

    unwritable = np.zeros((10, 10, 2), dtype=np.uint8)   # 2 channels, cv2 cannot write it
    result = image_utils.save_identity_reference("Test Label", unwritable)

    refs = os.path.join(str(tmp_path), "Test Label", "refs")
    left = os.listdir(refs) if os.path.isdir(refs) else []
    assert result is None, "a failed write reported success"
    assert left == [], f"a placeholder survived: {left}"


NON_ASCII_LABELS = pytest.mark.parametrize(
    "label", ["Zo\u00eb Example", "\u4f8b\u3048 \u592a\u90ce"], ids=["accented", "non-latin"])
CROP = np.full((80, 70, 3), 120, dtype=np.uint8)


@NON_ASCII_LABELS
def test_a_profile_crop_is_saved_under_a_non_ascii_name(tmp_path, monkeypatch, ascii_only_opencv, label):
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))

    image_utils.save_identity(label, CROP)

    assert os.listdir(tmp_path) == [f"{label}.jpg"]
    assert image_utils.read_crop(str(tmp_path / f"{label}.jpg")).shape == CROP.shape


@NON_ASCII_LABELS
def test_a_reference_crop_is_saved_under_a_non_ascii_name(tmp_path, monkeypatch, ascii_only_opencv, label):
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))

    path = image_utils.save_identity_reference(label, CROP)

    assert path is not None, "the reference crop was not written"
    assert os.path.dirname(path) == os.path.join(str(tmp_path), label, "refs")
    assert image_utils.read_crop(path).shape == CROP.shape


@pytest.mark.slow
@NON_ASCII_LABELS
def test_a_manually_added_face_gets_a_thumbnail_under_a_non_ascii_name(tmp_path, monkeypatch,
                                                                       ascii_only_opencv, label):
    import backend.api as api
    import utils.image as image_utils

    people = tmp_path / "people"
    people.mkdir()
    (tmp_path / "photo.jpg").write_bytes(b"only its existence is checked")

    api.folders.add(tmp_path)
    conn = api.db._connect()
    photo = conn.execute("INSERT INTO Media (Path, Modified, Size) VALUES (?, 0, 1)",
                         (str(tmp_path / "photo.jpg"),)).lastrowid
    conn.commit()
    conn.close()

    async def body():
        return {"media_id": photo, "name": label, "box": [0, 0, 70, 80]}

    monkeypatch.setattr(api, "PEOPLE_DIR", str(people))
    monkeypatch.setattr(api.db, "add_manual_face", lambda *args: None)
    monkeypatch.setattr(api, "_learn_on_worker", lambda *args, **kwargs: (True, CROP))

    response = asyncio.run(api.manual_add_face(types.SimpleNamespace(json=body)))

    assert response.status_code == 200
    assert os.listdir(people) == [f"{label}.jpg"]
    assert image_utils.read_crop(str(people / f"{label}.jpg")).shape == CROP.shape


def test_a_crop_that_cannot_be_read_is_none(tmp_path):
    from utils.image import read_crop

    (tmp_path / "empty.jpg").write_bytes(b"")
    (tmp_path / "junk.jpg").write_bytes(b"not an image")

    for name in ("missing.jpg", "empty.jpg", "junk.jpg"):
        assert read_crop(str(tmp_path / name)) is None


def test_a_crop_that_cannot_be_written_reports_failure(tmp_path):
    from utils.image import write_crop

    assert write_crop(str(tmp_path / "missing folder" / "crop.jpg"), CROP) is False
    assert write_crop(str(tmp_path / "empty.jpg"), CROP[:0]) is False
    assert os.listdir(tmp_path) == []
