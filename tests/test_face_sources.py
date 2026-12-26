"""Each saved face says which photo it came from, and a person's picture is
never cut from a photo that is out of view."""
import io
import os
import types

import cv2
import numpy as np
import pytest

from analyzer.identities import IdentityRegistry
from database import db, photos
from utils import face_sources
from utils.image import save_identity, save_identity_reference

CROP = np.full((40, 40, 3), 90, np.uint8)
VECTOR = np.ones(4, np.float32)
BOX = [5, 5, 35, 35]


@pytest.fixture
def people(photo_library, monkeypatch):
    import backend.api as api
    import utils.image

    monkeypatch.setattr(api, "PEOPLE_DIR", utils.image.PEOPLE_DIR)
    # The one that the app has is shared with other tests. Imported first, or
    # the analyzer would keep this one.
    from analyzer import categorize

    known = IdentityRegistry()
    monkeypatch.setattr("analyzer.identities.registry", known)
    monkeypatch.setattr(categorize, "identity_registry", known)
    api._cut_face.cache_clear()
    return photo_library.root / "people"


@pytest.fixture
def client(people):
    from fastapi.testclient import TestClient

    import backend.api as api

    return TestClient(api.app, follow_redirects=False)


def content(library, media_id):
    return library.row(media_id)["Fingerprint"]


def source(crop):
    return face_sources.read(crop)


def both(value):
    return {"picture": value, "embedding": value}


# The files

def test_a_source_can_be_changed_in_part(people):
    crop = people / "Anna.jpg"
    assert source(crop) == {}
    face_sources.write(crop, picture=b"1", embedding=b"1")
    face_sources.write(crop, picture=b"2")
    assert source(crop) == {"picture": b"2", "embedding": b"1"}
    face_sources.replace(b"2", b"3")
    assert source(crop) == {"picture": b"3", "embedding": b"1"}


def test_a_damaged_source_is_unknown(people):
    for text in ("", "[]", '{"picture": 5, "embedding": "xyz"}'):
        (people / "Anna.source").write_text(text)
        assert source(people / "Anna.jpg") == {}


# Every way of learning a face

def test_saved_faces_say_where_they_came_from(people):
    assert source(save_identity("Anna", CROP, VECTOR, source=b"1")) == both(b"1")
    assert source(save_identity_reference("Anna", CROP, VECTOR, source=b"2")) == both(b"2")
    assert source(save_identity("Ben", CROP, VECTOR)) == {}


@pytest.mark.slow
@pytest.mark.parametrize("video", [False, True])
def test_a_person_found_by_analysis_has_a_source(photo_library, people, monkeypatch, video):
    from analyzer import categorize
    from analyzer.faces import Face

    face = Face(box=np.array(BOX), score=0.9, row=None)
    if video:
        monkeypatch.setattr(categorize, "PEOPLE_DIR", str(people))
        seen = types.SimpleNamespace(seconds={0, 5}, best=types.SimpleNamespace(embedding=VECTOR, crop=CROP, face=face))
        look = categorize.Look({"objects": {}}, lambda rejected, source: categorize.identify_video_faces([seen], 2, source))
    else:
        look = categorize.Look({"objects": {}}, lambda rejected, source: categorize.identify_photo_faces(
            [(CROP, VECTOR, face)], rejected, source))
    path = photo_library.write("a.jpg")
    from utils.fingerprint import describe
    look.metadata["file"] = describe(path)
    [found] = categorize.save_look(str(path), look)["faces"]
    assert source(people / f"{found['label']}.jpg") == both(look.metadata["file"]["fingerprint"])


@pytest.mark.slow
def test_a_changed_photo_is_followed(photo_library, people):
    from analyzer import categorize
    from backend.survey import survey
    from database import folders

    path = photo_library.write("a.jpg")
    media_id = db.insert_metadata(path, {})
    save_identity("Anna", CROP, VECTOR, source=content(photo_library, media_id))
    photo_library.write("a.jpg", color=(0, 0, 255))
    facts = path.stat()
    os.utime(path, ns=(facts.st_atime_ns, facts.st_mtime_ns + 10 ** 10))
    survey(folders.listed()[0])
    categorize.save_look(str(path), categorize.Look({"objects": {}}, lambda rejected, source: []))
    assert source(people / "Anna.jpg") == both(content(photo_library, media_id))


@pytest.fixture
def learning(monkeypatch):
    """The routes that learn a face, without the models."""
    import backend.api as api

    given = []

    def learn(name, path, box, **options):
        given.append(options["source"])
        return True, CROP

    monkeypatch.setattr(api, "_learn_on_worker", learn)
    return given


