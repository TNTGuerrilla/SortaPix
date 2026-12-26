"""Names and paths sent by a client must stay inside the folder they are meant
for, and another site's pages must not be able to change anything."""
import os
import shutil
import sqlite3
import subprocess
import types
from urllib.parse import quote

import cv2
import numpy as np
import pytest

from conftest import at

pytestmark = pytest.mark.slow

SEPARATORS = ["/", "\\"] if os.name == "nt" else ["/"]
UNSAFE_NAMES = [f"..{separator}decoy" for separator in SEPARATORS]
UNSTORABLE_NAMES = ["a?b", "ab:c", 'a"b', "a|b", "a*b", "a<b", "a>b", "a\x07b", "x" * 300]


@pytest.fixture(scope="module")
def empty_database(tmp_path_factory):
    """A database holding only photo.jpg, made once because creating one is slow."""
    from database import db

    path = tmp_path_factory.mktemp("database") / "metadata.db"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(db, "DB_PATH", str(path))
        db.init_db()
    conn = sqlite3.connect(path)
    conn.close()
    return path


@pytest.fixture
def library(tmp_path, monkeypatch, empty_database):
    """A scratch library with one indexed photo. Every folder has a decoy file
    just outside it, and the decoys share one name so "../decoy" reaches one."""
    import analyzer.registry as model_registry
    import backend.api as api
    import utils.image as image_utils
    from database import db, folders

    root = tmp_path / "app"
    media, people, staging, thumbs = (root / name for name in ("media", "people", "staging", "thumbs"))
    for folder in (media, people, staging, thumbs):
        folder.mkdir(parents=True)
    photo = np.full((120, 160, 3), 128, dtype=np.uint8)
    for path in (media / "photo.jpg", root / "decoy.jpg", people / "Known.jpg"):
        cv2.imwrite(str(path), photo)
    (root / "decoy.txt").write_text("secret")

    monkeypatch.setattr(db, "DB_PATH", str(root / "metadata.db"))
    monkeypatch.setattr("config.THUMBNAIL_DIR", str(thumbs))
    monkeypatch.setattr("config.PEOPLE_DIR", str(people))
    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(people))
    monkeypatch.setattr(api, "PEOPLE_DIR", str(people))
    monkeypatch.setattr(api, "TEMP_UPLOAD_DIR", str(staging))
    monkeypatch.setattr(api, "THUMBNAIL_DIR", str(thumbs))
    monkeypatch.setattr(model_registry.models, "analysis_failure", lambda: None)
    shutil.copy(empty_database, root / "metadata.db")
    folders.add(media)
    conn = sqlite3.connect(root / "metadata.db")
    conn.execute("INSERT INTO Media (Path, Modified, Size) VALUES (?, 0, 1)", (at("photo.jpg"),))
    conn.commit()
    conn.close()

    # Analysis and learning need the models, and are recorded instead.
    queued, learned = [], []

    async def process_upload(path, **kwargs):
        queued.append(path)

    def learn(name, image_path, box, **kwargs):
        learned.append((name, image_path))
        return True, photo[:50, :50]

    monkeypatch.setattr(api, "process_upload", process_upload)
    monkeypatch.setattr(api, "_learn_on_worker", learn)
    return types.SimpleNamespace(root=root, media=media, people=people, staging=staging,
                                 thumbs=thumbs, queued=queued, learned=learned)


@pytest.fixture
def client(library):
    from fastapi.testclient import TestClient

    import backend.api as api

    return TestClient(api.app, follow_redirects=False, raise_server_exceptions=False)


def add_row(library, path):
    """The number of a new photo in the database, wherever its path leads from
    the folder of photos."""
    path = os.path.join(library.media, *path.split("/")) if ".." not in path.split("/") else f"{library.media}/{path}"
    conn = sqlite3.connect(library.root / "metadata.db")
    media_id = conn.execute("INSERT INTO Media (Path, Modified, Size) VALUES (?, 0, 1)", (path,)).lastrowid
    conn.commit()
    conn.close()
    return media_id


def snapshot(library):
    """Every file and folder, and every person in the database."""
    outer = library.root.parent
    files = {str(path.relative_to(outer)): path.read_bytes() if path.is_file() else None
             for path in outer.rglob("*") if path.name != "metadata.db"}
    conn = sqlite3.connect(library.root / "metadata.db")
    people = conn.execute("SELECT Description FROM Person").fetchall()
    faces = conn.execute("SELECT COUNT(*) FROM MediaXREFPerson").fetchone()
    media = conn.execute("SELECT Path FROM Media").fetchall()
    conn.close()
    return files, people, faces, media


def upload(client, name, content=b"new"):
    return client.post("/upload", files={"file": (name, content, "image/jpeg")})


# Uploads

