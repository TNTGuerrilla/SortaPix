"""A browser counts as being on this computer only after a program here has
opened it with a link that works once."""
import json
import os
import re
import socket
import threading
from pathlib import Path
from urllib.parse import quote

import pytest

import launcher
from backend import auth, host_link, users

ONLY_HERE = "/open_directory?id=1", "/api/browse", "/api/folders/browse"


@pytest.fixture
def visitor(photo_library, monkeypatch):
    """Makes a browser with its own cookies."""
    import subprocess

    from fastapi.testclient import TestClient

    import backend.api as api

    photo_library.add("a.jpg")
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **options: None)
    monkeypatch.setattr(host_link, "pick", lambda kind: "C:/photos")
    return lambda address="127.0.0.1": TestClient(api.app, follow_redirects=False, client=(address, 5000))


@pytest.fixture
def clock(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(host_link, "_now", lambda: now[0])
    return now


def is_on_host(browser):
    answers = {browser.post(address).status_code for address in ONLY_HERE}
    assert len(answers) == 1 and answers <= {200, 403}
    offered = "Show in Folder" in browser.get("/").text
    assert offered == (answers == {200}), "the menu and the routes disagree"
    return offered


def test_a_link_works_once(visitor):
    link = host_link.create()
    first, second = visitor(), visitor()
    response = first.get(link)
    assert (response.status_code, response.headers["location"]) == (303, "/")
    assert response.headers["cache-control"] == "no-store"
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "samesite=strict" in cookie.lower() and "Max-Age=2592000" in cookie
    assert is_on_host(first)

    response = second.get(link)
    assert (response.status_code, response.headers["location"]) == (303, "/")
    assert "set-cookie" not in response.headers and not is_on_host(second)


def test_a_link_ends_after_fifteen_minutes(visitor, clock):
    links = [host_link.create(), host_link.create()]
    clock[0] += 14 * 60
    early, late = visitor(), visitor()
    early.get(links[0])
    clock[0] += 2 * 60
    late.get(links[1])
    assert is_on_host(early) and not is_on_host(late)


@pytest.mark.parametrize("address", ["/open", "/open?key=", "/open?key=abc", "/open?key=%F0%9F", "/open?key=a&key=b"])
def test_a_made_up_link_leads_home(visitor, address):
    browser = visitor()
    response = browser.get(address)
    assert response.headers["location"] == "/" and not is_on_host(browser)


def test_coming_from_localhost_proves_nothing(visitor):
    browser = visitor("127.0.0.1")
    for address in ONLY_HERE:
        response = browser.post(address)
        assert response.status_code == 403 and "the computer that runs SortaPix" in response.json()["error"]


def test_a_made_up_cookie_proves_nothing(visitor):
    host_link.create()
    [stored] = json.load(open(host_link.FILE))["links"]
    for value in ("", "x", stored):
        browser = visitor()
        browser.cookies.set(host_link.COOKIE, value)
        assert not is_on_host(browser)


def test_a_link_alone_does_not_sign_in(visitor):
    users.add("Anna", "correct horse")
    browser = visitor()
    assert browser.get(host_link.create()).headers["location"] == "/"
    assert browser.get("/", headers={"accept": "text/html"}).headers["location"].startswith("/login")
    browser.post("/login", data={"name": "Anna", "password": "correct horse"})
    assert is_on_host(browser)


def test_a_link_signs_in_who_was_chosen_for_this_computer(visitor):
    anna, ben = users.add("Anna", "correct horse"), users.add("Ben", "correct horse")
    users.sign_in_here(ben.id)
    assert visitor().get("/open?key=made-up").status_code == 303
    browser, other, busy = visitor(), visitor(), visitor()
    link = host_link.create()
    browser.get(link)
    other.get(link)
    assert 'aria-label="Your profile, Ben"' in browser.get("/settings").text
    assert other.get("/settings").status_code == 401

    # Whoever signed in with a password stays signed in.
    busy.post("/login", data={"name": "Anna", "password": "correct horse"})
    busy.get(host_link.create())
    assert 'aria-label="Your profile, Anna"' in busy.get("/settings").text

    browser.post("/login/out")
    assert browser.get("/settings").status_code == 401
    browser.get(host_link.create())
    assert browser.get("/settings").status_code == 200
    users.sign_in_here(None)
    assert browser.get("/settings").status_code == 401 and busy.get("/settings").status_code == 200


def test_without_a_login_a_link_signs_nobody_in(visitor):
    anna = users.add("Anna", "correct horse")
    users.sign_in_here(anna.id)
    users.turn(False)
    browser = visitor()
    browser.get(host_link.create())
    assert is_on_host(browser) and auth.COOKIE not in browser.cookies


def test_a_browser_is_remembered_for_thirty_days_from_the_last_opening(visitor, clock):
    browser, other = visitor(), visitor()
    for one in (browser, other):
        one.get(host_link.create())
    clock[0] += 20 * 86400
    browser.get(host_link.create())
    assert len(json.load(open(host_link.FILE))["browsers"]) == 2, "the old one of the same browser is dropped"
    clock[0] += 20 * 86400
    assert is_on_host(browser) and not is_on_host(other)
    clock[0] += 11 * 86400
    assert not is_on_host(browser)
    host_link.create()
    assert json.load(open(host_link.FILE))["browsers"] == {}


def test_only_hashes_are_stored(visitor):
    link, browser = host_link.create(), visitor()
    browser.get(host_link.create())
    stored = open(host_link.FILE).read()
    assert link.partition("key=")[2] not in stored and browser.cookies[host_link.COOKIE] not in stored
    if os.name != "nt":
        assert os.stat(host_link.FILE).st_mode & 0o777 == 0o600


@pytest.mark.parametrize("text", ["", "[]", "{", '{"links": 5, "browsers": {}}', '{"links": {"a": "b"}, "browsers": {}}'])
def test_a_damaged_file_trusts_nobody_and_is_replaced(visitor, text):
    browser = visitor()
    browser.get(host_link.create())
    with open(host_link.FILE, "w") as file:
        file.write(text)
    assert not is_on_host(browser)
    browser.get(host_link.create())
    assert is_on_host(browser)


def test_links_made_at_once_all_work(visitor):
    links = []
    makers = [threading.Thread(target=lambda: links.append(host_link.create())) for _ in range(8)]
    for maker in makers:
        maker.start()
    for maker in makers:
        maker.join()
    for link in links:
        browser = visitor()
        browser.get(link)
        assert is_on_host(browser)


def test_other_devices_can_copy_the_address(visitor, photo_library):
    browser = visitor("192.168.1.50")
    page = browser.get("/").text
    assert "Copy Address" in page and "Show in Folder" not in page
    assert browser.get("/metadata/1").json()["address"] == str(photo_library.folder / "a.jpg")


# Opening the browser

@pytest.fixture
def terminal(monkeypatch):
    """SortaPix started by hand in a terminal, on a computer with a screen."""
    class Stream:
        def isatty(self):
            return True

    monkeypatch.setattr(launcher.sys, "stdin", Stream())
    monkeypatch.setattr(launcher.sys, "platform", "linux")
    monkeypatch.setattr(launcher.sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    for name in ("WAYLAND_DISPLAY", "SSH_CONNECTION"):
        monkeypatch.delenv(name, raising=False)


def started_with(monkeypatch, tmp_path, codes):
    seen, codes = [], iter(codes)
    monkeypatch.setattr(launcher, "_run_server", lambda root, *options: seen.append(options) or next(codes))
    monkeypatch.setattr(launcher.subprocess, "call", lambda *args, **options: 0)
    launcher.supervise(tmp_path)
    return seen


def test_the_browser_opens_once_and_not_after_an_update(terminal, monkeypatch, tmp_path):
    assert started_with(monkeypatch, tmp_path, [launcher.UPDATE_EXIT, 0]) == [("--open-browser",), ()]


def test_the_browser_opens_only_when_started_in_a_terminal(terminal, monkeypatch, tmp_path):
    monkeypatch.setattr(launcher.sys, "stdin", None)
    assert started_with(monkeypatch, tmp_path, [0]) == [()]


@pytest.mark.parametrize("screen, opens", [("DISPLAY", True), ("WAYLAND_DISPLAY", True), (None, False)])
def test_linux_needs_a_screen(terminal, monkeypatch, tmp_path, screen, opens):
    monkeypatch.delenv("DISPLAY")
    if screen:
        monkeypatch.setenv(screen, "0")
    assert started_with(monkeypatch, tmp_path, [0]) == [("--open-browser",) if opens else ()]


def test_a_terminal_on_another_computer_opens_nothing(terminal, monkeypatch, tmp_path):
    monkeypatch.setenv("SSH_CONNECTION", "192.168.1.5 1 192.168.1.6 22")
    assert started_with(monkeypatch, tmp_path, [0]) == [()]


def test_the_link_that_is_opened_works(visitor, monkeypatch):
    opened = []
    monkeypatch.setattr(host_link.webbrowser, "open", lambda address: opened.append(address) or True)
    host_link.open_browser()
    [address] = opened
    start = f"http://localhost:{launcher.PORT}"
    assert address.startswith(start + "/open?key=")
    browser = visitor()
    browser.get(address[len(start):])
    assert is_on_host(browser)


def test_a_link_can_lead_to_a_page(visitor, monkeypatch):
    opened = []
    monkeypatch.setattr(host_link.webbrowser, "open", lambda address: opened.append(address) or True)
    host_link.open_browser("/albums")
    [address] = opened
    response = visitor().get(address[len(f"http://localhost:{launcher.PORT}"):])
    assert response.headers["location"] == "/albums"


@pytest.mark.parametrize("page", ["https://example.com/", "//example.com/", "/login/out", "albums", "/albums?x=1", "/open"])
def test_a_link_leads_nowhere_else(visitor, page):
    """The link is in the browser's list of visited pages, where anyone could
    change it and send it on."""
    browser = visitor()
    response = browser.get(f"{host_link.create()}&next={quote(page)}")
    assert is_on_host(browser)
    assert response.headers["location"] == "/"


def test_every_page_a_link_can_lead_to_is_there(visitor):
    browser = visitor()
    assert {page: browser.get(page).status_code for page in host_link.PAGES} == dict.fromkeys(host_link.PAGES, 200)


@pytest.fixture
def running(monkeypatch):
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        monkeypatch.setattr(launcher, "PORT", server.getsockname()[1])
        yield


def test_the_open_command(terminal, running, monkeypatch):
    opened = []
    monkeypatch.setattr(host_link.webbrowser, "open", lambda address: opened.append(address) or True)
    monkeypatch.setattr(launcher, "ROOT", Path.cwd())
    assert launcher.main(["--open"]) == 0 and len(opened) == 1


def test_the_open_command_needs_a_screen(terminal, running, monkeypatch, capsys):
    monkeypatch.delenv("DISPLAY")
    monkeypatch.setattr(host_link.webbrowser, "open", lambda address: pytest.fail("opened"))
    host_link.open_from_terminal()
    out = capsys.readouterr().out
    assert "no screen" in out and "key=" not in out


def test_the_open_command_needs_sortapix_to_run(terminal, monkeypatch, capsys):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        monkeypatch.setattr(launcher, "PORT", free.getsockname()[1])
    monkeypatch.setattr(host_link.webbrowser, "open", lambda address: pytest.fail("opened"))
    host_link.open_from_terminal()
    assert "SortaPix is not running" in capsys.readouterr().out
