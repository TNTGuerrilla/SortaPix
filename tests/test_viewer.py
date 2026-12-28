"""What someone hides only for themselves is gone for them, still there for the
others, and gone for everyone while the login is off."""
import asyncio
import json
import re
from pathlib import Path

import numpy as np
import pytest

from backend import auth, users
from database import db, photos, viewer
from test_nothing_hidden_is_shown import (  # noqa: F401 - fixtures
    FACE, LISTS_PHOTOS, client, library, names, people, store)

pytestmark = pytest.mark.slow

PASSWORD = "correct horse"


@pytest.fixture
def signed_in(client):  # noqa: F811
    """Makes a browser in which someone with this name is signed in."""
    from fastapi.testclient import TestClient

    def make(name):
        user = next((user for user in users.everyone() if user.name == name), None) or users.add(name, PASSWORD)
        browser = TestClient(client.app)
        browser.cookies.set(auth.COOKIE, users.start_session(user.id, True)[0])
        browser.user = user
        return browser
    return make


@pytest.fixture
def anna(signed_in):
    return signed_in("Anna")


@pytest.fixture
def ben(anna, signed_in):
    return signed_in("Ben")


def tiles(browser, address="/search_lazy"):
    return {tile["id"] for group in browser.get(address).json() for tile in group["tiles"]}


@pytest.mark.parametrize("address", LISTS_PHOTOS.values())
def test_what_anna_hides_for_herself_is_gone_only_for_her(client, library, anna, ben, address):  # noqa: F811
    address = address.format(**vars(library))
    assert names(library.secret, anna.get(address).text), "this address would prove nothing"
    assert anna.post("/hide", json={"ids": [library.secret]}).json()["hidden"] == 1

    text = anna.get(address).text
    assert "secret.jpg" not in text and not names(library.secret, text)
    assert names(library.shown, text) or names(library.other, text)
    assert names(library.secret, ben.get(address).text)

    users.turn(False)
    text = client.get(address).text
    assert "secret.jpg" not in text and not names(library.secret, text)


def test_hiding_for_everyone_and_restoring(client, library, anna, ben):  # noqa: F811
    everyone = {"ids": [library.other], "for_everyone": True}
    anna.post("/hide", json=everyone)
    assert library.other not in tiles(anna) | tiles(ben)
    # Anyone may bring it back.
    assert ben.post("/restore", json=everyone).json() == {"restored": 1}
    assert library.other in tiles(anna) & tiles(ben)


def test_each_one_restores_only_their_own(client, library, anna, ben):  # noqa: F811
    mine = {"ids": [library.other]}
    anna.post("/hide", json=mine)
    ben.post("/hide", json=mine)
    assert ben.post("/restore", json={**mine, "for_everyone": True}).json() == {"restored": 0}
    assert ben.post("/restore", json=mine).json() == {"restored": 1}
    assert library.other in tiles(ben) and library.other not in tiles(anna)


def test_hiding_for_everyone_replaces_hiding_for_oneself(client, library, anna, ben):  # noqa: F811
    """Or it would stay hidden for one person after it was restored."""
    anna.post("/hide", json={"ids": [library.other]})
    anna.post("/hide", json={"ids": [library.other], "for_everyone": True})
    anna.post("/restore", json={"ids": [library.other], "for_everyone": True})
    assert library.other in tiles(anna)


def test_without_a_login_hiding_is_for_everyone(client, library):  # noqa: F811
    client.post("/hide", json={"ids": [library.other]})
    assert library.other not in tiles(client)
    anna = users.add("Anna", PASSWORD)
    with viewer.seeing(anna.id):
        assert not photos.is_shown(library.other)
    users.turn(False)
    assert client.post("/restore", json={"ids": [library.other]}).json() == {"restored": 1}


def test_turning_the_login_off_and_on_reveals_nothing(client, library, anna):  # noqa: F811
    anna.post("/hide", json={"ids": [library.secret]})
    users.turn(False)
    addresses = [f"/image_thumb?id={library.secret}", f"/media_proxy?id={library.secret}", f"/metadata/{library.secret}",
                 f"/download/{library.secret}", f"/file_details/{library.secret}"]
    assert [client.get(address).status_code for address in addresses] == [404] * 5
    # Nor can it be brought back like one that is hidden for everyone.
    for body in ({"ids": [library.secret]}, {"ids": [library.secret], "for_everyone": True}):
        assert client.post("/restore", json=body).json() == {"restored": 0}
    assert photos.hidden_only_for_someone() == (1, 0)
    page = client.get("/hidden").text
    assert "secret.jpg" not in page and not names(library.secret, page)


