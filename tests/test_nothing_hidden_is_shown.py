"""Photos that were hidden, whose folder was unticked, or whose file is gone
appear on no page, and in no count."""
import io
import re
import zipfile

import numpy as np
import pytest

from backend import towns
from conftest import at
from database import db, photos, stack_store

pytestmark = pytest.mark.slow

FACE = [10, 10, 30, 30]
WAYS = ["hidden", "excluded", "missing", "deleted"]
TAKE_OUT = {"hidden": "INSERT INTO HiddenMedia (Media_ID_FKey) VALUES (?)",
            "excluded": "UPDATE Media SET Excluded = 1 WHERE ID = ?",
            "missing": "UPDATE Media SET Missing_Since = 1 WHERE ID = ?",
            "deleted": "INSERT INTO Trash (Media_ID_FKey, Since, Counted) VALUES (?, 1, 1)"}

# Every address that lists photos, with one to try.
LISTS_PHOTOS = {
    "/": "/",
    "/search_lazy": "/search_lazy",
    "/search_lazy ": "/search_lazy?person=Anna",
    "/search_lazy  ": "/search_lazy?q=tractor",
    "/search": "/search?q=tractor",
    "/search ": "/search?q=something+else",  # found by description
    "/search_lazy   ": "/search_lazy?place={town}",
    "/map_data": "/map_data",
    "/api/area": "/api/area?south=9&west=19&north=11&east=21",
    "/places/{town_id}": "/places/{town}",
    "/search_area": "/search_area?lat=10&lng=20",
    "/albums/{album_id}": "/albums/{album}",
    "/people/{name}": "/people/Anna",
    "/similar": "/similar?id={shown}",
    "/similar_lazy": "/similar_lazy?id={other}&offset=1",
    "/api/stack": "/api/stack?id={shown}",
    "/api/custom_tags/{tag_id}/ranking": "/api/custom_tags/{tag}/ranking",
}
# These show something made from photos, and have tests of their own below.
SUMS_UP_PHOTOS = {"/person_picture/{name}", "/places", "/albums", "/album_picture/{album_id}", "/people", "/api/people", "/person_details/{name}",
                  "/export_person/{name}", "/api/custom_tags"}
# These open the one photo that is asked for.
ONE_PHOTO = {"/media_proxy", "/download/{media_id}", "/metadata/{media_id}", "/file_details/{media_id}",
             "/image_thumb", "/video_thumb", "/video_clip", "/deleted_picture/{media_id}"}