@pytest.mark.parametrize("prefix", ["../", "..\\", "../../app/", "C:\\no-such-folder\\", "/no-such-folder/", "a/b\\"])
def test_an_upload_keeps_only_the_last_part_of_its_name(library, client, prefix):
    decoy = (library.root / "decoy.jpg").read_bytes()

    assert upload(client, f"{prefix}decoy.jpg").status_code == 200

    assert [path.name for path in library.staging.iterdir()] == ["decoy.jpg"]
    assert (library.staging / "decoy.jpg").read_bytes() == b"new"
    assert (library.root / "decoy.jpg").read_bytes() == decoy
    assert [os.path.abspath(path) for path in library.queued] == [str(library.staging / "decoy.jpg")]


@pytest.mark.parametrize("name", ["../../probe.py", "..\\..\\probe.py", "probe.py", "page.html", "drawing.svg",
                                  "photo", "photo.jpg/", "..", ".jpg", "../.jpg", "photo.jpg.exe"])
def test_an_upload_that_is_not_a_named_photo_or_video_is_refused(library, client, name):
    before = snapshot(library)

    response = upload(client, name)

    assert response.status_code == 400
    assert response.json()["error"]
    assert snapshot(library) == before
    assert library.queued == []


@pytest.mark.parametrize("name", ["photo one.JPG", "scan.jpeg", "a.png", "anim.gif", "old.bmp", "clip.mp4",
                                  "clip.MOV", "clip.avi", "clip.mkv", "clip.webm", "José 東京.jpg", "..two.dots.jpg"])
def test_photos_and_videos_are_still_accepted_under_their_own_names(library, client, name):
    response = upload(client, name)

    assert response.status_code == 200
    assert response.json() == {"status": "upload received", "filename": name}
    assert [path.name for path in library.staging.iterdir()] == [name]


def test_an_upload_name_no_file_can_have_is_made_usable(library, client):
    response = upload(client, "10:30 party?.jpg")

    assert response.status_code == 200
    assert response.json()["filename"] == "10_30 party_.jpg"
    assert (library.staging / "10_30 party_.jpg").read_bytes() == b"new"


def test_an_upload_does_not_overwrite_a_staged_one_of_the_same_name(library, client):
    for content in (b"first", b"second", b"third"):
        assert upload(client, "same.jpg", content).status_code == 200

    assert len(set(library.queued)) == 3
    staged = [open(path, "rb").read() for path in library.queued]
    assert staged == [b"first", b"second", b"third"]
    # The name decides what the photo is called in the library.
    assert {os.path.basename(path) for path in library.queued} == {"same.jpg"}


def test_a_second_upload_leaves_no_folder_behind_once_it_is_in_the_library(library, client, monkeypatch):
    import backend.api as api

    async def move_to_library(path, **kwargs):
        shutil.move(path, library.media / f"{len(library.queued)}.jpg")
        library.queued.append(path)

    (library.staging / "same.jpg").write_bytes(b"left from before")
    monkeypatch.setattr(api, "process_upload", move_to_library)

    assert upload(client, "same.jpg").status_code == 200

    assert (library.media / "0.jpg").read_bytes() == b"new"
    assert [path.name for path in library.staging.iterdir()] == ["same.jpg"]


# People

PHOTO = 1  # the number of photo.jpg


def add_face(client, name, media_id=PHOTO):
    return client.post("/manual_add_face", json={"media_id": media_id, "name": name, "box": [1, 1, 50, 50]})


def correct_face(client, name, media_id=PHOTO):
    return client.post("/correct_face_instance", json={
        "media_id": media_id, "old_name": "Known", "new_name": name, "box": [1, 1, 50, 50]})


def save_avatar(client, name):
    return client.post("/api/save_avatar", files={"file": ("avatar.jpg", b"new", "image/jpeg")},
                       data={"type": "person", "target": name, "original_id": PHOTO})


def create_album(client, name):
    return client.post("/create_album_from_person", json={"name": name})


@pytest.mark.parametrize("name", [*UNSAFE_NAMES, "..", "...", ".. .", *UNSTORABLE_NAMES])
@pytest.mark.parametrize("send", [add_face, correct_face, save_avatar, create_album])
def test_an_unusable_person_name_is_refused_before_anything_changes(library, client, send, name):
    before = snapshot(library)

    response = send(client, name)

    assert response.status_code == 400
    assert "cannot be used" in response.json()["error"]
    assert snapshot(library) == before
    assert library.learned == []


@pytest.mark.parametrize("name", [["Known"], {"a": 1}, 5])
@pytest.mark.parametrize("send", [add_face, correct_face, create_album])
def test_a_person_name_must_be_text(library, client, send, name):
    before = snapshot(library)
    assert send(client, name).status_code == 400
    assert snapshot(library) == before


