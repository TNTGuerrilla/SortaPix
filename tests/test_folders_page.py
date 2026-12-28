"""The Folders page, and what its buttons do."""
import os
import re
import threading

import pytest

from backend import counting, host_link
from backend import folders as page
from database import db, folders

CANNOT_OPEN = "SortaPix cannot open this folder. Check the address, and that the computer it is on is turned on."
MARKUP = """<img src=x onerror="alert('1')"> & more"""


@pytest.fixture
def scans(monkeypatch):
    """What was asked to be scanned, instead of scanning it."""
    asked = []
    monkeypatch.setattr(page.scanner, "request_scan", lambda folder_id=None, start=None: asked.append((folder_id, start)))
    return asked


@pytest.fixture
def elsewhere(photo_library, scans):
    """A browser on another device."""
    from fastapi.testclient import TestClient

    import backend.api as api

    return TestClient(api.app, client=("192.168.1.50", 5000))


@pytest.fixture
def client(elsewhere):
    """The browser on the computer that runs SortaPix."""
    from fastapi.testclient import TestClient

    here = TestClient(elsewhere.app)
    here.get(host_link.create())
    return here


@pytest.fixture
def folder(photo_library):
    return folders.listed()[0]


def overview(client):
    return client.get("/api/folders").json()


def inside(client, path):
    response = client.post("/api/folders/subfolders", json={"path": str(path)})
    assert response.status_code == 200, response.text
    return {item["name"]: item for item in response.json()["subfolders"]}


def choose(client, path, included):
    return client.post("/api/folders/choose", json={"path": str(path), "included": included})


def test_the_list_says_what_there_is_to_know(client, photo_library, folder, monkeypatch):
    size = sum(photo_library.row(photo_library.add(name))["Size"] for name in ("a.jpg", "sub/b.jpg"))
    monkeypatch.setattr(folders, "on_network", lambda path: True)
    monkeypatch.setattr(page.scanner, "_surveying", [(folder.id, None)])
    [listed] = overview(client)["folders"]
    assert listed == {"id": folder.id, "address": folder.path, "name": folder.path, "network": True, "state": "ready",
                      "scanning": True, "photos": 2, "direct": 1, "size": size, "waiting": 0, "waiting_size": 0, "scanned": None, "only_online": 0, "uploads": None, "included": True,
                      "mixed": False, "has_subfolders": True}
    assert overview(client)["uploads_to"] == folders.default_uploads()

    client.post(f"/api/folders/{folder.id}/uploads")
    now = overview(client)
    assert now["uploads_to"] == now["folders"][0]["uploads"] == folder.path


def test_a_folder_that_waits_for_its_scan_counts_as_being_scanned(client, folder, monkeypatch):
    monkeypatch.setattr(page.scanner, "_requests", [(folder.id + 1, None)])
    assert not overview(client)["folders"][0]["scanning"]
    for request in ((folder.id, None), (None, None)):
        monkeypatch.setattr(page.scanner, "_requests", [request])
        assert overview(client)["folders"][0]["scanning"]


def test_a_scan_that_ends_meanwhile_is_not_missed(client, folder, monkeypatch):
    """A page that is told "not scanning" with the old state would not ask again
    for a while."""
    def is_busy(folder_id):
        folders.set_state(folder_id, folders.AWAY)  # what the scan found, just before it ended
        return False

    monkeypatch.setattr(page.scanner, "is_busy", is_busy)
    [listed] = overview(client)["folders"]
    assert (listed["state"], listed["scanning"]) == ("away", False)


def test_the_list_does_not_wake_the_disk(client, monkeypatch):
    monkeypatch.setattr(os, "scandir", lambda path: pytest.fail("read the disk"))
    assert len(overview(client)["folders"]) == 1


def test_a_folder_is_added_and_scanned(client, scans, tmp_path):
    (tmp_path / "more").mkdir()
    response = client.post("/api/folders", json={"address": f'  "{tmp_path / "more"}" '})
    added = response.json()
    assert response.status_code == 200 and added["address"] == str(tmp_path / "more") and added["ticked"] is False
    assert scans == [(added["id"], None)]
    assert [item["address"] for item in overview(client)["folders"]] == [str(tmp_path / "more"),
                                                                        str(tmp_path / "photos")]


