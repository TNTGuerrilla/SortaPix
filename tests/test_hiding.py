"""Hiding photos and people for everyone, and getting them back."""
import re

import pytest

from database import db, folders, photos, stack_store

FACE = [1, 1, 20, 20]


@pytest.fixture
def client(photo_library, monkeypatch):
    from fastapi.testclient import TestClient

    import backend.api as api
    import utils.image

    monkeypatch.setattr(api, "PEOPLE_DIR", utils.image.PEOPLE_DIR)
    return TestClient(api.app)


def tiles(client, address="/search_lazy"):
    return [tile["id"] for group in client.get(address).json() for tile in group["tiles"]]


def person(library, name, *media_ids):
    (library.root / "people" / f"{name}.jpg").write_bytes(b"crop")
    for media_id in media_ids:
        db.add_manual_face(media_id, name, FACE)


def people(client):
    names = {one["name"] for one in client.get("/api/people").json()}
    page = client.get("/people").text
    assert names == set(re.findall(r'class="person-name">([^<]+)<', page))
    return names


def section(client, title):
    """The part of the Hidden screen below one heading."""
    page = client.get("/hidden").text
    assert client.get("/hidden").status_code == 200
    return re.search(rf'<section[^>]*data-section="{title}".*?</section>', page, re.S)[0]


def photos_in(html):
    return {int(number) for number in re.findall(r'data-id="(\d+)"', html)}


# Photos

def test_hide_and_restore_leave_the_file_and_everything_known(client, photo_library, untouched):
    media_id = photo_library.add("a.jpg")
    db.set_object_tag(media_id, "our farm", "add")
    db.create_album("Trip")
    db.add_media_to_album("Trip", media_id)
    person(photo_library, "Anna", media_id)
    row, about = photo_library.row(media_id), db.get_metadata(media_id)
    with untouched(photo_library.folder):
        assert client.post("/hide", json={"ids": [media_id]}).json() == {"hidden": 1, "still_in_stack": 0}
        assert tiles(client) == []
        assert client.post("/restore", json={"ids": [media_id]}).json() == {"restored": 1}
    assert tiles(client) == [media_id]
    assert photo_library.row(media_id) == row and db.get_metadata(media_id) == about
    [album] = db.get_albums()
    assert db.album_picture_ids(album["id"]) == [media_id]


def test_hiding_one_of_a_stack_leaves_the_others(client, photo_library):
    ids = [photo_library.add(f"{number}.jpg", Modified=number) for number in range(3)]
    stack_store.stack_together(ids)
    [shown] = tiles(client)
    assert client.post("/hide", json={"ids": [shown]}).json() == {"hidden": 1, "still_in_stack": 2}
    [now] = tiles(client)
    assert now in ids and now != shown


def test_several_can_be_hidden_at_once(client, photo_library):
    ids = [photo_library.add(f"{number}.jpg") for number in range(4)]
    stack_store.stack_together(ids[1:])
    assert client.post("/hide", json={"ids": ids[:3]}).json() == {"hidden": 3, "still_in_stack": 1}
    assert client.post("/hide", json={"ids": ids[:3]}).json()["hidden"] == 0
    assert client.post("/restore", json={"ids": ids}).json() == {"restored": 3}
    assert not photos.not_shown()


def test_numbers_that_are_no_photos_are_ignored(client, photo_library):
    media_id = photo_library.add("a.jpg")
    assert client.post("/hide", json={"ids": [media_id, 999, -1, 2 ** 70]}).json()["hidden"] == 1
    assert client.post("/restore", json={"ids": [media_id, 999, 2 ** 70]}).json()["restored"] == 1


@pytest.mark.parametrize("body", [{}, {"ids": "1"}, {"ids": ["1"]}, {"ids": [True]}, [1]])
def test_only_a_list_of_numbers_is_accepted(client, photo_library, body):
    photo_library.add("a.jpg")
    assert client.post("/hide", json=body).status_code == 422
    assert not photos.not_shown()