@pytest.mark.parametrize("name", ["Zoë", "東京 花子", "Sam O'Neil Jr.", "Dr. A & B"])
def test_ordinary_names_still_work(library, client, name):
    assert add_face(client, name).status_code == 200
    assert correct_face(client, name).status_code == 200
    assert (library.people / f"{name}.jpg").is_file()
    assert save_avatar(client, name).status_code == 200
    assert (library.people / f"{name}.jpg").read_bytes() == b"new"
    assert client.get(f"/api/person_avatar/{name}").content == b"new"
    assert create_album(client, name).status_code == 200
    assert name in client.get("/albums").text.replace("&#39;", "'").replace("&amp;", "&")
    assert [path.name for path in library.media.iterdir()] == ["photo.jpg"]


def test_a_new_face_name_is_stripped_like_its_files_are(library, client):
    assert add_face(client, "  New ").status_code == 200

    assert snapshot(library)[1] == [("New",)]
    assert (library.people / "New.jpg").is_file()
    assert library.learned[0][0] == "New"


@pytest.mark.parametrize("media_id, status", [("../decoy.jpg", 400), ("photo.jpg", 400), (".", 400), (2, 404), (-1, 404)])
@pytest.mark.parametrize("send", [add_face, correct_face])
def test_a_face_needs_a_photo_of_the_library(library, client, send, media_id, status):
    before = snapshot(library)

    response = send(client, "New", media_id)

    assert response.status_code == status
    assert snapshot(library) == before
    assert library.learned == []


@pytest.mark.parametrize("name", UNSAFE_NAMES)
def test_an_avatar_outside_the_people_folder_is_not_served(library, client, name):
    placeholder = open("static/video-placeholder.png", "rb").read() \
        if os.path.exists("static/video-placeholder.png") else None
    decoy = (library.root / "decoy.jpg").read_bytes()
    for encoded in (quote(name, safe=""), quote(quote(name, safe=""), safe="")):
        response = client.get(f"/api/person_avatar/{encoded}")
        assert response.content != decoy
        if placeholder is not None:
            assert response.content == placeholder


# Files in the library

OUTSIDE_FILES = [*(f"..{s}decoy.jpg" for s in SEPARATORS), "{root}/decoy.jpg", "../media-private/decoy.jpg"]


@pytest.mark.parametrize("url", ["/download/{}", "/media_proxy?id={}", "/metadata/{}",
                                 "/image_thumb?id={}", "/video_thumb?id={}", "/open_directory?id={}"])
@pytest.mark.parametrize("path", OUTSIDE_FILES)
def test_a_file_outside_the_library_is_not_reached(library, client, monkeypatch, url, path):
    """Neither by its path, nor through a row of the database that leads there."""
    # A folder that only starts with the library's name is not the library.
    (library.root / "media-private").mkdir()
    shutil.copy(library.root / "decoy.jpg", library.root / "media-private")
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: pytest.fail("opened a folder"))
    path = path.replace("{root}", str(library.root))
    row = add_row(library, path)
    before = snapshot(library)

    method = "POST" if url.startswith("/open_directory") else "GET"
    # Starlette itself answers 404 when a decoded "/" does not fit the route.
    assert client.request(method, url.format(quote(path, safe=""))).status_code in (404, 422)
    assert client.request(method, url.format(row)).status_code == 404
    assert snapshot(library) == before


def test_library_files_are_still_served(library, client):
    (library.media / "trip").mkdir()
    shutil.copy(library.media / "photo.jpg", library.media / "trip" / "a..b.jpg")
    content = (library.media / "photo.jpg").read_bytes()

    for photo, name in ((PHOTO, "photo.jpg"), (add_row(library, "trip/a..b.jpg"), "a..b.jpg")):
        assert client.get(f"/download/{photo}").content == content
        assert client.get(f"/media_proxy?id={photo}").content == content
        assert client.get(f"/image_thumb?id={photo}").status_code == 200
        assert client.get(f"/metadata/{photo}").json()["filename"] == name


def rename_file(client, photo, new):
    return client.post("/rename_file", json={"id": photo, "new_name": new})


@pytest.mark.parametrize("outside", [*(f"..{s}moved.jpg" for s in SEPARATORS), "{root}/moved.jpg", ".", "", 5])
def test_a_photo_cannot_be_renamed_out_of_the_library(library, client, outside):
    if isinstance(outside, str):
        outside = outside.replace("{root}", str(library.root))
    before = snapshot(library)

    assert rename_file(client, PHOTO, outside).status_code == 400
    assert snapshot(library) == before


@pytest.mark.parametrize("outside", [*(f"..{s}decoy.jpg" for s in SEPARATORS), "{root}/decoy.jpg"])
def test_an_outside_file_cannot_be_renamed_into_the_library(library, client, outside):
    row = add_row(library, outside.replace("{root}", str(library.root)))
    before = snapshot(library)

    assert rename_file(client, row, "stolen.jpg").status_code == 404
    assert snapshot(library) == before