def test_a_face_marked_by_hand_has_a_source(client, photo_library, people, learning):
    media_id = photo_library.add("a.jpg")
    body = {"media_id": media_id, "box": BOX}
    assert client.post("/manual_add_face", json={**body, "name": "Anna"}).status_code == 200
    assert client.post("/correct_face_instance", json={**body, "old_name": "Anna", "new_name": "Ben"}).status_code == 200
    assert learning == [content(photo_library, media_id)] * 2
    assert source(people / "Anna.jpg") == {"picture": content(photo_library, media_id)}


@pytest.mark.slow
def test_a_learned_reference_has_a_source(photo_library, people, monkeypatch):
    from analyzer import categorize

    monkeypatch.setattr(categorize, "get_faces", lambda: None)
    monkeypatch.setattr(categorize.faces, "embed_boxed_face", lambda models, image, box: VECTOR)
    assert categorize.learn_face("Anna", np.zeros((200, 200, 3), np.uint8), (0, 0, 150, 150), source=b"1")
    assert source(people / "Anna" / "refs" / "000.jpg") == both(b"1")


def test_a_chosen_picture_has_a_source_of_its_own(client, photo_library, people):
    media_id = photo_library.add("a.jpg")
    save_identity("Anna", CROP, VECTOR, source=b"1")
    assert client.post("/api/save_avatar", files={"file": ("a.jpg", b"new", "image/jpeg")},
                       data={"type": "person", "target": "Anna", "original_id": media_id}).status_code == 200
    assert source(people / "Anna.jpg") == {"picture": content(photo_library, media_id), "embedding": b"1"}


# Renaming and merging

def rename(client, old, new):
    return client.post("/rename_person", data={"original": old, "new_name": new})


def test_sources_follow_a_rename(client, people):
    save_identity("Person 1", CROP, VECTOR, source=b"1")
    save_identity_reference("Person 1", CROP, VECTOR, source=b"2")
    assert rename(client, "Person 1", "Anna").status_code == 303
    assert source(people / "Anna.jpg") == both(b"1")
    assert source(people / "Anna" / "refs" / "000.jpg") == both(b"2")
    assert not list(people.rglob("Person 1*"))


def test_sources_stay_with_their_faces_in_a_merge(client, people, monkeypatch):
    monkeypatch.setattr("analyzer.faces.EMBEDDING_DIM", len(VECTOR))
    for name, one, two in (("Anna", b"1", b"2"), ("Ben", b"3", b"4")):
        save_identity(name, CROP, VECTOR, source=one)
        save_identity_reference(name, CROP, VECTOR, source=two)
    (people / "Ben" / "refs" / "000.npy").unlink()  # so that not all three names are taken
    assert client.post("/merge_people", json={"source": "Anna", "target": "Ben"}).status_code == 200
    assert source(people / "Ben.jpg") == both(b"3")
    refs = people / "Ben" / "refs"
    assert source(refs / "000.jpg") == both(b"4") and not (refs / "000.npy").exists()
    [other] = [crop for crop in refs.glob("*.jpg") if crop.name != "000.jpg"]
    assert source(other) == both(b"2") and other.with_suffix(".npy").exists()
    assert not list(people.rglob("Anna*"))


def test_an_embedding_that_moves_alone_keeps_its_source(client, people, monkeypatch):
    monkeypatch.setattr("analyzer.faces.EMBEDDING_DIM", len(VECTOR))
    save_identity("Anna", CROP, VECTOR, source=b"1")
    save_identity("Ben", CROP, source=b"2")
    client.post("/merge_people", json={"source": "Anna", "target": "Ben"})
    assert source(people / "Ben.jpg") == {"picture": b"2", "embedding": b"1"}


def test_removing_a_person_removes_the_source(client, photo_library, people):
    db.add_manual_face(photo_library.add("a.jpg"), "Person 1", BOX)
    save_identity("Person 1", CROP, VECTOR, source=b"1")
    assert client.post("/not_a_person", json={"name": "Person 1"}).status_code == 200
    assert list(people.iterdir()) == []


# The picture of a person

def picture(client, name="Anna"):
    response = client.get(f"/person_picture/{name}")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-cache"
    return response.content


