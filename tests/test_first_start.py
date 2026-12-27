"""The first start: folders, then users, then the library. Until that is done,
only the computer that runs SortaPix gets in."""
import os

import pytest

import launcher
from backend import first_start, host_link, users
from backend import folders as folders_page
from database import folders
from test_login import PAGE, clock, locked, new_user, sign_in, visitor  # noqa: F401 - fixtures

WAITING = "SortaPix is not set up yet"


@pytest.fixture(autouse=True)
def new_library(monkeypatch, tmp_path):
    """Nothing is set up, and nothing is really scanned."""
    monkeypatch.setattr(first_start, "_finished", False)
    asked = []
    monkeypatch.setattr(folders_page.scanner, "request_scan", lambda folder_id=None, start=None: asked.append(folder_id))
    return asked


@pytest.fixture
def pictures(tmp_path):
    folder = tmp_path / "pictures"
    folder.mkdir()
    return folder


@pytest.fixture
def host(visitor):  # noqa: F811
    client = visitor("127.0.0.1")
    client.get(host_link.create())
    return client


@pytest.fixture
def invited(visitor):  # noqa: F811
    """A browser on another device that opened a printed link."""
    client = visitor()
    accept(client, host_link.create("guests"))
    return client


def accept(client, link):
    """Open a printed link, and press the button on its page."""
    client.get(link)
    return client.post("/open", data={"key": link.partition("key=")[2]})


def add(client, folder):
    return client.post("/api/folders", json={"address": str(folder)})


def leads_to(response):
    return response.status_code, response.headers.get("location")


# Who gets in

@pytest.mark.parametrize("address", ["192.168.1.50", "127.0.0.1"])
def test_other_visitors_are_told_to_wait(visitor, address):  # noqa: F811
    """A tunnel or proxy arrives from localhost too."""
    client = visitor(address)
    for page in ("/", "/setup", "/setup/folders", "/setup/users", "/folders", "/settings", "/albums"):
        response = client.get(page, headers=PAGE)
        assert response.status_code == 403 and WAITING in response.text, page
        assert response.headers["cache-control"] == "no-store"
    for response in (client.post("/setup/users", data=new_user("Eve")), client.post("/setup/skip"), client.post("/setup/uploads"),
                     client.post("/users", data=new_user("Eve")), client.get("/api/folders")):
        assert response.status_code == 403 and WAITING in response.json()["error"]
    assert users.everyone() == [] and folders.known() == []
    assert client.get("/static/style.css").status_code == 200


def test_every_address_is_closed_until_then(visitor):  # noqa: F811
    import backend.api as api
    from backend import auth

    client = visitor()
    for route in api.app.routes:
        for method in getattr(route, "methods", None) or ():
            url = route.path.replace("{", "").replace("}", "")
            if url not in auth.OPEN_PATHS and method != "HEAD":
                assert client.request(method, url).status_code == 403, (method, url)


def test_live_updates_are_closed_until_then(visitor, host):  # noqa: F811
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with visitor().websocket_connect("/ws/updates") as socket:
            socket.receive_text()
    with host.websocket_connect("/ws/updates"):
        pass


def test_nobody_gets_in_between_the_folder_and_the_users(visitor, host, pictures, monkeypatch):  # noqa: F811
    host.get("/setup/folders")
    assert add(host, pictures).status_code == 200
    assert visitor().get("/", headers=PAGE).status_code == 403
    monkeypatch.setattr(first_start, "_finished", False)  # a restart
    assert visitor().get("/", headers=PAGE).status_code == 403
    assert leads_to(host.get("/")) == (303, "/setup")
    assert leads_to(host.get("/setup")) == (303, "/setup/users")


def test_a_new_version_can_be_tried_before_the_setup(visitor, monkeypatch):  # noqa: F811
    monkeypatch.setattr(launcher, "trying", True)
    assert visitor("127.0.0.1").get("/login", follow_redirects=True).status_code == 200


# The steps

def test_the_steps_from_beginning_to_end(visitor, host, pictures, new_library):  # noqa: F811
    assert leads_to(host.get("/")) == (303, "/setup")
    assert leads_to(host.get("/setup")) == (303, "/setup/folders")
    assert "Where are your photos?" in host.get("/setup/folders").text
    assert leads_to(host.get("/setup/users")) == (303, "/setup")
    add(host, pictures)
    assert len(new_library) == 1
    page = host.get("/setup/users").text
    assert "Who uses SortaPix?" in page and "anyone on your network" in page

    assert leads_to(host.post("/setup/users", data=new_user("Anna"))) == (303, "/setup/users")
    page = host.get("/setup/users").text
    assert "Anna" in page and "/setup/skip" not in page
    assert leads_to(host.post("/setup/users", data=new_user("Ben"))) == (303, "/setup/users")
    page = host.get("/setup/users").text
    assert "Anna" in page and "Ben" in page
    assert [user.name for user in users.everyone()] == ["Anna", "Ben"] and users.is_on()

    assert 'aria-label="Your profile, Anna"' in host.get("/").text
    assert visitor().get("/", headers=PAGE).headers["location"].startswith("/login")
    assert not os.path.exists(first_start.FILE)
    assert leads_to(host.get("/setup")) == leads_to(host.get("/setup/folders")) == (303, "/")


