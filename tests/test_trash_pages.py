"""Deleting files on the pages: only for users who may, and only what they see."""
import os
import re
import sqlite3
import time

import pytest

from backend import auth, trash, users
from database import folders


@pytest.fixture
def client(photo_library):
    from fastapi.testclient import TestClient

    import backend.api as api

    return TestClient(api.app)


@pytest.fixture
def signed_in(client):
    """Makes a browser in which someone is signed in who may delete files, or not."""
    from fastapi.testclient import TestClient

    def make(name, may_delete):
        user = users.add(name, "correct horse")
        users.allow_deleting(user.id, may_delete)
        browser = TestClient(client.app)
        browser.cookies.set(auth.COOKIE, users.start_session(user.id, True)[0])
        return browser
    return make


@pytest.fixture
def anna(signed_in):
    return signed_in("Anna", True)


@pytest.fixture
def ben(signed_in):
    return signed_in("Ben", False)


def shown(browser):
    return {tile["id"] for group in browser.get("/search_lazy").json() for tile in group["tiles"]}


def section(browser):
    found = re.search(r'<section[^>]*data-section="deleted".*?</section>', browser.get("/hidden").text, re.S)
    return found[0] if found else None


def on_disk(photo_library):
    return {path.relative_to(photo_library.folder).as_posix() for path in photo_library.folder.rglob("*.jpg")}


def test_delete_and_restore(photo_library, anna):
    first, second, kept = (photo_library.add(f"{name}.jpg") for name in "abc")
    assert anna.post("/delete", json={"ids": [first, second]}).json() == {"done": [first, second], "problems": []}
    assert shown(anna) == {kept} and len(on_disk(photo_library)) == 3 and "a.jpg" not in on_disk(photo_library)
    part = section(anna)
    assert set(re.findall(r'data-id="(\d+)"', part)) == {str(first), str(second)} and part.count("30 days left") == 2
    assert anna.get(f"/deleted_picture/{first}").headers["content-type"].startswith("image/")
    assert anna.get(f"/deleted_picture/{kept}").status_code == 404
    assert anna.get(f"/image_thumb?id={first}").status_code == 404
    assert anna.post("/undelete", json={"ids": [first, second]}).json() == {"done": [first, second], "problems": []}
    assert shown(anna) == {first, second, kept} and on_disk(photo_library) == {"a.jpg", "b.jpg", "c.jpg"}
    assert section(anna) is None


def test_the_last_day_is_written_right(photo_library, anna, monkeypatch):
    media_id = photo_library.add("a.jpg")
    anna.post("/delete", json={"ids": [media_id]})
    now = time.time()
    for day in range(1, 30):
        monkeypatch.setattr(trash, "_now", lambda: now + day * 24 * 60 * 60 + 60)
        trash.count_days()
    assert "1 day left" in section(anna)


def test_only_those_who_may(photo_library, client, anna, ben):
    media_id, gone = photo_library.add("a.jpg"), photo_library.add("b.jpg")
    anna.post("/delete", json={"ids": [gone]})
    before = on_disk(photo_library)

    def is_refused(browser):
        for response in (browser.post("/delete", json={"ids": [media_id]}), browser.post("/undelete", json={"ids": [gone]}),
                         browser.get(f"/deleted_picture/{gone}")):
            assert response.status_code == 403 and "may delete" in response.json()["error"]
        assert section(browser) is None and "Delete file" not in browser.get("/").text
        assert "CAN_DELETE = false" in browser.get("/").text
        assert on_disk(photo_library) == before

    is_refused(ben)
    assert "Delete file" in anna.get("/").text and "CAN_DELETE = true" in anna.get("/").text
    # Taken back in the terminal, it counts at once.
    users.allow_deleting(users.everyone()[0].id, False)
    is_refused(anna)
    # Without a login nobody can say that they are the one who may.
    users.allow_deleting(users.everyone()[0].id, True)
    users.turn(False)
    is_refused(client)