def color(data):
    """The middle of a picture, as blue, green, red."""
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    return image[image.shape[0] // 2, image.shape[1] // 2].astype(int)


def plain(library, name, bgr):
    path = library.folder / name
    path.write_bytes(cv2.imencode(".png", np.full((60, 60, 3), bgr, np.uint8))[1].tobytes())
    return library.add(name)


def test_the_picture_falls_back_when_its_photo_is_hidden(client, photo_library, people):
    red, blue = plain(photo_library, "red.png", (0, 0, 250)), plain(photo_library, "blue.png", (250, 0, 0))
    for media_id in (red, blue):
        db.add_manual_face(media_id, "Anna", BOX)
    saved = save_identity("Anna", CROP, VECTOR, source=content(photo_library, red))
    saved = open(saved, "rb").read()
    assert picture(client) == saved

    photos.hide([red])
    assert color(picture(client))[0] > 200, "not cut from the photo that is still shown"
    photos.hide([blue])
    assert b"<svg" in picture(client)
    photos.restore([red, blue])
    assert picture(client) == saved


def test_a_picture_from_an_unknown_photo_is_shown(client, photo_library, people):
    saved = open(save_identity("Anna", CROP), "rb").read()
    assert picture(client) == saved
    face_sources.write(people / "Anna.jpg", picture=b"from an earlier library")
    assert picture(client) == saved


def test_the_clearest_face_is_cut(client, photo_library, people):
    faces = [("green.png", (0, 250, 0), 0.6), ("blue.png", (250, 0, 0), 0.95), ("red.png", (0, 0, 250), 0.7)]
    for name, bgr, confidence in faces:
        plain(photo_library, name, bgr)
        db.insert_metadata(photo_library.folder / name, {
            "faces": [{"label": "Anna", "box": BOX, "confidence": confidence}]})
    assert color(picture(client))[0] > 200
    (photo_library.folder / "blue.png").unlink()
    assert color(picture(client))[2] > 200, "the next one is used when a file is gone"


def test_someone_without_a_saved_picture_is_on_the_people_page(client, photo_library, people):
    db.add_manual_face(plain(photo_library, "blue.png", (250, 0, 0)), "Dr. A & B", BOX)
    [person] = client.get("/api/people").json()
    assert person["name"] == "Dr. A & B"
    assert color(client.get(person["thumb"]).content)[0] > 200
    assert client.get("/people").text.count('class="person-card"') == 1


def test_no_folder_with_faces_is_public(client, people):
    save_identity("Anna", CROP, VECTOR, source=b"1")
    for address in ("/faces/Anna.jpg", "/faces/Anna.npy", "/faces/Anna.source"):
        assert client.get(address).status_code == 404


# Album covers

def test_a_cropped_cover_is_shown_while_its_photo_is(client, photo_library, people):
    first, second = plain(photo_library, "red.png", (0, 0, 250)), plain(photo_library, "blue.png", (250, 0, 0))
    db.create_album("Trip")
    [album] = db.get_albums()
    for media_id in (first, second):
        db.add_media_to_album("Trip", media_id)
    crop = cv2.imencode(".jpg", np.full((20, 20, 3), (0, 250, 0), np.uint8))[1].tobytes()
    client.post("/api/save_avatar", files={"file": ("a.jpg", io.BytesIO(crop), "image/jpeg")},
                data={"type": "album", "target": "Trip", "original_id": first})
    address = f"/album_picture/{album['id']}"
    assert client.get(address).content == crop
    photos.hide([first])
    assert client.get(address).content != crop
    photos.restore([first])
    assert client.get(address).content == crop
    # Its name can be guessed, so no other address may lead to it.
    [kept] = (photo_library.root / "previews" / "albums").glob("*-*.jpg")
    client.delete(f"/delete_album/{album['id']}")
    assert not kept.exists()


@pytest.mark.parametrize("now", ["./static/thumbs", "./elsewhere"])
def test_previews_are_not_public_files(client, monkeypatch, now):
    """The default place for them is in the folder that is. Some stay there
    when another place is chosen."""
    from utils import previews

    monkeypatch.setattr("config.THUMBNAIL_DIR", "./static/thumbs")
    cover = previews.cover(999999999, 999999999)
    assert os.path.commonpath([os.path.abspath("static"), os.path.abspath(cover)]) == os.path.abspath("static")
    os.makedirs(os.path.dirname(cover), exist_ok=True)
    monkeypatch.setattr("config.THUMBNAIL_DIR", now)
    try:
        with open(cover, "wb") as file:
            file.write(b"secret")
        name = os.path.basename(cover)
        for address in (f"thumbs/albums/{name}", f"THUMBS/albums/{name}", f"css/../thumbs/albums/{name}",
                        f"thumbs%2Falbums%2F{name}", f"thumbs%5Calbums%5C{name}"):
            assert client.get(f"/static/{address}").status_code == 404, address
    finally:
        os.remove(cover)
    assert client.get("/static/style.css").status_code == 200


def test_another_photo_can_become_the_cover(client, photo_library, people):
    first, second = plain(photo_library, "red.png", (0, 0, 250)), plain(photo_library, "blue.png", (250, 0, 0))
    db.create_album("Trip")
    [album] = db.get_albums()
    for media_id in (first, second):
        db.add_media_to_album("Trip", media_id)
    address = f"/album_picture/{album['id']}"
    client.post("/set_album_cover", json={"album": "Trip", "media_id": second})
    assert color(client.get(address).content)[0] > 200