def test_a_folder_in_a_listed_one_is_ticked_there(client, scans, photo_library, folder):
    photo_library.add("sub/a.jpg")
    choose(client, photo_library.folder / "sub", False)
    added = client.post("/api/folders", json={"address": str(photo_library.folder / "sub")}).json()
    assert added == {"id": folder.id, "address": str(photo_library.folder / "sub"), "ticked": True}
    assert scans == [(folder.id, str(photo_library.folder / "sub"))]
    assert len(overview(client)["folders"]) == 1 and inside(client, folder.path)["sub"]["included"]


@pytest.mark.parametrize("address", ["{root}/nowhere", "{root}/photos/a.jpg", "", "photos", "\0", "\ud800",
                                     "{root}/\ud800"])
def test_an_address_that_cannot_be_opened_is_not_added(client, scans, photo_library, address):
    import json

    photo_library.add("a.jpg")
    # Written out, since a client would refuse to send half a character.
    body = json.dumps({"address": address.replace("{root}", str(photo_library.root))})
    response = client.post("/api/folders", content=body, headers={"content-type": "application/json"})
    assert (response.status_code, response.json()) == (400, {"error": CANNOT_OPEN})
    assert len(folders.listed()) == 1 and scans == []


@pytest.mark.parametrize("url", ["/api/folders", "/api/folders/look"])
def test_an_address_that_does_not_answer_is_given_up(client, scans, tmp_path, monkeypatch, url):
    answer = threading.Event()
    monkeypatch.setattr(page.scanner, "PATIENCE_SEC", 0.1)
    monkeypatch.setattr(folders, "opens", lambda path: answer.wait(20))
    try:
        response = client.post(url, json={"address": str(tmp_path)})
    finally:
        answer.set()
    assert (response.status_code, response.json()) == (400, {"error": CANNOT_OPEN})
    assert len(folders.listed()) == 1


def test_without_a_login_only_this_computer_names_new_places(client, elsewhere, scans, folder, tmp_path, monkeypatch):
    """Anyone on the network could see every picture on the computer, or make
    it sign in to a computer of theirs, otherwise."""
    monkeypatch.setattr(folders, "opens", lambda path: pytest.fail("looked at it"))
    place = {"address": str(tmp_path)}
    for url in ("/api/folders", "/api/folders/look", "/api/folders/count", f"/api/folders/{folder.id}/compare"):
        response = elsewhere.post(url, json=place)
        assert response.status_code == 403 and "turn on the login" in response.json()["error"]
    assert len(folders.listed()) == 1 and scans == []
    assert "turn on the login" in elsewhere.get("/folders").text
    assert "turn on the login" not in client.get("/folders").text


# Before a folder is added

def look(client, address, path=None):
    return client.post("/api/folders/look", json={"address": str(address), "path": path and str(path)})


def looked_at(client, address, path=None):
    response = look(client, address, path)
    assert response.status_code == 200, response.text
    return {item["name"]: (item["included"], item["mixed"], item["has_subfolders"])
            for item in response.json()["subfolders"]}


@pytest.fixture
def new(tmp_path):
    """A folder that was never on the list, with some subfolders."""
    for name in ("a/deeper", "b", ".hidden"):
        (tmp_path / "new" / name).mkdir(parents=True)
    return tmp_path / "new"


def test_the_subfolders_are_shown_before_a_folder_is_added(client, scans, new):
    response = look(client, f' "{new}" ').json()
    assert (response["address"], response["part_of"], response["included"], response["mixed"]) == (
        str(new), None, True, False)
    assert looked_at(client, new) == {"a": (True, False, True), "b": (True, False, False)}
    assert looked_at(client, new, new / "a") == {"deeper": (True, False, False)}
    assert len(folders.known()) == 1 and scans == [], "nothing has been added yet"