def test_someone_can_open_what_they_hid(client, library, anna, ben):  # noqa: F811
    anna.post("/hide", json={"ids": [library.secret]})
    for browser in (anna, ben):
        assert browser.get(f"/image_thumb?id={library.secret}").status_code == 200


def test_the_photos_of_a_removed_user_stay_out_of_view_without_a_login(client, library, anna, ben):  # noqa: F811
    ben.post("/hide", json={"ids": [library.other]})
    users.remove(ben.user.id)
    assert library.other in tiles(anna)
    users.turn(False)
    assert library.other not in tiles(client)
    users.turn(True)
    users.bring_back(ben.user.id)
    with viewer.seeing(ben.user.id):
        assert not photos.is_shown(library.other)


def test_counts_and_pictures_are_right_for_each(client, library, anna, ben):  # noqa: F811
    db.set_album_cover("Trip", library.secret)
    cover = f"/album_picture/{library.album}"
    before = anna.get(cover).content
    anna.post("/hide", json={"ids": [library.secret]})
    assert [browser.get("/person_details/Anna").json()["total"] for browser in (anna, ben)] == [2, 3]
    assert ben.get(cover).content == before != anna.get(cover).content


def test_a_kept_picture_is_asked_for_again_but_not_downloaded_again(client, library, anna):  # noqa: F811
    for address in (f"/image_thumb?id={library.secret}", f"/media_proxy?id={library.secret}", f"/album_picture/{library.album}"):
        first = anna.get(address)
        assert "no-cache" in first.headers["cache-control"] and "private" in first.headers["cache-control"]
        again = anna.get(address, headers={"if-none-match": first.headers["etag"]})
        assert (again.status_code, again.content) == (304, b""), address
        assert "no-cache" in again.headers["cache-control"]
        assert anna.get(address, headers={"if-none-match": '"another"'}).content == first.content
    kept = anna.get(f"/image_thumb?id={library.secret}").headers["etag"]
    anna.post("/hide", json={"ids": [library.secret]})
    users.turn(False)
    assert client.get(f"/image_thumb?id={library.secret}", headers={"if-none-match": kept}).status_code == 404


@pytest.mark.parametrize("address", ["/album_picture/{album}", "/person_picture/Anna"])
def test_the_next_person_at_a_browser_does_not_get_a_kept_picture(client, library, anna, address):  # noqa: F811
    """These addresses show something else to someone else."""
    header = anna.get(address.format(**vars(library))).headers["cache-control"]
    assert "no-cache" in header and "private" in header


# People

def people_of(browser):
    return {person["name"] for person in browser.get("/api/people").json()}


def test_a_person_is_hidden_for_oneself_or_for_everyone(client, people, anna, ben):  # noqa: F811
    assert "Bob" in people_of(anna)
    anna.post("/hide_person", json={"name": "Bob"})
    assert "Bob" not in people_of(anna) and "Bob" in people_of(ben)
    users.turn(False)
    assert "Bob" not in people_of(client)
    assert photos.hidden_only_for_someone() == (0, 1) and "Bob" not in client.get("/hidden").text
    client.post("/restore_person", json={"name": "Bob"})
    assert "Bob" not in people_of(client)


def test_a_person_hidden_for_everyone_is_restored_by_anyone(client, people, anna, ben):  # noqa: F811
    body = {"name": "Bob", "for_everyone": True}
    anna.post("/hide_person", json={"name": "Bob"})
    anna.post("/hide_person", json=body)
    assert "Bob" not in people_of(anna) | people_of(ben)
    ben.post("/restore_person", json=body)
    assert "Bob" in people_of(anna) & people_of(ben)


def test_someone_only_seen_in_what_anna_hid_is_gone_for_her(client, people, anna, ben):  # noqa: F811
    anna.post("/hide", json={"ids": [people.secret]})
    assert "Secret Person" not in people_of(anna) and "Secret Person" in people_of(ben)


# Who is looking

def test_outside_a_request_nobody_is_looking():
    assert viewer.now() is None
    with viewer.seeing(5):
        assert viewer.now() == 5
        with viewer.seeing(None):
            assert viewer.now() is None
        assert viewer.now() == 5
    assert viewer.now() is None


