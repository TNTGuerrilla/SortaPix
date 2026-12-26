"""The login: everyone with a name and password of their own, the first of them
added on the computer that runs SortaPix."""
import os
import re

import pytest

pytestmark = pytest.mark.slow

PASSWORD = "correct horse"
PAGE = {"accept": "text/html"}
OPEN_PATHS = {"/login", "/open", "/static/style.css", "/static/favicon.ico"}


@pytest.fixture
def clock(monkeypatch):
    from backend import auth, users

    class Clock:
        now = 1_800_000_000.0

        def time(self):
            return self.now

    clock = Clock()
    monkeypatch.setattr(auth, "_now", clock.time)
    monkeypatch.setattr(users, "_now", clock.time)
    return clock


@pytest.fixture
def visitor():
    """Makes a browser of its own, with its own cookies."""
    from fastapi.testclient import TestClient

    import backend.api as api

    return lambda address="192.168.1.50", base="http://testserver": TestClient(
        api.app, base_url=base, follow_redirects=False, client=(address, 5000))


@pytest.fixture
def locked(clock):
    from backend import users

    return users.add("Anna", PASSWORD)


@pytest.fixture
def host(visitor):
    """The browser that SortaPix opened on its own computer."""
    from backend import host_link

    client = visitor("127.0.0.1")
    client.get(host_link.create())
    return client


def sign_in(client, password=PASSWORD, name="Anna", **data):
    return client.post("/login", data={"name": name, "password": password, **data})


def new_user(name="Ben", password=PASSWORD, repeat=None):
    return {"name": name, "password": password, "repeat": password if repeat is None else repeat}


def is_in(client):
    return client.get("/api/tag_names?prefix=zzz").status_code == 200


def test_nothing_changes_until_there_is_a_user(visitor):
    assert is_in(visitor())
    assert visitor().get("/settings", headers=PAGE).status_code == 200
    assert "private" not in visitor().get("/static/style.css").headers.get("cache-control", "")


def test_every_address_refuses_a_visitor_who_is_not_signed_in(visitor, locked):
    """Lists the app's own routes, so one added later is covered too."""
    from starlette.routing import Mount, WebSocketRoute

    import backend.api as api

    client, checked = visitor(), 0
    for route in api.app.routes:
        if isinstance(route, WebSocketRoute) or type(route).__name__ == "APIWebSocketRoute":
            continue
        path = re.sub(r"\{[^}]*\}", "1", route.path)
        paths = [f"{path}/a.jpg", f"{path}/thumbs/images/a.jpg"] if isinstance(route, Mount) else [path]
        for url in paths:
            for method in getattr(route, "methods", None) or {"GET", "HEAD", "POST"}:
                if url in OPEN_PATHS:
                    continue
                assert client.request(method, url).status_code == 401, (method, url)
                checked += 1
    assert checked > 60


@pytest.mark.parametrize("url", ["/static/style.css/", "/static/../data/config.json", "/static/style.css/../thumbs/a.jpg",
                                 "/static/thumbs/%2e%2e/style.css", "//static/style.css", "/login/", "/login/out/x", "/open/x",
                                 "/LOGIN", "/login%2f..%2fpeople", "/no-such-page", "/docs", "/openapi.json"])
def test_an_address_that_only_looks_open_is_refused(visitor, locked, url):
    assert visitor().get(url).status_code == 401


def test_live_updates_need_the_login(visitor, locked):
    from starlette.websockets import WebSocketDisconnect

    client = visitor()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/updates"):
            pass
    sign_in(client)
    with client.websocket_connect("/ws/updates"):
        pass


def test_live_updates_stop_once_a_device_is_signed_out(visitor, locked, monkeypatch):
    import asyncio

    import backend.api as api
    from backend import auth, users

    class Socket:
        def __init__(self, token):
            self.cookies, self.sent, self.closed = {auth.COOKIE: token}, [], False

        async def send_text(self, text):
            self.sent.append(text)

        async def close(self, code):
            self.closed = True

    ben = users.add("Ben", PASSWORD)
    stays, leaves, removed = (Socket(users.start_session(user.id, True)[0]) for user in (locked, locked, ben))
    users.end_session(leaves.cookies[auth.COOKIE])
    users.remove(ben.id)
    monkeypatch.setattr(api, "active_connections", [stays, leaves, removed])
    monkeypatch.setattr(api, "build_media_message", lambda media_id: {"type": "new_media", "id": 1, "name": "a.jpg"})
    asyncio.run(api.broadcast_new_media(1))

    assert len(stays.sent) == 1 and not stays.closed
    assert leaves.sent == removed.sent == [] and leaves.closed and removed.closed
    assert api.active_connections == [stays]