def test_the_numbers_come_while_someone_chooses(client, scans, photo_library, new):
    sizes = {}
    for name in ("top.jpg", "a/one.jpg", "a/deeper/two.jpg", "b/three.jpg"):
        (new / name).write_bytes(photo_library.write(name).read_bytes())
        sizes[name] = (new / name).stat().st_size
    look(client, new)

    def ask(*choices, address=new):
        response = client.post("/api/folders/count", json={
            "address": str(address), "paths": [str(new), str(new / "a")],
            "choices": [{"path": str(new / way), "included": included} for way, included in choices]})
        assert response.status_code == 200, response.text
        return response.json()

    counting.running(str(new))._thread.join(10)
    now = ask()
    assert now["folders"][str(new)] == {"items": 4, "size": sum(sizes.values()), "only_online": 0, "direct": 1, "counted": True}
    assert now["folders"][str(new / "a")]["items"] == 2
    assert now["chosen"] == {"items": 4, "size": sum(sizes.values()), "counted": True}
    assert ask(("a", False), ("a/deeper", True))["chosen"]["items"] == 3
    assert ask(("../photos", False))["chosen"] is None
    counting.stop(str(new))
    assert ask()["chosen"] is not None and counting.running(str(new)), "it counts again"
    assert len(folders.known()) == 1 and scans == []

    client.post("/api/folders", json={"address": str(new)})
    assert counting.running(str(new)) is None, "the scan counts now"


def test_a_folder_that_is_not_there_is_not_counted(client, tmp_path):
    for address in (tmp_path / "nowhere", "", "photos"):
        assert client.post("/api/folders/count", json={"address": str(address)}).status_code == 400


def test_a_scan_forgets_what_is_unticked_or_removed(client, scans, photo_library, folder, monkeypatch):
    forgotten = []
    monkeypatch.setattr(page.scanner, "leave_out", forgotten.append)
    (photo_library.folder / "sub").mkdir()
    choose(client, photo_library.folder / "sub", False)
    choose(client, photo_library.folder / "sub", True)
    folders.use_for_uploads(folder.id)
    choose(client, folder.path, False)
    client.post(f"/api/folders/{folder.id}/remove")
    assert forgotten == [str(photo_library.folder / "sub")], "uploads go there, so it stays"
    monkeypatch.setattr(folders, "remove", lambda number: None)
    client.post(f"/api/folders/{folder.id}/remove")
    assert len(forgotten) == 1


def test_what_is_unticked_before_adding_is_never_looked_at(client, scans, photo_library, new, monkeypatch):
    from backend.survey import survey

    for name in ("top.jpg", "a/one.jpg", "a/deeper/two.jpg", "b/three.jpg"):
        (new / name).write_bytes(photo_library.write("photo.jpg").read_bytes())
    added = client.post("/api/folders", json={"address": str(new), "choices": [
        {"path": str(new), "included": False}, {"path": str(new / "a"), "included": True},
        {"path": str(new / "a" / "deeper"), "included": False}]}).json()
    assert scans == [(added["id"], None)]
    opened, scandir = [], os.scandir
    monkeypatch.setattr(os, "scandir", lambda path: opened.append(str(path)) or scandir(path))
    assert survey(folders.get(added["id"])).new == [str(new / "a" / "one.jpg")]
    assert not {str(new / "b"), str(new / "a" / "deeper")}.intersection(opened)


def test_a_folder_that_was_on_the_list_shows_what_was_chosen_then(client, photo_library, folder):
    (photo_library.folder / "a").mkdir()
    (photo_library.folder / "b" / "deeper").mkdir(parents=True)
    choose(client, photo_library.folder / "a", False)
    choose(client, photo_library.folder / "b" / "deeper", False)
    client.post(f"/api/folders/{folder.id}/remove")
    before = folders.choices(folder.path)
    assert looked_at(client, folder.path) == {"a": (False, False, False), "b": (True, True, True)}
    assert folders.listed() == [] and folders.choices(folder.path) == before