def test_a_thread_that_does_not_know_who_is_looking_shows_less(photo_library):
    from threading import Thread

    media_id, seen = photo_library.add("a.jpg"), []
    with viewer.seeing(5):
        photos.hide([media_id])
    with viewer.seeing(6):
        assert photos.is_shown(media_id)
        thread = Thread(target=lambda: seen.append(photos.is_shown(media_id)))
        thread.start()
        thread.join()
    assert seen == [False]


def test_the_disk_is_asked_for_the_one_who_is_looking():
    from backend import scanner

    async def ask():
        with viewer.seeing(5):
            return await scanner.in_own_thread(viewer.now)
    assert asyncio.run(ask()) == 5


def test_a_scan_does_not_look_through_the_eyes_of_whoever_started_it(monkeypatch):
    from backend import scanner

    seen = []

    async def survey(*args):
        seen.append(("compares", viewer.now()))

    async def analyze():
        seen.append(("analyzes", viewer.now()))

    async def start():
        with viewer.seeing(5):
            await scanner.request_scan()
            await scanner._surveyor
    monkeypatch.setattr(scanner, "_survey", survey)
    monkeypatch.setattr(scanner, "_analyze_what_is_found", analyze)
    asyncio.run(asyncio.wait_for(start(), 5))
    assert sorted(seen) == [("analyzes", None), ("compares", None)]


def test_every_connection_knows_who_is_looking():
    root = Path(db.__file__).parents[1]
    found = [f"{path.name}: {line.strip()}" for folder in ("database", "backend", "analyzer", "utils")
             for path in (root / folder).glob("*.py")
             for line in path.read_text(encoding="utf-8").splitlines() if re.search(r"sqlite3\s*\.\s*connect\(", line)]
    # The one in _connect, and a look at whether a library is an older one.
    assert len(found) == 2, found


def test_another_program_cannot_read_the_view_by_mistake(photo_library):
    """Without knowing who is looking it is an error, not a list."""
    import sqlite3

    conn = sqlite3.connect(db.DB_PATH)
    try:
        with pytest.raises(sqlite3.OperationalError, match="viewer"):
            conn.execute("SELECT * FROM ShownMedia").fetchall()
        assert conn.execute("SELECT COUNT(*) FROM Media").fetchone() == (0,)
    finally:
        conn.close()


def test_a_library_can_still_get_a_new_column(photo_library):
    media_id = photo_library.add("a.jpg")
    conn = db._connect()
    db._add_column_if_missing(conn.cursor(), "Media", "Something_New", "INTEGER")
    conn.commit()
    conn.close()
    db.init_db()
    assert photos.is_shown(media_id)


# New photos

def test_live_updates_reach_only_those_who_may_see_the_photo(client, library, anna, ben, monkeypatch):  # noqa: F811
    import backend.api as api

    class Socket:
        def __init__(self, browser):
            self.cookies, self.sent = dict(browser.cookies), []

        async def send_text(self, text):
            self.sent.append(json.loads(text)["id"])

    anna.post("/hide", json={"ids": [library.other]})
    sockets = [Socket(anna), Socket(ben), Socket(anna)]
    monkeypatch.setattr(api, "active_connections", sockets)
    asyncio.run(api.broadcast_new_media(library.other))
    asyncio.run(api.broadcast_new_media(library.shown))
    assert [socket.sent for socket in sockets] == [[library.shown], [library.other, library.shown], [library.shown]]


def test_a_copy_is_hidden_for_the_same_people(client, library, anna, ben):  # noqa: F811
    anna.post("/hide", json={"ids": [library.secret]})
    copy = library.folder / "copy.jpg"
    copy.write_bytes((library.folder / "secret.jpg").read_bytes())
    media_id = db.insert_metadata(copy, {"timestamp": 1000.0, "embeddings": {
        "model": "m", "frames": [(0.0, np.array((1, 0), np.float32))]}})
    assert media_id not in tiles(anna) and media_id in tiles(ben)


def test_merging_people_keeps_what_each_one_hid(client, people, anna, ben):  # noqa: F811
    anna.post("/hide_person", json={"name": "Bob"})
    anna.post("/rename_person", data={"original": "Bob", "new_name": "Robert"}, follow_redirects=False)
    assert "Robert" not in people_of(anna) and "Robert" in people_of(ben)
