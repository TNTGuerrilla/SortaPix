"""What the icon next to the clock asks the server for, one line at a time."""
import asyncio
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import launcher
from backend import first_start, from_icon, host_link, scanner, updates


@pytest.fixture
def opened(monkeypatch):
    pages = []
    monkeypatch.setattr(host_link, "open_browser", lambda page="/": pages.append(page))
    return pages


def test_a_page_is_opened(opened):
    from_icon.obey("open /albums")
    from_icon.obey("open /")
    assert opened == ["/albums", "/"]


def test_until_the_setup_is_done_every_page_is_the_setup(opened, monkeypatch):
    monkeypatch.setattr(first_start, "finished", lambda: False)
    from_icon.obey("open /albums")
    from_icon.obey("scan")
    assert opened == ["/", "/"]


def test_with_a_login_pages_open_even_without_a_folder(opened, monkeypatch):
    """After its only folder was removed and erased, for example."""
    from backend import users

    users.add("Anna", "correct horse")
    monkeypatch.setattr(first_start, "finished", lambda: False)
    from_icon.obey("open /settings")
    assert opened == ["/settings"]


def test_a_scan_starts_in_the_servers_own_thread(monkeypatch):
    """asyncio only lets a task start there."""
    async def run():
        asked = asyncio.Event()

        def request_scan():
            asyncio.get_running_loop()
            asked.set()

        monkeypatch.setattr(scanner, "request_scan", request_scan)
        monkeypatch.setattr(from_icon, "loop", asyncio.get_running_loop())
        await asyncio.to_thread(from_icon.obey, "scan")
        await asyncio.wait_for(asked.wait(), 5)

    asyncio.run(run())


def test_an_update_starts_and_the_page_that_shows_it_opens(opened, monkeypatch):
    begun = []
    monkeypatch.setattr(updates, "begin", lambda: begun.append(1))
    from_icon.obey("update")
    assert begun == [1] and opened == ["/settings"]


@pytest.mark.parametrize("line", ["", "nonsense", "open", "open https://example.com/", "open /albums/../open"])
def test_anything_else_does_nothing_worse_than_open_the_start_page(monkeypatch, line):
    addresses = []
    monkeypatch.setattr(host_link.webbrowser, "open", lambda address: addresses.append(address) or True)
    from_icon.obey(line)
    assert not [address for address in addresses if "next=" in address or "example" in address]


def test_one_failure_does_not_end_the_listening(monkeypatch, capsys):
    monkeypatch.setattr(updates, "begin", lambda: 1 / 0)
    from_icon.obey("update")
    assert "division by zero" in capsys.readouterr().out


@pytest.mark.parametrize("with_icon, named, not_named", [
    (True, "icon next to the clock", "python main_web.py"), (False, "python main_web.py", "icon next to the clock")])
def test_people_are_told_what_works_for_them(monkeypatch, photo_library, with_icon, named, not_named):
    """Someone who has never seen a terminal must not be sent to one."""
    from fastapi.testclient import TestClient

    import backend.api as api
    from backend import users

    monkeypatch.setattr(launcher, "with_icon", with_icon)
    asks = {"headers": {"accept": "text/html"}, "follow_redirects": False}
    texts = {}
    browser = TestClient(api.app)
    texts["folders"] = browser.get("/folders").text
    texts["only here"] = browser.post("/api/browse").json()["error"]
    monkeypatch.setattr(first_start, "finished", lambda: False)
    texts["not set up"] = browser.get("/", **asks).text
    monkeypatch.setattr(first_start, "finished", lambda: True)
    users.add("Anna", "correct horse")
    texts["login"] = browser.get("/login").text
    browser.post("/login", data={"name": "Anna", "password": "correct horse"})
    texts["settings"] = browser.get("/settings").text
    for place, text in texts.items():
        assert named in text and not_named not in text, place


LISTENS = """
    import os, sys, threading, time
    sys.path.insert(0, {repo!r})
    import launcher
    ended = threading.Event()
    launcher.when_launcher_ends(ended.set, lambda line: print("got", line, flush=True))
    print("ended" if ended.wait(20) else "still waiting", flush=True)
"""


def test_each_line_arrives_and_the_end_of_the_launcher_still_stops_the_server():
    script = textwrap.dedent(LISTENS).format(repo=str(Path(launcher.__file__).parent))
    server = subprocess.Popen([sys.executable, "-X", "utf8", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8")
    server.stdin.write("open /albums\nscan\n")
    server.stdin.flush()
    assert [server.stdout.readline().strip() for _ in range(2)] == ["got open /albums", "got scan"]
    assert server.communicate(timeout=20)[0].strip() == "ended"