def test_signing_in_opens_everything_and_signing_out_closes_it(visitor, locked):
    client = visitor()
    assert not is_in(client)
    response = sign_in(client)
    assert (response.status_code, response.headers["location"]) == (303, "/")
    assert is_in(client)
    assert not is_in(visitor())

    stolen = client.cookies.get("sortapix_session")
    assert client.post("/login/out").status_code == 303
    assert not is_in(client)
    client.cookies.set("sortapix_session", stolen)
    assert not is_in(client)


def test_the_cookie_is_kept_from_scripts_and_other_sites(visitor, locked):
    plain = sign_in(visitor(), remember="yes").headers["set-cookie"].lower()
    assert "httponly" in plain and "samesite=strict" in plain and "max-age=2592000" in plain and "path=/" in plain
    assert "secure" not in plain
    assert "secure" in sign_in(visitor(base="https://testserver")).headers["set-cookie"].lower()


@pytest.mark.parametrize("data, seconds", [({"remember": "yes"}, 30 * 86400), ({}, 8 * 3600)])
def test_a_device_stays_signed_in_for_30_days_or_8_hours_also_through_a_restart(visitor, locked, clock, data, seconds):
    from backend import auth

    client = visitor()
    assert f"max-age={seconds}" in sign_in(client, **data).headers["set-cookie"].lower()
    auth.forget_everything()
    clock.now += seconds - 60
    assert is_in(client)
    clock.now += 120
    assert not is_in(client)


def test_remembering_the_device_is_a_choice(visitor, locked):
    box = re.search(r'<input type="checkbox" name="remember"[^>]*>', visitor().get("/login").text).group()
    assert "checked" not in box


def test_a_wrong_name_and_a_wrong_password_are_told_the_same_way(visitor, locked):
    answers = [sign_in(visitor(), "wrong"), sign_in(visitor(), name="Nobody"), sign_in(visitor(), "", ""),
               sign_in(visitor(), "x" * 1025)]
    assert {answer.status_code for answer in answers} == {401}
    assert len({answer.text for answer in answers}) == 1


@pytest.mark.parametrize("token", ["", "x", "0" * 64, "\u00e9"])
def test_a_made_up_cookie_does_not_work(visitor, locked, token):
    assert visitor().get("/people", headers={"cookie": f"sortapix_session={token}".encode("utf-8")}).status_code == 401


def test_neither_the_password_nor_a_usable_cookie_is_stored(visitor, locked, login_files):
    client = visitor()
    sign_in(client)
    stored = (login_files / "auth.json").read_text(encoding="utf-8")
    assert PASSWORD not in stored and client.cookies.get("sortapix_session") not in stored


def test_other_accounts_on_the_computer_cannot_read_the_file(login_files, monkeypatch):
    """Windows ignores this mode and uses the permissions of the folder."""
    from backend import users

    # Left behind by someone else, and readable by everyone.
    (login_files / "auth.json.tmp").write_text("old", encoding="utf-8")
    os.chmod(login_files / "auth.json.tmp", 0o666)
    created, real_open = {}, os.open

    def watched_open(path, flags, mode=0o777, **kwargs):
        created[os.path.basename(path)] = (mode, bool(flags & os.O_EXCL))
        return real_open(path, flags, mode, **kwargs)

    monkeypatch.setattr(users.os, "open", watched_open)
    users.add("Anna", PASSWORD)

    assert created == {"auth.json.tmp": (0o600, True), "auth.json.lock": (0o600, True)}
    if os.name != "nt":
        assert os.stat(login_files / "auth.json").st_mode & 0o777 == 0o600


def test_a_page_leads_to_the_login_and_back(visitor, locked):
    client = visitor()
    response = client.get("/people/Ann%20B?x=1&y=2", headers=PAGE)
    assert response.status_code == 303
    assert response.headers["cache-control"] == "no-store"
    form = client.get(response.headers["location"])
    assert form.status_code == 200
    target = re.search(r'name="next" value="([^"]*)"', form.text).group(1).replace("&amp;", "&")
    assert sign_in(client, next=target).headers["location"] == "/people/Ann%20B?x=1&y=2"


@pytest.mark.parametrize("target", ["//evil.example", "/\\evil.example", "https://evil.example", "/\t/evil.example",
                                    "javascript:alert(1)", "", "\\\\evil.example", "/a\r\nx: y"])
def test_the_login_never_leads_to_another_site(visitor, locked, target):
    assert sign_in(visitor(), next=target).headers["location"] == "/"


def test_photos_are_not_kept_by_a_shared_cache(visitor, locked):
    """Cloudflare keeps .jpg files for everyone unless told not to."""
    client = visitor()
    sign_in(client)
    assert client.get("/static/theme.js").headers["cache-control"] == "private"


