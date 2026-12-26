"""Pages name a photo by its number, never by its path."""
import re
import sqlite3
from pathlib import Path

import cv2
import numpy as np
import pytest

pytestmark = pytest.mark.slow

ROOT = Path(__file__).resolve().parent.parent
ADDRESSES = ["/image_thumb?id={}", "/media_proxy?id={}", "/download/{}", "/metadata/{}",
             "/file_details/{}"]


@pytest.fixture
def media(tmp_path, monkeypatch):
    from database import folders

    folder, thumbs = tmp_path / "media", tmp_path / "thumbs"
    folder.mkdir()
    folders.add(folder)
    monkeypatch.setattr("config.THUMBNAIL_DIR", str(thumbs))
    return folder


def add(media, name, modified=1.0):
    from database import db

    path = media / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(cv2.imencode(".jpg", np.full((60, 80, 3), 128, dtype=np.uint8))[1].tobytes())
    conn = sqlite3.connect(db.DB_PATH)
    media_id = conn.execute("INSERT INTO Media (Path, Modified, Size) VALUES (?, ?, 1)", (str(path), modified)).lastrowid
    conn.commit()
    conn.close()
    return media_id


@pytest.fixture
def photo(media):
    return add(media, "photo.jpg")


@pytest.fixture
def client(media):
    from fastapi.testclient import TestClient

    import backend.api as api

    return TestClient(api.app)


def test_a_tile_names_its_photo_by_number(client, photo):
    [group] = client.get("/search_lazy").json()
    assert group["tiles"] == [{"id": photo, "name": "photo.jpg", "video": False, "modified": 1.0, "stack": []}]


def test_a_stacked_tile_lists_the_others(client, media, photo):
    from database import stack_store

    clip = add(media, "trip/clip.MP4", 2.0)
    stack_store.stack_together([photo, clip])
    [group] = client.get("/search_lazy").json()
    [tile] = group["tiles"]
    assert tile["id"] == photo
    assert tile["stack"] == [{"id": clip, "name": "clip.MP4", "video": True}]


@pytest.mark.parametrize("address", ADDRESSES)
def test_a_photo_opens_by_number_and_an_unknown_number_is_not_found(client, photo, address):
    assert client.get(address.format(photo)).status_code == 200
    for unknown in (photo + 1, -1, 2 ** 70):
        assert client.get(address.format(unknown)).status_code == 404


@pytest.mark.parametrize("address", ADDRESSES)
@pytest.mark.parametrize("text", ["../decoy.jpg", "photo.jpg", "..%5Cdecoy.jpg"])
def test_a_path_is_not_a_number(client, photo, address, text):
    assert client.get(address.format(text)).status_code in (404, 422)


def test_a_photo_in_a_subfolder_downloads_under_its_own_name(client, media):
    photo = add(media, "trip/beach day.jpg")
    response = client.get(f"/download/{photo}")
    assert response.content == (media / "trip" / "beach day.jpg").read_bytes()
    assert "beach%20day.jpg" in response.headers["content-disposition"]
    assert "trip" not in response.headers["content-disposition"]


def test_a_gallery_page_holds_the_number(client, photo):
    page = client.get("/").text
    assert f'data-id="{photo}"' in page and f"/image_thumb?id={photo}" in page
    assert "data-path" not in page


def test_no_page_puts_a_path_in_an_address():
    for file in [*ROOT.glob("templates/*.html"), *ROOT.glob("static/*.js")]:
        text = file.read_text(encoding="utf-8")
        assert not re.search(r"[?&]path=|media_path|original_path|data-path|dataset\.path", text), file.name


@pytest.mark.parametrize("address, body", [
    ("/tags", {"tag": "cat", "action": "add"}),
    ("/manual_add_face", {"name": "Known", "box": [1, 1, 9, 9]}),
    ("/correct_face_instance", {"new_name": "Known", "box": [1, 1, 9, 9]}),
    ("/not_a_face", {"box": [1, 1, 9, 9]}),
    ("/api/custom_tag_examples", {"name": "cat", "box": [1, 1, 9, 9]}),
    ("/add_to_album", {"album": "Trip"}),
    ("/set_album_cover", {"album": "Trip"}),
    ("/set_profile_picture", {"person": "Known"}),
])
def test_changes_need_the_number_of_a_photo_in_the_library(client, photo, address, body):
    assert client.post(address, json={**body, "media_id": photo + 1}).status_code == 404
    assert client.post(address, json={**body, "media_id": 2 ** 70}).status_code == 404
    for wrong in ("photo.jpg", True, None, 1.5):
        assert client.post(address, json={**body, "media_id": wrong}).status_code == 400


def test_the_details_of_a_photo_include_what_the_camera_noted(client, media):
    from PIL import Image

    media_id = add(media, "photo.jpg")
    exif = Image.Exif()
    exif[0x0110] = "Camera 5"
    exif[0x010E] = "Infinity"  # which float() takes for a number
    Image.new("RGB", (40, 30)).save(media / "photo.jpg", exif=exif)
    about = client.get(f"/file_details/{media_id}").json()
    assert about["size_bytes"] == (media / "photo.jpg").stat().st_size and about["modified"] and about["created"]
    assert about["dimensions"] == [40, 30] and about["exif"]["Model"] == "Camera 5"
    assert about["exif"]["ImageDescription"] == "Infinity"
