"""Removing one wrongly detected face must leave every other face alone, and
must still hold when the photo is analyzed again."""
import json
import sqlite3

import numpy as np
import pytest

pytestmark = pytest.mark.slow

TIRE = [400, 400, 600, 600]
FACE = [100, 100, 200, 220]


@pytest.fixture
def library(tmp_path, monkeypatch):
    """photo.jpg holds a named person and a tire saved as "Person 7"."""
    import analyzer.identities as identities_module
    import backend.api as api
    from analyzer.identities import IdentityRegistry
    from database import db

    media, people, blacklist = tmp_path / "media", tmp_path / "people", tmp_path / "blacklist.json"
    media.mkdir()
    people.mkdir()
    for name in ("photo.jpg", "other.jpg"):
        (media / name).write_bytes(b"photo")
    for name in ("Known Person", "Person 7"):
        (people / f"{name}.jpg").write_bytes(b"crop")
        (people / f"{name}.npy").write_bytes(b"embedding")
    blacklist.write_text(json.dumps(["Person 7", "Hidden Person"]))

    registry = IdentityRegistry()
    registry.add("Known Person", np.ones(4))
    registry.add("Person 7", np.ones(4))
    monkeypatch.setattr(identities_module, "registry", registry)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "metadata.db"))
    monkeypatch.setattr(db, "PERMANENT_MEDIA_DIR", str(media))
    monkeypatch.setattr(api, "PERMANENT_MEDIA_DIR", str(media))
    monkeypatch.setattr(api, "PEOPLE_DIR", str(people))
    monkeypatch.setattr(api, "BLACKLIST_PATH", str(blacklist))
    db.init_db()
    save(db, media / "photo.jpg", ("Known Person", FACE), ("Person 7", TIRE))
    return tmp_path


@pytest.fixture
def client(library):
    from fastapi.testclient import TestClient

    import backend.api as api

    return TestClient(api.app)


def save(db, path, *faces):
    db.insert_metadata(str(path), {"faces": [
        {"label": label, "box": box, "confidence": 0.9} for label, box in faces]})


def faces_in(name):
    from database import db

    conn = sqlite3.connect(db.DB_PATH)
    rows = conn.execute("""
        SELECT P.Description, X.Box_X1 FROM MediaXREFPerson X
        JOIN Person P ON P.ID = X.Person_ID_FKey JOIN Media M ON M.ID = X.Media_ID_FKey
        WHERE M.Path = ? ORDER BY X.Box_X1""", (name,)).fetchall()
    conn.close()
    return rows


def number(name="photo.jpg"):
    from database import db

    return db.media_id_for_path(name)


def reject(client, box=TIRE, media_id=None):
    return client.post("/not_a_face", json={"media_id": media_id or number(), "box": box})


def test_only_the_chosen_box_is_removed(library, client):
    assert reject(client).status_code == 200
    assert faces_in("photo.jpg") == [("Known Person", 100)]


def test_a_face_the_user_named_can_be_removed_too(library, client):
    from database import db

    db.correct_face_tag(number(), "Person 7", "Known Person", TIRE)
    assert reject(client).status_code == 200
    assert faces_in("photo.jpg") == [("Known Person", 100)]


def test_an_unnamed_person_with_no_faces_left_is_removed(library, client):
    from analyzer import identities

    reject(client)

    assert sorted(p.name for p in (library / "people").iterdir()) == ["Known Person.jpg", "Known Person.npy"]
    assert identities.registry.labels() == {"Known Person"}
    # The number is handed out again later, and must not start out hidden.
    assert json.loads((library / "blacklist.json").read_text()) == ["Hidden Person"]


def test_an_unnamed_person_seen_in_another_photo_is_kept(library, client):
    from analyzer import identities
    from database import db

    save(db, library / "media" / "other.jpg", ("Person 7", FACE))
    reject(client)

    assert (library / "people" / "Person 7.jpg").exists()
    assert "Person 7" in identities.registry.labels()
    assert faces_in("other.jpg") == [("Person 7", 100)]


def test_a_person_the_user_named_is_kept_without_any_faces(library, client):
    from analyzer import identities

    reject(client, FACE)

    assert (library / "people" / "Known Person.jpg").exists()
    assert "Known Person" in identities.registry.labels()


def test_a_removed_face_is_remembered_for_that_photo_only(library, client):
    from database import db

    save(db, library / "media" / "other.jpg", ("Person 7", FACE))
    reject(client)

    assert db.rejected_face_boxes(str(library / "media" / "photo.jpg")) == [tuple(TIRE)]
    assert db.rejected_face_boxes(str(library / "media" / "other.jpg")) == []