def test_going_on_without_a_login(visitor, host, pictures):  # noqa: F811
    host.get("/setup/folders")
    assert leads_to(host.post("/setup/skip")) == (303, "/setup")
    assert visitor().get("/", headers=PAGE).status_code == 403, "there is no folder yet"
    add(host, pictures)
    assert leads_to(host.post("/setup/skip")) == (303, "/")
    assert host.get("/").status_code == visitor().get("/").status_code == 200
    assert leads_to(host.get("/setup/users")) == (303, "/setup") and leads_to(host.get("/setup")) == (303, "/")
    assert visitor().get("/users").status_code == 403


def test_an_unusable_user_is_explained(host, pictures):
    host.get("/setup/folders")
    add(host, pictures)
    for data, reason in ((new_user(""), "Type a name"), (new_user("Anna", "short"), "at least 8"),
                         (new_user("<b>Anna", repeat="different one"), "not the same")):
        response = host.post("/setup/users", data=data)
        assert response.status_code == 400 and reason in response.text
    assert 'value="&lt;b&gt;Anna"' in response.text and "<b>Anna" not in response.text
    assert users.everyone() == []


def test_someone_without_photos_here_starts_with_the_folder_for_uploads(host):
    place = folders.default_uploads()
    assert place in host.get("/setup/folders").text.replace("&amp;", "&")
    assert leads_to(host.post("/setup/uploads")) == (303, "/setup/users")
    assert [folder.uploads for folder in folders.listed()] == [folders.clean(place)] and os.path.isdir(place)


def test_a_folder_for_uploads_that_cannot_be_made_is_explained(host, monkeypatch):
    def refuse(create=False):
        if create:
            raise PermissionError(13, "Permission denied")
        return "X:/uploads"

    monkeypatch.setattr(folders, "uploads_folder", refuse)
    response = host.post("/setup/uploads")
    assert response.status_code == 400 and "could not be made" in response.text


# What is already set up

def test_a_library_with_folders_needs_no_setup(visitor, pictures):  # noqa: F811
    folders.add(pictures)
    assert visitor().get("/").status_code == 200


def test_taking_the_only_folder_off_the_list_locks_nobody_out(visitor, pictures, monkeypatch):  # noqa: F811
    folders.remove(folders.add(pictures)["id"])
    monkeypatch.setattr(first_start, "_finished", False)
    page = visitor().get("/")
    assert page.status_code == 200 and 'href="/folders"' in page.text


def test_users_without_a_folder_choose_one_after_signing_in(visitor, locked, pictures):  # noqa: F811
    client = visitor()
    assert client.get("/", headers=PAGE).headers["location"].startswith("/login")
    sign_in(client)
    assert leads_to(client.get("/")) == (303, "/setup")
    assert leads_to(client.get("/setup")) == (303, "/setup/folders")
    assert add(client, pictures).status_code == 200
    assert client.get("/setup/users").status_code == 200
    assert client.get("/").status_code == 200


def test_turning_the_login_off_later_does_not_start_the_setup_again(visitor, host, pictures, monkeypatch):  # noqa: F811
    host.get("/setup/folders")
    add(host, pictures)
    users.add("Anna", "correct horse")  # in the terminal
    sign_in(host)
    assert host.get("/").status_code == 200
    users.turn(False)
    monkeypatch.setattr(first_start, "_finished", False)
    assert visitor().get("/").status_code == 200


def test_kept_users_ask_for_the_login_again(host, pictures):
    """The library was erased, but not the users, and the login is off."""
    users.add("Anna", "correct horse")
    users.turn(False)
    host.get("/setup/folders")
    add(host, pictures)
    host.post("/setup/users", data=new_user("Ben"))
    assert users.is_on() and [user.name for user in users.everyone()] == ["Anna", "Ben"]


def test_kept_users_can_go_on_as_they_were(visitor, host, pictures):  # noqa: F811
    users.add("Anna <b>", "correct horse")
    users.turn(False)
    host.get("/setup/folders")
    add(host, pictures)
    page = host.get("/setup/users").text
    assert "Anna &lt;b&gt;" in page and 'action="/login/on"' in page
    assert leads_to(host.post("/login/on")) == (303, "/login")
    assert users.is_on() and visitor().get("/", headers=PAGE).headers["location"].startswith("/login")