def test_five_wrong_passwords_start_a_growing_delay(visitor, locked, clock):
    client = visitor()
    assert [sign_in(client, "wrong").status_code for _ in range(5)] == [401] * 5
    assert sign_in(client).status_code == 429

    clock.now += 31
    assert sign_in(client, "wrong").status_code == 401
    clock.now += 31
    assert sign_in(client).status_code == 429
    clock.now += 31
    assert sign_in(client).status_code == 303
    assert sign_in(client, "wrong").status_code == 401


def test_signing_in_as_oneself_does_not_help_to_guess_someone_elses_password(visitor, locked, clock):
    from backend import users

    users.add("Ben", PASSWORD)
    client = visitor()
    for _ in range(4):
        assert sign_in(client, "wrong").status_code == 401
        assert sign_in(client, name="BEN").status_code == 303
    assert sign_in(client, "wrong").status_code == 401
    assert sign_in(client, "wrong").status_code == 429
    # Each further guess costs more, whatever succeeds in between.
    for wait in (31, 61, 121):
        clock.now += wait
        assert sign_in(client, name="Ben").status_code == 303
        assert sign_in(client, "wrong").status_code == 401
        assert sign_in(client, "wrong").status_code == 429


def test_guessing_many_names_counts_together(visitor, locked):
    client = visitor()
    assert [sign_in(client, name=f"Name {n}").status_code for n in range(6)] == [401] * 5 + [429]


def test_changing_ones_own_password_does_not_clear_guesses_at_others(visitor, locked):
    from backend import users

    users.add("Ben", PASSWORD)
    ben = visitor()
    sign_in(ben, name="Ben")
    for n in range(4):
        sign_in(ben, "wrong")
    same = {"current": PASSWORD, "password": PASSWORD, "repeat": PASSWORD}
    assert ben.post("/password", data=same).status_code == 303
    assert sign_in(ben, "wrong").status_code == 401
    assert sign_in(ben, "wrong").status_code == 429


def test_the_delay_does_not_lock_out_other_devices(visitor, locked):
    attacker = visitor("203.0.113.9")
    for _ in range(6):
        sign_in(attacker, "wrong")
    assert sign_in(visitor("192.168.1.50")).status_code == 303


def test_an_ipv6_network_counts_as_one_visitor(visitor, locked):
    for n in range(1, 6):
        sign_in(visitor(f"2001:db8:1:2::{n}"), "wrong")
    assert sign_in(visitor("2001:db8:1:2:ffff::9")).status_code == 429
    assert sign_in(visitor("2001:db8:1:3::9")).status_code == 303


def test_attempts_sent_all_at_once_are_counted(locked):
    from concurrent.futures import ThreadPoolExecutor

    from backend import auth

    with ThreadPoolExecutor(20) as pool:
        waits = list(pool.map(lambda _: auth.attempts.begin("203.0.113.9"), range(40)))
    assert waits.count(0) == 5


def test_the_same_password_typed_on_another_system_works(visitor):
    from backend import users

    users.add("Anna", "caf\u00e9 garden")
    assert sign_in(visitor(), "cafe\u0301 garden").status_code == 303


# The first user

def test_only_this_computer_adds_the_first_user(visitor, host):
    """Or anyone on the network could make the first account, and lock the
    owner out. Coming from localhost proves nothing, as proxies do too."""
    from backend import users

    for client in (visitor(), visitor("127.0.0.1")):
        for response in (client.post("/users", data=new_user("Eve")), client.get("/users"), client.post("/login/on")):
            assert response.status_code == 403
    assert users.everyone() == [] and not users.is_on()

    assert host.get("/users").status_code == 200
    assert host.post("/users", data=new_user("Anna")).status_code == 303
    assert is_in(host) and not is_in(visitor())
    assert sign_in(visitor()).status_code == 303


def test_an_unusable_new_user_is_explained(host):
    from backend import users

    for data, reason in ((new_user("", PASSWORD), "Type a name"), (new_user("Anna", "short"), "at least 8"),
                         (new_user("Anna", PASSWORD, "different one"), "not the same")):
        response = host.post("/users", data=data)
        assert response.status_code == 400 and reason in response.text
    assert 'value="Anna"' in response.text and PASSWORD not in response.text
    assert users.everyone() == []


# With users

def test_everyone_who_signs_in_can_add_others(visitor, locked):
    from backend import users

    client = visitor()
    assert client.post("/users", data=new_user()).status_code == 401
    sign_in(client)
    response = client.post("/users", data=new_user())
    assert (response.status_code, response.headers["location"]) == (303, "/settings#login")
    ben = visitor()
    assert sign_in(ben, name="ben").status_code == 303
    assert ben.post("/users", data=new_user("Cleo")).status_code == 303
    assert [user.may_delete for user in users.everyone()] == [False] * 3
    # The one who added them is still the one who is signed in.
    assert "signed in as <strong>Anna</strong>" in client.get("/settings").text