def test_drawing_a_face_there_again_undoes_the_removal(library, client):
    from database import db

    reject(client)
    db.add_manual_face(number(), "Known Person", [405, 402, 598, 601])

    assert db.rejected_face_boxes("photo.jpg") == []


@pytest.mark.parametrize("box", [None, [], [1, 2, 3], [1, 2, 3, "4"], "1234", [1, 2, 3, None]])
def test_an_incomplete_box_is_refused(library, client, box):
    assert reject(client, box).status_code == 400
    assert len(faces_in("photo.jpg")) == 2


@pytest.mark.parametrize("box, media_id", [([1, 1, 9, 9], None), (TIRE, 999)])
def test_a_face_that_is_not_there_changes_nothing(library, client, box, media_id):
    from database import db

    assert reject(client, box, media_id).status_code == 404
    assert len(faces_in("photo.jpg")) == 2
    assert db.rejected_face_boxes("photo.jpg") == []


def test_a_path_is_refused(library, client):
    assert reject(client, media_id="../photo.jpg").status_code == 400


def test_analyzing_again_does_not_bring_the_tire_back(library, client, categorize, monkeypatch):
    """The tire must not be matched or named at all, or it would be saved as a
    new person even though the photo no longer shows it."""
    from analyzer.faces import Face

    def found(box):
        return Face(box=np.array(box), score=0.9, row=None)

    named = []
    monkeypatch.setattr(categorize, "extract_faces", lambda image: [
        (image[:9, :9], "tire", found([402, 399, 601, 600])), (image[:9, :9], "face", found(FACE))])
    monkeypatch.setattr(categorize, "identify_face",
                        lambda crop, seen, embedding: named.append(embedding) or "Known Person")
    reject(client)

    from PIL import Image

    path = library / "media" / "photo.jpg"
    Image.fromarray(np.random.default_rng(0).integers(0, 255, (700, 700, 3), dtype=np.uint8)).save(path)
    monkeypatch.setattr(categorize.db, "has_been_processed", lambda file_path: False)
    categorize.save_look(str(path), categorize.look_at_file(str(path)))

    assert named == ["face"]
    assert faces_in("photo.jpg") == [("Known Person", 100)]


def remove_group(client, name):
    return client.post("/not_a_person", json={"name": name})


def test_a_whole_group_is_removed_without_touching_other_faces(library, client):
    from analyzer import identities
    from database import db

    refs = library / "people" / "Person 7" / "refs"
    refs.mkdir(parents=True)
    (refs / "000.jpg").write_bytes(b"crop")
    save(db, library / "media" / "other.jpg", ("Person 7", FACE), ("Known Person", TIRE))

    assert remove_group(client, "Person 7").status_code == 200

    assert faces_in("photo.jpg") == [("Known Person", 100)]
    assert faces_in("other.jpg") == [("Known Person", 400)]
    assert db.rejected_face_boxes("photo.jpg") == [tuple(TIRE)]
    assert db.rejected_face_boxes("other.jpg") == [tuple(FACE)]
    assert sorted(p.name for p in (library / "people").iterdir()) == ["Known Person.jpg", "Known Person.npy"]
    assert identities.registry.labels() == {"Known Person"}
    assert (library / "media" / "photo.jpg").exists() and (library / "media" / "other.jpg").exists()


def test_a_group_the_user_named_can_be_removed(library, client):
    from analyzer import identities

    assert remove_group(client, "Known Person").status_code == 200
    assert faces_in("photo.jpg") == [("Person 7", 400)]
    assert identities.registry.labels() == {"Person 7"}


@pytest.mark.parametrize("name, status", [("Nobody", 404), ("", 400), (None, 400), (7, 400)])
def test_an_unknown_group_changes_nothing(library, client, name, status):
    assert remove_group(client, name).status_code == status
    assert len(faces_in("photo.jpg")) == 2


@pytest.mark.parametrize("name", ["..", ".", "../media", " "])
def test_a_group_whose_name_is_a_path_deletes_no_files(library, client, name):
    from database import db

    save(db, library / "media" / "other.jpg", (name, FACE))
    assert remove_group(client, name).status_code == 200
    assert faces_in("other.jpg") == []
    assert (library / "media" / "photo.jpg").exists()
    assert len(list((library / "people").iterdir())) == 4