def test_a_folder_in_a_listed_one_says_so_before_it_is_added(client, photo_library, folder):
    (photo_library.folder / "sub").mkdir()
    assert look(client, photo_library.folder / "sub").json()["part_of"] == folder.path
    assert look(client, folder.path).json()["part_of"] == folder.path


def test_only_the_named_folder_can_be_looked_into(client, new, tmp_path):
    for path in (tmp_path, tmp_path / "photos", f"{new}/../photos", f"{new}er", "", "\0"):
        response = look(client, new, path) if path else client.post(
            "/api/folders/look", json={"address": str(new), "path": path})
        assert (response.status_code, "subfolders" in response.json()) == (400, False), path


@pytest.mark.parametrize("choices", [[{"path": "{root}/photos", "included": False}],
                                     [{"path": "{new}/a", "included": False}, {"path": "nowhere", "included": False}]])
def test_a_choice_for_another_place_adds_nothing(client, scans, folder, new, tmp_path, choices):
    choices = [{**one, "path": one["path"].format(root=tmp_path, new=new)} for one in choices]
    assert client.post("/api/folders", json={"address": str(new), "choices": choices}).status_code == 400
    assert folders.known() == [folder.path] and scans == [] and folders.choices(str(new)) == []


def test_the_folder_for_uploads_cannot_be_left_out_while_adding_one_around_it(client, scans, folder, tmp_path):
    folders.use_for_uploads(folder.id)
    response = client.post("/api/folders", json={"address": str(tmp_path), "choices": [
        {"path": folder.path, "included": False}]})
    assert response.status_code == 400 and "upload" in response.json()["error"]
    assert folders.known() == [folder.path] and scans == []


def test_whoever_removes_a_folder_can_undo_it(elsewhere, folder):
    elsewhere.post(f"/api/folders/{folder.id}/remove")
    assert elsewhere.post("/api/folders", json={"address": folder.path}).status_code == 200
    assert len(folders.listed()) == 1


def test_with_a_login_other_devices_add_folders_too(elsewhere, scans, tmp_path):
    from backend import users

    (tmp_path / "more").mkdir()
    users.add("Anna", "correct horse")
    place = {"address": str(tmp_path / "more")}
    assert elsewhere.post("/api/folders", json=place).status_code == 401
    elsewhere.post("/login", data={"name": "Anna", "password": "correct horse"})
    assert elsewhere.post("/api/folders", json=place).status_code == 200 and len(scans) == 1
    assert "turn on the login" not in elsewhere.get("/folders").text


def test_subfolders_are_listed_one_level_at_a_time(client, photo_library, folder):
    photo_library.add("b/deeper/a.jpg")
    photo_library.add("b/deeper/b.jpg")
    for name in ("A", "c", ".hidden", "@eaDir"):
        (photo_library.folder / name).mkdir()
    photo_library.add("photo.jpg")
    found = inside(client, folder.path)
    assert list(found) == ["A", "b", "c"]
    size = sum((photo_library.folder / "b" / "deeper" / name).stat().st_size for name in ("a.jpg", "b.jpg"))
    assert found["b"] == {"address": str(photo_library.folder / "b"), "name": "b", "photos": 2, "direct": 0, "size": size,
                          "waiting": 0, "waiting_size": 0, "included": True, "mixed": False, "has_subfolders": True}
    assert not found["A"]["has_subfolders"]
    assert list(inside(client, found["b"]["address"])) == ["deeper"]


def test_a_folder_with_a_name_that_cannot_be_stored_does_no_harm(client, photo_library, folder):
    from backend.survey import survey

    photo_library.write("good/a.jpg")
    try:
        os.mkdir(photo_library.folder / "bad\udcff")
        (photo_library.folder / "bad\udcff.jpg").write_bytes(b"x")
    except (OSError, ValueError):
        pytest.skip("this disk has no such names")
    assert list(inside(client, folder.path)) == ["good"]
    assert survey(folder).new == [str(photo_library.folder / "good" / "a.jpg")]


