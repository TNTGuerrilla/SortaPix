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


def analyzed(path, media_id=1):
    """Note what is in the file of a photo now, as its analysis does."""
    from database import db

    conn = db._connect()
    conn.execute("UPDATE Media SET Fingerprint = ?, Changed = 0 WHERE ID = ?", (fingerprint(path), media_id))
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


# The few seconds of a video that play in the gallery

def seen_in(path):
    """(number of frames, frames per second, width, height)"""
    clip = cv2.VideoCapture(path)
    try:
        frames = 0
        while clip.read()[0]:
            frames += 1
        return (frames, round(clip.get(cv2.CAP_PROP_FPS)), int(clip.get(cv2.CAP_PROP_FRAME_WIDTH)),
                int(clip.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    finally:
        clip.release()


def test_a_clip_is_a_small_part_of_the_video(tmp_path):
    path = video(tmp_path / "José 東京.mp4", 300, fps=30)
    made = previews.make_clip(path, fingerprint(path))
    assert made == previews.clip_location(fingerprint(path)) and made.endswith(".webm")
    assert seen_in(made) == (48, 12, 320, 240)
    assert os.listdir(os.path.dirname(made)) == [os.path.basename(made)]


def test_a_short_video_gives_a_short_clip_and_a_slow_one_is_not_sped_up(tmp_path):
    short = video(tmp_path / "short.mp4", 5)
    assert seen_in(previews.make_clip(short, fingerprint(short)))[0] == 5
    slow = video(tmp_path / "slow.mp4", 60, fps=5)
    frames, fps, *_size = seen_in(previews.make_clip(slow, fingerprint(slow)))
    assert abs(frames / fps - 4) < 0.3


def test_what_is_no_video_has_no_clip(tmp_path):
    path = tmp_path / "broken.mp4"
    path.write_bytes(b"not a video" * 200)
    assert previews.make_clip(str(path), fingerprint(str(path))) is None
    assert not os.path.exists(previews.clip_location(fingerprint(str(path))))


def test_the_clip_goes_with_the_preview(tmp_path):
    path = video(tmp_path / "a.mp4", 30)
    made = previews.make_clip(path, fingerprint(path))
    previews.forget(fingerprint(path), True)
    assert not os.path.exists(made)


def test_a_clip_is_made_once_and_then_served_without_the_video(client, tmp_path, monkeypatch):
    import backend.api as api

    video(tmp_path / "photos" / "b.mp4", 30)
    first = client.get("/video_clip?id=2")
    assert (first.status_code, first.headers["content-type"]) == (200, "video/webm")
    monkeypatch.setattr(api.previews, "make_clip", lambda *_: pytest.fail("made again"))
    assert client.get("/video_clip?id=2").content == first.content
    analyzed(tmp_path / "photos" / "b.mp4", 2)
    monkeypatch.setattr(api, "_file_of", lambda photo: pytest.fail("looked for the video"))
    assert client.get("/video_clip?id=2").content == first.content


def test_a_photo_has_no_clip_and_a_broken_video_is_tried_once(client, tmp_path, monkeypatch):
    import backend.api as api

    jpeg(tmp_path / "photos" / "a.jpg")
    assert client.get("/video_clip?id=1").status_code == 404
    assert client.get("/video_clip?id=99").status_code == 404
    (tmp_path / "photos" / "b.mp4").write_bytes(b"not a video" * 200)
    assert client.get("/video_clip?id=2").status_code == 404
    monkeypatch.setattr(api.previews, "make_clip", lambda *_: pytest.fail("tried again"))
    assert client.get("/video_clip?id=2").status_code == 404


def test_a_clip_that_takes_long_keeps_nothing_else_waiting(client, tmp_path, monkeypatch):
    """A drive can stop answering while a video is read. Neither that request
    nor the next one may wait for it."""
    import threading
    import time

    import backend.api as api

    video(tmp_path / "photos" / "b.mp4", 30)
    monkeypatch.setattr(api, "CLIP_PATIENCE_SEC", 0.2)
    answers, real = threading.Event(), previews._write_clip

    def slow(path, to):
        answers.wait(10)
        return real(path, to)

    monkeypatch.setattr(previews, "_write_clip", slow)
    start = time.monotonic()
    assert [client.get("/video_clip?id=2").status_code for _ in range(2)] == [503, 503]
    assert time.monotonic() - start < 3
    answers.set()
    made = previews.clip_location(fingerprint(str(tmp_path / "photos" / "b.mp4")))
    while not os.path.exists(made) and time.monotonic() - start < 10:
        time.sleep(0.05)
    assert client.get("/video_clip?id=2").status_code == 200


@pytest.mark.parametrize("trouble", ["no room", "gone meanwhile"])
def test_a_clip_that_failed_for_a_moment_is_tried_again(client, tmp_path, monkeypatch, trouble):
    path = tmp_path / "photos" / "b.mp4"
    video(path, 30)
    real = previews._write_clip

    def fails(source, to):
        if trouble == "no room":
            raise OSError("no room")
        path.rename(path.with_suffix(".away"))
        return False

    monkeypatch.setattr(previews, "_write_clip", fails)
    assert client.get("/video_clip?id=2").status_code == 503
    if trouble == "gone meanwhile":
        path.with_suffix(".away").rename(path)
    monkeypatch.setattr(previews, "_write_clip", real)
    assert client.get("/video_clip?id=2").status_code == 200