def test_part_of_a_selection_can_fail(photo_library, anna):
    good, gone, unknown = photo_library.add("a.jpg"), photo_library.add("b.jpg"), 999
    (photo_library.folder / "b.jpg").unlink()
    answer = anna.post("/delete", json={"ids": [gone, good, good, unknown]}).json()
    assert answer["done"] == [good]
    assert [problem["id"] for problem in answer["problems"]] == [gone, unknown]
    assert "not found" in answer["problems"][0]["error"]
    answer = anna.post("/undelete", json={"ids": [gone, good]}).json()
    assert answer["done"] == [good] and "not in the trash" in answer["problems"][0]["error"]


def test_what_someone_else_hid_for_themselves_can_be_deleted_but_not_what_is_gone_for_all(photo_library, anna, ben):
    media_id = photo_library.add("a.jpg")
    ben.post("/hide", json={"ids": [media_id]})
    assert anna.post("/delete", json={"ids": [media_id]}).json()["done"] == [media_id]
    anna.post("/undelete", json={"ids": [media_id]})
    assert shown(anna) == {media_id} and shown(ben) == set()
    folders.choose(photo_library.folder, False)
    assert anna.post("/delete", json={"ids": [media_id]}).json()["done"] == []
    assert on_disk(photo_library) == {"a.jpg"}


def test_an_unexpected_error_does_not_lose_the_others(photo_library, anna, monkeypatch):
    first, second, third = (photo_library.add(f"{name}.jpg") for name in "abc")
    real = trash.delete

    def delete(media_id):
        if media_id == second:
            raise sqlite3.OperationalError("database is locked")
        real(media_id)

    monkeypatch.setattr(trash, "delete", delete)
    answer = anna.post("/delete", json={"ids": [first, second, third]})
    assert answer.status_code == 200 and answer.json()["done"] == [first, third]
    [problem] = answer.json()["problems"]
    assert problem["id"] == second and "database" not in problem["error"]


def test_a_download_is_not_kept_for_the_next_person(photo_library, anna):
    media_id = photo_library.add("a.jpg")
    assert "no-cache" in anna.get(f"/download/{media_id}").headers["cache-control"]


def test_a_drive_that_does_not_answer_holds_nothing_up(photo_library, anna, monkeypatch):
    from backend import scanner

    ids = [photo_library.add(f"{name}.jpg") for name in "ab"]
    monkeypatch.setattr(scanner, "PATIENCE_SEC", 0.05)
    monkeypatch.setattr(trash, "delete", lambda media_id: time.sleep(0.5))
    started = time.monotonic()
    answer = anna.post("/delete", json={"ids": ids}).json()
    assert time.monotonic() - started < 0.4
    assert answer["done"] == [] and [problem["id"] for problem in answer["problems"]] == ids
    assert all("does not answer" in problem["error"] for problem in answer["problems"])


@pytest.mark.parametrize("url", ["/delete", "/undelete"])
def test_another_site_cannot_do_it(photo_library, anna, url):
    media_id = photo_library.add("a.jpg")
    assert anna.post(url, json={"ids": [media_id]}, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert anna.post(url, json={"ids": "all"}).status_code == 422
    assert shown(anna) == {media_id} and os.path.exists(photo_library.folder / "a.jpg")


def test_a_long_list_is_cut_off(photo_library, anna, monkeypatch):
    monkeypatch.setattr("backend.hidden.AT_MOST", 2)
    ids = [photo_library.add(f"{number}.jpg") for number in range(3)]
    anna.post("/delete", json={"ids": ids})
    assert "2 of 3" in section(anna)


def test_nothing_hidden_is_only_said_when_nothing_is_deleted_either(photo_library, anna):
    media_id = photo_library.add("a.jpg")
    assert "Nothing is hidden" in anna.get("/hidden").text
    anna.post("/delete", json={"ids": [media_id]})
    assert "Nothing is hidden" not in anna.get("/hidden").text