def test_another_site_cannot_hide_anything(client, photo_library):
    media_id = photo_library.add("a.jpg")
    assert client.post("/hide", json={"ids": [media_id]}, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert not photos.not_shown()


# People

def test_a_person_can_be_hidden_and_restored(client, photo_library):
    media_id = photo_library.add("a.jpg")
    person(photo_library, "Anna", media_id)
    person(photo_library, "Ben", media_id)
    assert client.post("/hide_person", json={"name": "Anna"}).status_code == 200
    assert people(client) == {"Ben"}
    assert tiles(client) == [media_id], "the photos of a hidden person stay"
    assert "Anna" in section(client, "hidden")
    assert client.post("/restore_person", json={"name": "Anna"}).status_code == 200
    assert people(client) == {"Anna", "Ben"}
    assert "Anna" not in client.get("/hidden").text


def test_someone_without_photos_can_be_hidden(client, photo_library):
    """There may be a picture of them, but no photo in the library."""
    person(photo_library, "Anna")
    assert client.post("/hide_person", json={"name": "Anna"}).status_code == 200
    assert people(client) == set()
    assert client.post("/hide_person", json={"name": "Nobody"}).status_code == 404


def test_a_hidden_person_stays_hidden_when_renamed(client, photo_library):
    person(photo_library, "Person 7", photo_library.add("a.jpg"))
    client.post("/hide_person", json={"name": "Person 7"})
    client.post("/rename_person", data={"original": "Person 7", "new_name": "Anna"}, follow_redirects=False)
    assert people(client) == set() and "Anna" in section(client, "hidden")


@pytest.mark.parametrize("hidden, shown_after", [("source", {"target"}), ("target", set())])
def test_a_merged_person_is_as_hidden_as_the_one_they_became(client, photo_library, hidden, shown_after):
    """Merging a hidden person into a shown one keeps the latter shown."""
    for name in ("source", "target"):
        person(photo_library, name, photo_library.add(f"{name}.jpg"))
    client.post("/hide_person", json={"name": hidden})
    client.post("/merge_people", json={"source": "source", "target": "target"})
    assert people(client) == shown_after


def test_a_person_page_offers_what_can_be_done(client, photo_library):
    person(photo_library, "Anna", photo_library.add("a.jpg"))
    assert 'data-hidden="false"' in client.get("/people/Anna").text
    client.post("/hide_person", json={"name": "Anna"})
    assert 'data-hidden="true"' in client.get("/people/Anna").text


# The Hidden screen

def test_the_hidden_screen_lists_hidden_photos_people_and_missing_photos(client, photo_library):
    shown, hidden, missing, both, outside = (
        photo_library.add(name) for name in ("a.jpg", "b.jpg", "c.jpg", "d.jpg", "out/e.jpg"))
    person(photo_library, "Anna", shown)
    client.post("/hide", json={"ids": [hidden, both, outside]})
    client.post("/hide_person", json={"name": "Anna"})
    conn = db._connect()
    conn.execute("UPDATE Media SET Missing_Since = 1 WHERE ID IN (?, ?)", (missing, both))
    conn.commit()
    conn.close()
    folders.choose(photo_library.folder / "out", False)

    assert photos_in(section(client, "hidden")) == {hidden, both}
    assert "Anna" in section(client, "hidden")
    assert photos_in(section(client, "missing")) == {missing}


def test_the_hidden_screen_says_when_there_is_nothing(client, photo_library):
    photo_library.add("a.jpg")
    page = client.get("/hidden").text
    assert "data-section" not in page and "Nothing is hidden" in page


def test_a_missing_photo_is_still_recognizable(client, photo_library):
    media_id = photo_library.add("a.jpg")
    assert client.get(f"/image_thumb?id={media_id}").status_code == 200
    (photo_library.folder / "a.jpg").unlink()
    assert client.get(f"/image_thumb?id={media_id}").status_code == 200
    assert client.get(f"/metadata/{media_id}").json()["filename"] == "a.jpg"
    response = client.get(f"/file_details/{media_id}")
    assert response.status_code == 404
    assert response.json()["detail"] == f"This photo's file was not found: {photo_library.folder / 'a.jpg'}"


def test_a_long_list_is_cut_off(client, photo_library, monkeypatch):
    monkeypatch.setattr("backend.hidden.AT_MOST", 2)
    ids = [photo_library.add(f"{number}.jpg") for number in range(3)]
    client.post("/hide", json={"ids": ids})
    part = section(client, "hidden")
    assert len(photos_in(part)) == 2 and "2 of 3" in part


# What is gone

def test_no_route_deletes_a_file(client, photo_library, untouched):
    media_id = photo_library.add("a.jpg")
    with untouched(photo_library.folder):
        assert client.delete(f"/delete/{media_id}").status_code == 404
        assert client.delete("/delete/a.jpg").status_code == 404
    assert tiles(client) == [media_id]