def test_the_steps_need_a_folder_that_is_still_listed(host, pictures):
    host.get("/setup/folders")
    folder = add(host, pictures)
    assert folder.status_code == 200
    folders.remove(folders.listed()[0].id)
    assert leads_to(host.get("/setup")) == (303, "/setup/folders")
    assert leads_to(host.get("/setup/users")) == leads_to(host.post("/setup/skip")) == (303, "/setup")
    assert not first_start.finished()


def test_a_request_during_the_last_step_does_not_begin_again(host, pictures, monkeypatch):
    host.get("/setup/folders")
    add(host, pictures)
    assert not first_start.finished()  # another tab asks, and before it goes on,
    host.post("/setup/skip")
    monkeypatch.setattr(first_start, "_finished", False)
    first_start._begin()
    assert first_start.finished() and not os.path.exists(first_start.FILE)


def test_a_marker_that_is_read_right_now_goes_away_a_little_later(host, pictures, monkeypatch):
    host.get("/setup/folders")
    add(host, pictures)
    refusals = [PermissionError(13, "in use")] * 2
    monkeypatch.setattr(first_start.os, "remove", lambda path, real=os.remove: (_ for _ in ()).throw(refusals.pop()) if refusals else real(path))
    assert leads_to(host.post("/setup/skip")) == (303, "/") and not refusals


def test_the_folder_for_uploads_can_be_exchanged(host, pictures):
    assert 'data-action="uploads"' not in host.get("/setup/folders").text
    host.post("/setup/uploads")
    assert 'data-action="uploads"' in host.get("/setup/folders").text


# The printed link

def test_a_printed_link_allows_the_setup_and_nothing_else(visitor, invited, pictures):  # noqa: F811
    assert leads_to(invited.get("/")) == (303, "/setup")
    assert "const ON_HOST = false" in invited.get("/setup/folders").text
    assert invited.post("/api/folders/browse").status_code == 403
    assert add(invited, pictures).status_code == 200
    assert "main_web.py --users" in invited.get("/setup/users").text
    assert leads_to(invited.post("/setup/skip")) == (303, "/")
    assert invited.get("/users").status_code == 403
    other = pictures.parent / "other"
    other.mkdir()
    assert add(invited, other).status_code == 403
    late = visitor()
    accept(late, host_link.create("guests"))
    assert late.get("/users").status_code == 403


def test_a_printed_link_can_make_the_first_user(visitor, invited, pictures):  # noqa: F811
    invited.get("/setup/folders")
    add(invited, pictures)
    invited.post("/setup/users", data=new_user("Anna"))
    assert 'aria-label="Your profile, Anna"' in invited.get("/").text


def test_a_printed_link_works_once(visitor):  # noqa: F811
    link = host_link.create("guests")
    first, second = visitor(), visitor()
    accept(first, link)
    accept(second, link)
    assert first.get("/setup/folders").status_code == 200 and second.get("/setup/folders").status_code == 403


def test_a_printed_link_waits_for_its_button(visitor):  # noqa: F811
    """A chat program that looks at the link for a preview must not use it up.
    And a browser that comes from another website sends the cookie only after
    the button was pressed."""
    link, client = host_link.create("guests"), visitor()
    for _ in range(2):
        page = client.get(link, headers=PAGE)
        assert page.status_code == 200 and link.partition("key=")[2] in page.text and "set-cookie" not in page.headers
        assert page.headers["cache-control"] == "no-store"
    assert client.get("/setup", headers=PAGE).status_code == 403
    assert leads_to(accept(client, link)) == (303, "/") and client.get("/setup/folders").status_code == 200
    assert leads_to(visitor().get(link)) == (303, "/"), "used up"


def test_a_printed_link_takes_nothing_from_the_browser_here(host):
    accept(host, host_link.create("guests"))
    assert "const ON_HOST = true" in host.get("/setup/folders").text


def test_a_printed_link_signs_nobody_in(visitor):  # noqa: F811
    users.sign_in_here(users.add("Anna", "correct horse").id)
    client = visitor()
    accept(client, host_link.create("guests"))
    assert client.get("/settings").status_code == 401


def test_the_link_in_the_terminal(visitor, monkeypatch, capsys, pictures):  # noqa: F811
    monkeypatch.setattr(launcher, "is_running", lambda: False)
    assert launcher.main(["--link"]) == 0
    assert "not running" in capsys.readouterr().out

    monkeypatch.setattr(launcher, "is_running", lambda: True)
    monkeypatch.setattr(first_start, "_own_address", lambda: "192.168.1.7")
    launcher.main(["--link"])
    printed = capsys.readouterr().out
    link = next(word for word in printed.split() if word.startswith("http://192.168.1.7:8000/open?key="))
    client = visitor()
    accept(client, link.partition(":8000")[2])
    assert client.get("/setup/folders").status_code == 200

    folders.add(pictures)
    client.post("/setup/skip")
    launcher.main(["--link"])
    assert "set up already" in capsys.readouterr().out