def test_looking_deeper_ends_after_a_while(client, photo_library, folder, monkeypatch):
    """A NAS may hold thousands of folders."""
    from backend import survey

    (photo_library.folder / "a").mkdir()
    monkeypatch.setattr(survey, "LOOK_DEEPER_SEC", -1)
    assert inside(client, folder.path)["a"]["has_subfolders"], "unknown counts as yes"


def test_only_listed_folders_can_be_looked_into(client, photo_library, folder):
    for name in ("photos2", "other"):
        (photo_library.root / name).mkdir()
    removed = folders.add(photo_library.root / "other")["id"]
    folders.remove(removed)
    outside = [photo_library.root, photo_library.root / "photos2", photo_library.root / "other",
               photo_library.folder / ".." / "photos2", "", "photos"]
    for path in outside:
        for url, body in (("/api/folders/subfolders", {}), ("/api/folders/choose", {"included": True}),
                          (f"/api/folders/{folder.id}/rescan", {})):
            response = client.post(url, json={"path": str(path), **body})
            assert response.status_code == 403 and response.json()["error"], (url, path)


def test_a_folder_that_is_away_is_answered_from_the_library(client, photo_library, folder, monkeypatch):
    photo_library.add("a.jpg")
    photo_library.add("sub/a.jpg")
    photo_library.add("sub/deeper/a.jpg")
    photo_library.add("other/a.jpg")
    choose(client, photo_library.folder / "never scanned" / "x", False)
    choose(client, photo_library.folder / "other", False)
    folders.set_state(folder.id, folders.AWAY)
    monkeypatch.setattr(os, "scandir", lambda path: pytest.fail("read the disk"))
    found = inside(client, folder.path)
    assert {name: (item["photos"], item["included"], item["mixed"], item["has_subfolders"])
            for name, item in found.items()} == {
        "never scanned": (0, True, True, True), "other": (0, False, False, False), "sub": (2, True, False, True)}
    assert list(inside(client, photo_library.folder / "sub")) == ["deeper"]


def test_names_stay_text(client, photo_library, folder):
    conn = db._connect()
    conn.execute("INSERT INTO Media (Path, Modified, Size) VALUES (?, 1, 1)", (os.path.join(folder.path, MARKUP.replace("/", ""), "a.jpg"),))
    conn.commit()
    conn.close()
    folders.set_state(folder.id, folders.AWAY)
    assert list(inside(client, folder.path)) == [MARKUP]

    script = open("static/folders.js", encoding="utf-8").read()
    assert not re.search("innerHTML|outerHTML|insertAdjacentHTML|document.write", script)
    assert folder.path not in client.get("/folders").text


def test_a_checkbox_hides_and_brings_back(client, scans, photo_library, folder):
    media_id = photo_library.add("sub/deeper/a.jpg")
    sub = photo_library.folder / "sub"
    assert choose(client, sub, False).status_code == 200
    assert photo_library.row(media_id)["Excluded"] and scans == []
    assert not inside(client, folder.path)["sub"]["included"] and overview(client)["folders"][0]["mixed"]

    choose(client, sub / "deeper", True)
    assert not photo_library.row(media_id)["Excluded"] and scans == [(folder.id, str(sub / "deeper"))]
    shown = inside(client, folder.path)["sub"]
    assert (shown["included"], shown["mixed"], shown["photos"]) == (False, True, 1)

    choose(client, folder.path, True)
    assert not overview(client)["folders"][0]["mixed"] and inside(client, folder.path)["sub"]["included"]


def test_only_two_subfolders_are_possible(client, photo_library, folder):
    for name in ("a", "b", "c"):
        photo_library.add(f"{name}/x.jpg")
    choose(client, folder.path, False)
    choose(client, photo_library.folder / "a", True)
    choose(client, photo_library.folder / "b", True)
    [top] = overview(client)["folders"]
    assert (top["included"], top["mixed"], top["photos"]) == (False, True, 2)


@pytest.mark.parametrize("included", ["yes", 1, None])
def test_a_checkbox_is_on_or_off(client, folder, included):
    assert choose(client, folder.path, included).status_code == 422