def test_a_photo_is_still_renamed(library, client):
    assert rename_file(client, PHOTO, "beach.jpg").status_code == 200

    assert not (library.media / "photo.jpg").exists()
    assert (library.media / "beach.jpg").is_file()
    assert snapshot(library)[3] == [(at("beach.jpg"),)]


@pytest.mark.parametrize("new", ["page.html", "drawing.svg", "script.py", "photo"])
def test_a_photo_cannot_be_renamed_to_another_kind_of_file(library, client, new):
    """The browser would run a page that had been uploaded as a photo."""
    before = snapshot(library)

    assert rename_file(client, PHOTO, new).status_code == 400
    assert snapshot(library) == before


def test_a_file_that_cannot_be_analyzed_can_be_renamed_if_it_stays_that_kind(library, client):
    (library.media / "phone.HEIC").write_bytes(b"heic")

    assert rename_file(client, add_row(library, "phone.HEIC"), "beach.heic").status_code == 200
    assert (library.media / "beach.heic").read_bytes() == b"heic"


# Requests from other sites

FOREIGN = [{"origin": "http://evil.example"}, {"origin": "null"}, {"origin": "http://testserver:9000"},
           {"origin": "http://evil.example", "sec-fetch-site": "cross-site"},
           {"sec-fetch-site": "same-site", "origin": "http://other.testserver"}]
OWN = [{}, {"origin": "http://testserver"}, {"sec-fetch-site": "same-origin", "origin": "http://testserver"},
       {"sec-fetch-site": "none"}]


def test_no_route_that_changes_something_accepts_another_sites_page(library, client):
    """Covers routes added later too: every method but GET and HEAD, everywhere."""
    from fastapi.routing import APIRoute

    import backend.api as api

    before = snapshot(library)
    sent = 0
    for route in api.app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in route.methods - {"GET", "HEAD"}:
            url = "/".join("1" if part.startswith("{") else part for part in route.path.split("/"))
            for headers in FOREIGN:
                # text/plain is what a form can use to send JSON to a route
                # that does not look at the content type.
                response = client.request(method, url, content='{"name": "New"}',
                                          headers={"content-type": "text/plain", **headers})
                assert response.status_code == 403, (method, url, headers)
                sent += 1
    assert sent > 100
    assert snapshot(library) == before


@pytest.mark.parametrize("headers", OWN)
def test_the_apps_own_pages_and_other_programs_can_make_changes(library, client, headers):
    response = client.post("/upload", files={"file": ("new.jpg", b"new", "image/jpeg")}, headers=headers)
    assert response.status_code == 200


@pytest.fixture
def actions(monkeypatch):
    """What the routes that act on this computer did, instead of doing it."""
    import tkinter
    from tkinter import filedialog

    import backend.api as api

    done = []

    async def scan():
        done.append("scan")

    monkeypatch.setattr(api, "scan_unprocessed", scan)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: done.append("open"))
    monkeypatch.setattr(tkinter, "Tk", lambda: types.SimpleNamespace(
        withdraw=lambda: None, attributes=lambda *args: None, destroy=lambda: None))
    monkeypatch.setattr(filedialog, "askdirectory", lambda: done.append("browse") or "C:/photos")
    return done


ACTING_ROUTES = [("scan", "/scan"), ("open", "/open_directory?id=1"), ("browse", "/api/browse?mode=folder")]


@pytest.mark.parametrize("action, url", ACTING_ROUTES)
def test_a_link_or_an_image_on_another_site_cannot_act_on_this_computer(library, client, actions, action, url):
    """Browsers send those as GET, often without saying which site they are from."""
    assert client.get(url).status_code == 405
    for headers in FOREIGN:
        assert client.post(url, headers=headers).status_code == 403
    assert actions == []


@pytest.mark.parametrize("headers", OWN)
@pytest.mark.parametrize("action, url", ACTING_ROUTES)
def test_the_apps_own_pages_can_scan_browse_and_open_a_folder(library, client, actions, action, url, headers):
    response = client.post(url, headers=headers)

    assert response.status_code == 200
    assert "error" not in response.json()
    assert actions == [action]


def test_another_site_can_still_link_to_a_page(library, client):
    assert client.get("/people", headers={"origin": "http://evil.example",
                                          "sec-fetch-site": "cross-site"}).status_code == 200


@pytest.mark.parametrize("headers", FOREIGN)
def test_another_site_cannot_listen_for_new_photos(library, client, headers):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/updates", headers=headers):
            pass


@pytest.mark.parametrize("headers", OWN)
def test_the_apps_own_pages_can_listen_for_new_photos(library, client, headers):
    import backend.api as api

    with client.websocket_connect("/ws/updates", headers=headers):
        assert len(api.active_connections) == 1