def test_changing_ones_password(visitor, locked):
    from backend import users

    users.add("Ben", PASSWORD)
    here, there, ben = visitor(), visitor(), visitor()
    for client, name in ((here, "Anna"), (there, "Anna"), (ben, "Ben")):
        sign_in(client, name=name)

    def change(current, password="a new password", repeat="a new password"):
        return here.post("/password", data={"current": current, "password": password, "repeat": repeat})

    assert here.get("/password").status_code == 200
    assert change("wrong").status_code == 401
    assert change(PASSWORD, "short", "short").status_code == 400
    assert change(PASSWORD, repeat="another one").status_code == 400
    assert is_in(there)
    assert change(PASSWORD).status_code == 303
    assert is_in(here) and not is_in(there) and is_in(ben)
    assert sign_in(visitor()).status_code == 401
    assert sign_in(visitor(), "a new password").status_code == 303
    assert sign_in(visitor(), name="Ben").status_code == 303


def test_guessing_the_current_password_is_slowed_down(visitor, locked):
    client = visitor()
    sign_in(client)
    data = {"current": "wrong", "password": "a new password", "repeat": "a new password"}
    assert [client.post("/password", data=data).status_code for _ in range(6)] == [401] * 5 + [429]


def test_there_is_no_password_to_change_without_a_login(visitor):
    assert visitor().get("/password").headers["location"] == "/settings"


@pytest.mark.parametrize("url", ["/login/off", "/login/code", "/login/reset"])
def test_no_page_can_turn_the_login_off_or_reset_a_password(visitor, locked, url):
    client = visitor()
    sign_in(client)
    assert client.get(url).status_code == client.post(url, data={"password": PASSWORD}).status_code == 404
    assert not is_in(visitor())


def test_the_login_is_turned_on_again_from_this_computer(visitor, host, locked):
    from backend import users

    users.turn(False)
    assert is_in(visitor())
    assert visitor().post("/login/on").status_code == 403 and not users.is_on()
    assert host.post("/login/on").headers["location"] == "/login"
    assert users.is_on() and not is_in(visitor())


def test_a_damaged_file_lets_nobody_in(visitor, locked, login_files):
    client = visitor()
    sign_in(client)
    (login_files / "auth.json").write_text("{", encoding="utf-8")
    assert not is_in(client)
    assert sign_in(client).status_code == 401
    assert client.get("/login").status_code == 200


def test_a_change_in_the_terminal_reaches_the_running_app(visitor, locked):
    """The command runs in a program of its own, so only the file tells."""
    import subprocess
    import sys

    from backend import users

    client = visitor()
    sign_in(client)
    subprocess.run([sys.executable, "-c", "import sys; from backend import users; users.FILE = sys.argv[1]\n"
                    "users.set_password(users.everyone()[0].id, 'from the terminal')", users.FILE], check=True)
    assert not is_in(client)
    assert sign_in(client, "from the terminal").status_code == 303


@pytest.mark.parametrize("url", ["/login", "/login/out", "/login/on", "/users", "/password"])
def test_another_site_cannot_use_these_forms(host, locked, url):
    from backend import users

    sign_in(host)
    response = host.post(url, data={**new_user(), "current": PASSWORD}, headers={"origin": "http://evil.example"})
    assert response.status_code == 403
    assert is_in(host) and len(users.everyone()) == 1


def test_a_visitor_cannot_send_a_huge_form(visitor, locked):
    assert visitor().post("/login", data={"password": "x" * 100_000}).status_code == 413
    assert visitor().post("/login", content=iter([b"password=x"]),
                          headers={"content-type": "application/x-www-form-urlencoded"}).status_code == 411


def test_text_from_the_address_is_shown_as_text(visitor, locked):
    assert "<script>x" not in visitor().get('/login?next=/"><script>x').text


def test_settings_offers_what_fits(visitor, host):
    from backend import users

    other = visitor()
    assert "Add the first user" in host.get("/settings").text
    page = other.get("/settings").text
    assert "Add the first user" not in page and "on the computer that runs SortaPix" in page
    users.add("Anna", PASSWORD)
    users.add("<b>Ben", PASSWORD)
    sign_in(other)
    page = other.get("/settings").text
    assert "Sign out" in page and "Change my password" in page and "Add a user" in page and "--users" in page
    assert "&lt;b&gt;Ben" in page and "<b>Ben" not in page
    users.turn(False)
    assert "Turn on the login" in host.get("/settings").text
    page = other.get("/settings").text
    assert "Turn on the login" not in page and "Ben" not in page and "Anna" not in page
