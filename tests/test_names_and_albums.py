"""Renaming a photo and making albums change what SortaPix shows, and no file."""
import io
import json
import zipfile
from urllib.parse import unquote

import pytest

from database import db, photos

BOX = [1, 1, 9, 9]


@pytest.fixture
def client(photo_library, monkeypatch):
    from fastapi.testclient import TestClient

    import backend.api as api
    import utils.image

    monkeypatch.setattr(api, "PEOPLE_DIR", utils.image.PEOPLE_DIR)
    return TestClient(api.app, follow_redirects=False)


@pytest.fixture
def beach(photo_library):
    return photo_library.add("DSC_1.JPG")


def rename(client, media_id, name):
    return client.post("/rename_file", json={"id": media_id, "new_name": name})


def name_of(client, media_id):
    """Its name, which has to be the same everywhere it is shown."""
    [tile] = [tile for group in client.get("/search_lazy").json() for tile in group["tiles"]
              if tile["id"] == media_id]
    assert client.get(f"/metadata/{media_id}").json()["filename"] == tile["name"]
    return tile["name"]


# Names

def test_a_new_name_is_shown_and_downloaded_and_the_file_keeps_its_own(client, photo_library, beach, untouched):
    with untouched(photo_library.folder):
        response = rename(client, beach, "  Beach day.jpg ")
        assert response.status_code == 200 and "Beach day.jpg" in response.json()["message"]
        assert name_of(client, beach) == "Beach day.jpg"
        assert "Beach day.jpg" in unquote(client.get(f"/download/{beach}").headers["content-disposition"])
    assert photos.find(beach).path == str(photo_library.folder / "DSC_1.JPG")


@pytest.mark.parametrize("given, shown", [
    ("Beach", "Beach.JPG"), ("Beach.jpeg", "Beach.jpeg"), ("Dr. Who", "Dr. Who.JPG"), ("page.html", "page.html.JPG"),
    ("clip.mp4", "clip.mp4.JPG"), ("Beach.", "Beach.JPG"), ("Strand Zoë 東京", "Strand Zoë 東京.JPG")])
def test_the_ending_stays_that_of_the_file(client, beach, given, shown):
    assert rename(client, beach, given).status_code == 200
    assert name_of(client, beach) == shown


@pytest.mark.parametrize("back", ["", "   ", "DSC_1.JPG"])
def test_the_name_of_the_file_can_be_had_back(client, photo_library, beach, back):
    rename(client, beach, "Beach")
    assert rename(client, beach, back).status_code == 200
    assert name_of(client, beach) == "DSC_1.JPG"
    assert photo_library.row(beach)["Shown_Name"] is None


@pytest.mark.parametrize("name", ["a/b.jpg", "a\\b.jpg", "../b.jpg", ".", "what?.jpg", "con.jpg", "a\nb.jpg", "é" * 101,
                                  "a" * 199, "\ud800.jpg", 5, None, ["a.jpg"]])
def test_a_name_no_file_could_have_is_refused(client, beach, name):
    body = json.dumps({"id": beach, "new_name": name})
    response = client.post("/rename_file", content=body, headers={"Content-Type": "application/json"})
    assert response.status_code == 400 and response.json()["error"]
    assert name_of(client, beach) == "DSC_1.JPG"


def test_two_photos_may_share_a_name(client, photo_library, beach):
    other = photo_library.add("DSC_2.JPG")
    for media_id in (beach, other):
        assert rename(client, media_id, "Beach").status_code == 200
        assert name_of(client, media_id) == "Beach.JPG"


def test_a_name_follows_a_photo_that_moves_and_needs_no_file(client, photo_library, beach):
    from backend.survey import survey
    from database import folders

    photo_library.folder.joinpath("new").mkdir()
    photo_library.folder.joinpath("DSC_1.JPG").rename(photo_library.folder / "new" / "DSC_9.JPG")
    assert rename(client, beach, "Beach").status_code == 200
    survey(folders.listed()[0])
    assert photos.find(beach).path.endswith("DSC_9.JPG")
    assert name_of(client, beach) == "Beach.JPG"


def test_stacks_and_the_hidden_page_show_the_new_names(client, photo_library, beach):
    from database import stack_store

    other = photo_library.add("DSC_2.JPG")
    stack_store.stack_together([beach, other])
    for media_id, name in ((beach, "First"), (other, "Second")):
        rename(client, media_id, name)
    [group] = client.get("/search_lazy").json()
    [tile] = group["tiles"]
    assert {tile["name"], *(member["name"] for member in tile["stack"])} == {"First.JPG", "Second.JPG"}
    assert {member["name"] for member in stack_store.stack_members(beach)} == {"First.JPG", "Second.JPG"}
    assert {tile["name"] for tile in stack_store.fold_ids([beach])} == {"First.JPG"}
    photos.hide([beach])
    assert "First.JPG" in client.get("/hidden").text


# Albums and downloads of a person

@pytest.fixture
def many(photo_library):
    ids = [photo_library.add(f"{number}.jpg") for number in range(150)]
    for media_id in ids:
        db.add_manual_face(media_id, "Anna", BOX)
    return ids


def in_albums():
    conn = db._connect()
    try:
        return sorted(row[0] for row in conn.execute("SELECT Media_ID_FKey FROM AlbumXREFMedia"))
    finally:
        conn.close()


def test_an_album_from_a_person_has_all_their_photos_once(client, photo_library, many, untouched):
    db.add_manual_face(many[0], "Anna", [20, 20, 30, 30])
    photos.hide(many[-1:])
    assert db.person_media("Anna") == many[:-1]
    before = sorted(photo_library.root.rglob("albums"))
    with untouched(photo_library.folder):
        for _ in range(2):
            assert client.post("/create_album_from_person", json={"name": "Anna"}).status_code == 200
            assert in_albums() == many[:-1]
    assert sorted(photo_library.root.rglob("albums")) == before
    assert [album["name"] for album in db.get_albums()] == ["Anna"]


def test_a_person_is_described_from_all_their_photos(client, photo_library, many):
    video = photo_library.add("clip.mp4", Size=9_000_000, Modified=5.0)
    db.add_manual_face(video, "Anna", BOX)
    about = client.get("/person_details/Anna").json()
    assert (about["total"], about["images"], about["videos"]) == (151, 150, 1)
    assert (about["max_size"], about["first_seen"]) == (9_000_000, 5.0)
    assert client.get("/person_details/Nobody").status_code == 404


@pytest.mark.parametrize("person", ["Anna", "Zoë 東京"])
def test_the_photos_of_a_person_are_downloaded_under_their_shown_names(client, photo_library, beach, person):
    other = photo_library.add("DSC_2.JPG")
    for media_id in (beach, other):
        db.add_manual_face(media_id, person, BOX)
        rename(client, media_id, "Beach")
    response = client.get(f"/export_person/{person}")
    assert response.status_code == 200
    assert unquote(response.headers["content-disposition"]).endswith(f"{person}_collection.zip")
    assert zipfile.ZipFile(io.BytesIO(response.content)).namelist() == ["Beach.JPG", "Beach (2).JPG"]
