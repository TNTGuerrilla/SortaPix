"""Previews are kept by content, and work for any file name."""
import os

import cv2
import numpy as np
import pytest
from PIL import Image

from utils import previews
from utils.fingerprint import fingerprint
from utils.image import read_photo


@pytest.fixture(autouse=True)
def preview_folder(tmp_path, monkeypatch):
    monkeypatch.setattr("config.THUMBNAIL_DIR", str(tmp_path / "previews"))
    return tmp_path / "previews"


def jpeg(path, size=(80, 60), orientation=None):
    image = Image.new("RGB", size, "red")
    image.paste("blue", (0, 0, size[0] // 2, size[1]))
    exif = image.getexif()
    if orientation:
        exif[0x0112] = orientation
    image.save(path, exif=exif)
    return str(path)


def video(path, frames, fps=10):
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (64, 48))
    for _ in range(frames):
        writer.write(np.full((48, 64, 3), 90, np.uint8))
    writer.release()
    return str(path)


def test_a_preview_works_for_any_file_name(tmp_path, ascii_only_opencv):
    path = jpeg(tmp_path / "José 東京.jpg")
    made = previews.make(path, fingerprint(path), video=False)
    assert os.path.getsize(made) > 0


def test_a_video_preview_works_for_any_file_name(tmp_path, ascii_only_opencv):
    path = str(tmp_path / "José 東京.mp4")
    os.rename(video(tmp_path / "plain.mp4", 30), path)
    made = previews.make(path, fingerprint(path), video=True)
    assert read_photo(made).shape == (240, 320, 3)


def test_a_video_shorter_than_two_seconds_has_a_preview(tmp_path):
    path = video(tmp_path / "short.mp4", 5)
    assert previews.make(path, fingerprint(path), video=True) is not None


def test_previews_are_named_by_content(preview_folder):
    print_ = bytes(range(32))
    assert os.path.normpath(previews.location(print_, False)) == str(preview_folder / "images" / f"{print_.hex()}.jpg")
    assert os.path.normpath(previews.location(print_, True)) == str(preview_folder / "videos" / f"{print_.hex()}.jpg")


def test_making_one_returns_its_location_and_leaves_nothing_else(tmp_path, preview_folder):
    path = jpeg(tmp_path / "a.jpg")
    made = previews.make(path, fingerprint(path), video=False)
    assert made == previews.location(fingerprint(path), False)
    assert len(list((preview_folder / "images").iterdir())) == 1


def test_a_photo_is_read_the_way_it_was_held(tmp_path, ascii_only_opencv):
    assert read_photo(jpeg(tmp_path / "東京.jpg", orientation=6)).shape[:2] == (80, 60)


@pytest.mark.parametrize("is_video", [False, True])
def test_a_file_that_cannot_be_opened_has_no_preview(tmp_path, preview_folder, is_video):
    (tmp_path / "broken").write_bytes(b"not media")
    for path in (tmp_path / "broken", tmp_path / "missing"):
        assert previews.make(str(path), bytes(32), video=is_video) is None
    assert not [f for f in preview_folder.rglob("*") if f.is_file()]


@pytest.mark.parametrize("size", [(30_000, 1), (1, 30_000), (1, 1)])
def test_a_picture_of_any_shape_has_a_small_preview(tmp_path, size):
    path = str(tmp_path / "strip.png")
    Image.new("RGB", size).save(path)
    height, width = read_photo(previews.make(path, fingerprint(path), video=False)).shape[:2]
    assert 1 <= height <= previews.HEIGHT and 1 <= width <= previews.MAX_WIDTH


def test_a_file_too_large_for_a_photo_is_not_read(tmp_path, monkeypatch):
    path = jpeg(tmp_path / "a.jpg")
    assert read_photo(path) is not None
    monkeypatch.setattr("utils.image.MAX_PHOTO_BYTES", os.path.getsize(path) - 1)
    assert read_photo(path) is None


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import backend.api as api
    from database import db, folders

    folder = tmp_path / "photos"
    folder.mkdir()
    folders.add(folder)
    conn = db._connect()
    conn.executemany("INSERT INTO Media (ID, Path, Modified, Size) VALUES (?, ?, 0, 1)", [
        (1, str(folder / "a.jpg")), (2, str(folder / "b.mp4"))])
    conn.commit()
    conn.close()
    return TestClient(api.app)


def analyzed(path):
    """Note what is in the first photo's file now, as its analysis does."""
    from database import db

    conn = db._connect()
    conn.execute("UPDATE Media SET Fingerprint = ?, Changed = 0 WHERE ID = 1", (fingerprint(path),))
    conn.commit()
    conn.close()


def test_a_changed_file_gets_a_new_preview(client, tmp_path):
    """The gallery asks by number, so the preview must follow the content, as
    soon as a scan has noticed the change."""
    from backend.survey import survey
    from database import folders

    photo = tmp_path / "photos" / "a.jpg"
    jpeg(photo, (80, 60))
    analyzed(photo)
    first = client.get("/image_thumb?id=1").content
    jpeg(photo, (60, 80))
    assert survey(folders.listed()[0]).changed == [str(photo)]
    second = client.get("/image_thumb?id=1").content
    assert second != first
    analyzed(photo)
    assert client.get("/image_thumb?id=1").content == second


def test_a_preview_that_exists_is_served_without_the_photo(client, tmp_path, monkeypatch):
    """Else a page of photos wakes the drive, or waits for one that does not
    answer, and OneDrive downloads every photo that is only in its cloud."""
    import backend.api as api

    photo = tmp_path / "photos" / "a.jpg"
    jpeg(photo, (80, 60))
    analyzed(photo)
    first = client.get("/image_thumb?id=1").content
    monkeypatch.setattr(api, "_file_of", lambda photo: pytest.fail("looked for the photo"))
    monkeypatch.setattr(api, "fingerprint", lambda path: pytest.fail("read the photo"))
    assert client.get("/image_thumb?id=1").content == first


def test_a_video_is_never_read_whole_as_a_photo(client, tmp_path, monkeypatch):
    video(tmp_path / "photos" / "b.mp4", 30)
    monkeypatch.setattr(previews, "read_photo", lambda path: pytest.fail("read as a photo"))
    assert client.get("/image_thumb?id=2").status_code == 200