# This is where hidden ones are listed.
FOR_HIDDEN = {"/hidden"}
NO_PHOTOS = {"/api/embedding_status", "/settings", "/map", "/custom_tags", "/custom_tags/{tag_id}", "/api/tag_names",
             "/login", "/password", "/account", "/user_picture/{user_id}", "/users", "/updates/status", "/open", "/folders", "/api/folders",
             "/api/folders/{folder_id}/compare",
             "/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}


@pytest.fixture
def client(photo_library, monkeypatch):
    from fastapi.testclient import TestClient

    import backend.api as api
    import utils.image
    from analyzer import embeddings, semantic_index

    monkeypatch.setattr(api, "PEOPLE_DIR", utils.image.PEOPLE_DIR)
    monkeypatch.setattr(embeddings, "active_model_name", lambda: "m")
    monkeypatch.setattr(embeddings, "image_model_if_ready", lambda: None)
    monkeypatch.setattr(embeddings, "text_model", lambda: {"name": "m"})
    monkeypatch.setattr(embeddings, "start_text_model", lambda: None)
    monkeypatch.setattr(embeddings, "embed_text", lambda text, loaded=None: np.array([1, 0], np.float32))
    monkeypatch.setattr(embeddings, "probabilities", lambda cosines, loaded=None: np.asarray(cosines))
    monkeypatch.setattr(semantic_index, "index", semantic_index.SemanticIndex())
    return TestClient(api.app)


def store(library, name, person="Anna", vector=(1, 0)):
    """A photo with everything that could make a page show it."""
    media_id = db.insert_metadata(library.write(name), {
        "objects": {"tractor": 0.9}, "timestamp": 1000.0, "gps": {"latitude": 10.0, "longitude": 20.0},
        "faces": [{"label": person, "box": FACE, "confidence": 0.9}],
        "embeddings": {"model": "m", "frames": [(0.0, np.array(vector, np.float32))]}})
    db.add_media_to_album("Trip", media_id)
    return media_id


def take_out_of_view(media_id, why="hidden"):
    conn = db._connect()
    conn.execute(TAKE_OUT[why], (media_id,))
    conn.commit()
    conn.close()


def restore(media_id):
    conn = db._connect()
    conn.execute("DELETE FROM HiddenMedia WHERE Media_ID_FKey = ?", (media_id,))
    conn.commit()
    conn.close()


@pytest.fixture
def library(photo_library):
    db.create_album("Trip")
    # Numbers that no album or tag has too.
    conn = db._connect()
    conn.execute("INSERT INTO Media (ID, Path, Modified, Size) VALUES (100, '', 0, 0)")
    conn.execute("DELETE FROM Media")
    conn.commit()
    conn.close()
    # The first of its stack, so that it is the one a tile would show.
    photo_library.secret = store(photo_library, "secret.jpg")
    photo_library.shown = store(photo_library, "shown.jpg")
    photo_library.other = store(photo_library, "other.jpg")
    stack_store.stack_together([photo_library.secret, photo_library.shown])
    photo_library.album = db.get_albums()[0]["id"]
    photo_library.town = towns.town_at(10.0, 20.0).id
    photo_library.tag = db.create_custom_tag("koozie", "koozie")
    db.update_custom_tag(photo_library.tag, phrase_vector=np.array([1, 0], np.float32), model="m")
    return photo_library


def names(media_id, text):
    return re.search(rf'(?:id": ?|data-id="|\?id=){media_id}\b', text) is not None


def test_every_page_is_accounted_for(client):
    routes = {route.path for route in client.app.routes if "GET" in (getattr(route, "methods", None) or ())}
    assert routes == {path.strip() for path in LISTS_PHOTOS} | SUMS_UP_PHOTOS | ONE_PHOTO | FOR_HIDDEN | NO_PHOTOS


@pytest.mark.parametrize("address", LISTS_PHOTOS.values())
def test_no_page_shows_it(client, library, address):
    address = address.format(**vars(library))
    text = client.get(address).text
    assert names(library.secret, text), "this address would prove nothing"
    for why in WAYS:
        take_out_of_view(library.secret, why)
        text = client.get(address).text
        assert "secret.jpg" not in text and not names(library.secret, text), why
        assert names(library.shown, text) or names(library.other, text)
        conn = db._connect()
        conn.executescript("DELETE FROM HiddenMedia; DELETE FROM Trash; UPDATE Media SET Excluded = 0, Missing_Since = NULL;")
        conn.close()


@pytest.mark.parametrize("why", WAYS)
def test_counts_leave_it_out(client, library, why):
    from backend import search

    assert client.get("/person_details/Anna").json()["total"] == 3
    take_out_of_view(library.secret, why)

    assert client.get("/person_details/Anna").json()["total"] == 2
    assert db.count_tag_matches(["tractor"]) == search.tag_count("tractor") == 2
    # Of its stack only one is left, so there is no badge with a number.
    assert [len(tile["stack"]) for tile in client.get("/search_lazy").json()[0]["tiles"]] == [0, 0]


def test_an_export_leaves_it_out(client, library):
    take_out_of_view(library.secret)
    exported = client.get("/export_person/Anna").content
    assert sorted(zipfile.ZipFile(io.BytesIO(exported)).namelist()) == ["other.jpg", "shown.jpg"]


def test_a_custom_tag_does_not_count_it(client, library):
    db.apply_custom_tag("koozie", "custom:m", {library.secret: 0.9, library.shown: 0.9})
    db.add_custom_tag_example(library.tag, library.secret, FACE, "m", np.array([1, 0], np.float32))
    take_out_of_view(library.secret)

    [tag] = client.get("/api/custom_tags").json()
    assert (tag["tagged"], tag["examples"]) == (1, 0)


def test_paging_never_leaves_a_gap(client, library):
    ids = [store(library, f"{i}.jpg") for i in range(10)]
    for media_id in ids[::2]:
        take_out_of_view(media_id)
    pages = [client.get(f"/search_lazy?limit=2&offset={offset}").json() for offset in range(0, 10, 2)]
    counts = [sum(len(group["tiles"]) for group in page) for page in pages]
    assert counts == [2, 2, 2, 1, 0]


@pytest.mark.parametrize("address", ["/search_lazy?q=something+else", "/similar_lazy?id={shown}&offset=1"])
def test_many_hidden_matches_do_not_use_up_the_results(client, library, address):
    """These lists end at 200 photos, which must not be 200 hidden ones."""
    conn = db._connect()
    better = [conn.execute("INSERT INTO Media (Path, Modified, Size) VALUES (?, 1, 1)", (at(f"{i}.jpg"),)).lastrowid
              for i in range(300)]
    conn.executemany("INSERT INTO MediaEmbedding (Media_ID_FKey, Model, Frame_Sec, Vector) VALUES (?, 'm', 0, ?)",
                     [(media_id, db.pack_vector(np.array([1, 0], np.float32))) for media_id in better])
    conn.executemany(TAKE_OUT["hidden"], [(media_id,) for media_id in better])
    conn.commit()
    conn.close()
    worse = store(library, "worse.jpg", vector=(0.9, 0.1))
    assert names(worse, client.get(address.format(**vars(library))).text)


def test_an_album_picture_falls_back_when_its_cover_is_hidden(client, library):
    address = f"/album_picture/{library.album}"
    collage = client.get(address)
    assert collage.status_code == 200 and collage.headers["content-type"] == "image/jpeg"
    db.set_album_cover("Trip", library.secret)
    cover = client.get(address).content
    assert cover == client.get(f"/image_thumb?id={library.secret}").content

    take_out_of_view(library.secret)
    fallback = client.get(address).content
    assert fallback not in (cover, collage.content)
    restore(library.secret)
    assert client.get(address).content == cover


def test_an_album_without_shown_photos_has_a_placeholder(client, library):
    for media_id in (library.secret, library.shown, library.other):
        take_out_of_view(media_id)
    answer = client.get(f"/album_picture/{library.album}")
    assert answer.status_code == 200 and "svg" in answer.headers["content-type"]
    assert client.get("/album_picture/999").status_code == 404


def test_the_albums_page_uses_these_pictures(client, library):
    assert f'src="/album_picture/{library.album}"' in client.get("/albums").text


@pytest.fixture
def people(library):
    """Only seen in the secret photo, in no photo at all, and in shown ones."""
    import utils.image

    store(library, "bob.jpg", person="Bob")
    db.correct_face_tag(library.secret, "Anna", "Secret Person", FACE)
    conn = db._connect()
    conn.execute("INSERT INTO Person (Description) VALUES ('Nobody Yet')")
    conn.commit()
    conn.close()
    for name in ("Anna", "Bob", "Secret Person", "Nobody Yet", "Only A File"):
        (library.root / "people" / f"{name}.jpg").write_bytes(b"crop")
    return library


def listed_people(client):
    listed = {person["name"] for person in client.get("/api/people").json()}
    page = client.get("/people").text
    assert all((f'alt="{name}"' in page) == (name in listed) for name in (*listed, "Secret Person", "Bob"))
    return listed


@pytest.mark.parametrize("why", WAYS)
def test_a_person_only_seen_in_it_is_not_listed(client, people, why):
    everyone = {"Anna", "Bob", "Secret Person", "Nobody Yet", "Only A File"}
    assert listed_people(client) == everyone
    take_out_of_view(people.secret, why)
    assert listed_people(client) == everyone - {"Secret Person"}


def test_a_hidden_person_is_not_listed(client, people):
    conn = db._connect()
    conn.execute("INSERT INTO HiddenPerson (Person_ID_FKey) SELECT ID FROM Person WHERE Description = 'Bob'")
    conn.commit()
    conn.close()
    assert listed_people(client) == {"Anna", "Secret Person", "Nobody Yet", "Only A File"}


def test_a_hidden_photo_still_opens_by_number_but_not_from_an_unticked_folder(client, library):
    """The screen that lists hidden photos has to show them."""
    addresses = [f"/image_thumb?id={library.secret}", f"/media_proxy?id={library.secret}",
                 f"/metadata/{library.secret}", f"/download/{library.secret}",
                 f"/file_details/{library.secret}"]
    take_out_of_view(library.secret, "hidden")
    assert [client.get(address).status_code for address in addresses] == [200] * 5
    take_out_of_view(library.secret, "excluded")
    assert [client.get(address).status_code for address in addresses] == [404] * 5


def test_not_shown_names_all_of_them(library):
    take_out_of_view(library.secret, "hidden")
    take_out_of_view(library.other, "missing")
    assert photos.not_shown() == {library.secret, library.other}


@pytest.mark.parametrize("address", ["/places", "/albums"])
def test_no_place_counts_it_or_shows_it(client, library, address):
    town = re.compile(r'href="/places/%d".*?id=(\d+)".*?class="place-count">(\d+) ' % library.town, re.S)
    assert town.search(client.get(address).text)[2] == "3"
    take_out_of_view(library.secret)
    cover, count = town.search(client.get(address).text).groups()
    assert count == "2" and int(cover) != library.secret
    for media_id in (library.shown, library.other):
        take_out_of_view(media_id)
    assert not town.search(client.get(address).text)