def test_the_folder_for_uploads_stays(client, photo_library, folder):
    client.post(f"/api/folders/{folder.id}/uploads")
    for response in (choose(client, folder.path, False), client.post(f"/api/folders/{folder.id}/remove")):
        assert response.status_code == 400
        assert response.json()["error"] == "New uploads go here. Choose another folder for uploads first."
    assert overview(client)["folders"][0]["included"]


def test_a_folder_that_cannot_be_written_to_is_not_for_uploads(client, folder, monkeypatch):
    def refuse(dir):
        raise PermissionError

    monkeypatch.setattr(folders.tempfile, "TemporaryFile", refuse)
    response = client.post(f"/api/folders/{folder.id}/uploads")
    assert (response.status_code, response.json()) == (400, {"error": "SortaPix cannot write to this folder."})


def test_rescan(client, scans, photo_library, folder):
    assert client.post(f"/api/folders/{folder.id}/rescan").status_code == 200
    assert client.post(f"/api/folders/{folder.id}/rescan",
                       json={"path": str(photo_library.folder / "sub")}).status_code == 200
    assert scans == [(folder.id, None), (folder.id, str(photo_library.folder / "sub"))]
    assert client.post("/scan").status_code == 200
    assert scans[-1] == (None, None), "the button at the top scans everything"


def test_remove_and_add_again(client, photo_library, folder):
    media_id = photo_library.add("a.jpg")
    client.post(f"/api/folders/{folder.id}/remove")
    assert overview(client)["folders"] == [] and photo_library.row(media_id)["Excluded"]
    client.post("/api/folders", json={"address": folder.path})
    assert not photo_library.row(media_id)["Excluded"]


def test_empty_on_purpose(client, photo_library, folder):
    media_id = photo_library.add("a.jpg")
    folders.set_state(folder.id, folders.EMPTY)
    assert overview(client)["folders"][0]["state"] == "empty"
    client.post(f"/api/folders/{folder.id}/empty")
    assert overview(client)["folders"][0]["state"] == "ready" and photo_library.row(media_id)["Missing_Since"]


@pytest.mark.parametrize("number", [99, 2 ** 80])
@pytest.mark.parametrize("action", ["rescan", "remove", "uploads", "empty"])
def test_a_folder_that_is_not_on_the_list(client, scans, action, number):
    response = client.post(f"/api/folders/{number}/{action}")
    assert (response.status_code, response.json()) == (404, {"error": "This folder is not on the list."})
    assert scans == []


def test_the_folder_window_opens_only_on_this_computer(client, elsewhere, monkeypatch):
    monkeypatch.setattr(host_link, "pick", lambda kind: f"C:/{kind}")
    assert elsewhere.post("/api/folders/browse").status_code == 403
    assert client.post("/api/folders/browse").json() == {"path": "C:/folder"}

    def no_window(kind):
        raise RuntimeError("no display")

    monkeypatch.setattr(host_link, "pick", no_window)
    assert client.post("/api/folders/browse").json() == {"path": None}, "the page asks for the address then"


def test_other_pages_lead_here(client):
    for address in ("/", "/settings", "/map"):
        assert 'href="/folders"' in client.get(address).text
    assert "See my folders" in client.get("/").text
    settings = client.get("/settings").text
    assert "upload_dir" not in settings and "thumb_dir" not in settings


def test_settings_can_be_saved_without_folders(client, monkeypatch):
    import backend.api as api

    saved = []
    monkeypatch.setattr(api, "save_settings", saved.append)
    before = dict(api.settings)
    client.post("/settings", data={"embedding_search": "light"}, follow_redirects=False)
    assert saved[0]["THUMBNAIL_DIR"] == before["THUMBNAIL_DIR"] and saved[0]["EMBEDDING_SEARCH"] == "light"


def test_listed_folders_in_the_program_folder_are_safe_from_updates(photo_library, monkeypatch):
    from backend import updates

    monkeypatch.setattr(updates, "APP", photo_library.root)
    assert "photos" in updates._users_folders()
