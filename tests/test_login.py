"""The optional login: one shared password in front of everything, and a way
back in for whoever can open files on the computer that runs SortaPix."""
import json
import os
import re

import pytest

pytestmark = pytest.mark.slow

PASSWORD = "correct horse"
PAGE = {"accept": "text/html"}
OPEN_PATHS = {"/login", "/login/code", "/login/reset", "/static/style.css", "/static/favicon.ico"}


@pytest.fixture
def clock(monkeypatch):
    from backend import auth

    class Clock:
        now = 1_800_000_000.0

        def time(self):
            return self.now

    clock = Clock()
    monkeypatch.setattr(auth, "_now", clock.time)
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
    from backend import auth

    auth.set_password(PASSWORD)


def sign_in(client, password=PASSWORD, **data):
    return client.post("/login", data={"password": password, **data})


def code_in(folder):
    return re.search(r"\b[A-Z2-9]{8}\b", (folder / "password-reset-code.txt").read_text(encoding="utf-8")).group()


def reset(client, code, password="a new password", repeat=None):
    return client.post("/login/reset", data={
        "code": code, "password": password, "repeat": password if repeat is None else repeat})


def is_in(client):
    return client.get("/api/tag_names?prefix=zzz").status_code == 200


def test_nothing_changes_until_a_password_is_set(visitor):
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
                                 "/static/thumbs/%2e%2e/style.css", "//static/style.css", "/login/", "/login/reset/x",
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
    from backend import auth

    class Socket:
        def __init__(self, token):
            self.cookies, self.sent, self.closed = {auth.COOKIE: token}, [], False

        async def send_text(self, text):
            self.sent.append(text)

        async def close(self, code):
            self.closed = True

    stays, leaves = Socket(auth.start_session()), Socket(auth.start_session())
    auth.end_session(leaves.cookies[auth.COOKIE])
    monkeypatch.setattr(api, "active_connections", [stays, leaves])
    monkeypatch.setattr(api, "build_media_message", lambda path: {"type": "new_media", "id": 1, "name": "a.jpg"})
    asyncio.run(api.broadcast_new_media("a.jpg"))

    assert len(stays.sent) == 1 and not stays.closed
    assert leaves.sent == [] and leaves.closed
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
    plain = sign_in(visitor()).headers["set-cookie"].lower()
    assert "httponly" in plain and "samesite=strict" in plain and "max-age=2592000" in plain and "path=/" in plain
    assert "secure" not in plain
    assert "secure" in sign_in(visitor(base="https://testserver")).headers["set-cookie"].lower()


def test_a_device_stays_signed_in_for_30_days_and_through_a_restart(visitor, locked, clock):
    from backend import auth

    client = visitor()
    sign_in(client)
    auth.forget_everything()
    clock.now += 29 * 86400
    assert is_in(client)
    clock.now += 2 * 86400
    assert not is_in(client)


@pytest.mark.parametrize("token", ["", "x", "0" * 64, "\u00e9"])
def test_a_made_up_cookie_does_not_work(visitor, locked, token):
    assert visitor().get("/people", headers={"cookie": f"sortapix_session={token}".encode("utf-8")}).status_code == 401


def test_neither_the_password_nor_a_usable_cookie_is_stored(visitor, locked, login_files):
    client = visitor()
    sign_in(client)
    stored = (login_files / "auth.json").read_text(encoding="utf-8")
    assert PASSWORD not in stored and client.cookies.get("sortapix_session") not in stored


def test_other_accounts_on_the_computer_cannot_read_the_files(login_files, monkeypatch):
    """Windows ignores these modes and uses the permissions of the folder."""
    from backend import auth

    # Left behind by someone else, and readable by everyone.
    for name in ("password-reset-code.txt", "auth.json.tmp"):
        (login_files / name).write_text("old", encoding="utf-8")
        os.chmod(login_files / name, 0o666)
    created, real_open = {}, os.open

    def watched_open(path, flags, mode=0o777, **kwargs):
        created[os.path.basename(path)] = (mode, bool(flags & os.O_EXCL))
        return real_open(path, flags, mode, **kwargs)

    monkeypatch.setattr(auth.os, "open", watched_open)
    auth.create_code()
    auth.set_password(PASSWORD)

    assert created == {"password-reset-code.txt": (0o600, True), "auth.json.tmp": (0o600, True)}
    if os.name != "nt":
        for name in ("password-reset-code.txt", "auth.json"):
            assert os.stat(login_files / name).st_mode & 0o777 == 0o600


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
    from backend import auth

    auth.set_password("caf\u00e9 garden")
    assert sign_in(visitor(), "cafe\u0301 garden").status_code == 303


def test_the_first_password_needs_a_code_from_the_computer(visitor, login_files, capsys):
    client = visitor("127.0.0.1")
    page = client.post("/login/code", headers=PAGE)
    assert (page.status_code, page.headers["location"]) == (303, "/login/reset")
    code = code_in(login_files)
    assert code in capsys.readouterr().out
    assert code not in client.get("/login/reset").text
    assert reset(client, "WRONGCDE").status_code == 401
    assert is_in(visitor())

    assert reset(client, f" {code[:4].lower()} {code[4:]} ").status_code == 303
    assert is_in(client)
    assert not is_in(visitor())
    assert sign_in(visitor(), "a new password").status_code == 303


def test_a_reset_signs_out_every_device_and_uses_up_the_code(visitor, locked, login_files):
    owner, other = visitor(), visitor()
    sign_in(other)
    owner.post("/login/code")
    code = code_in(login_files)
    assert reset(owner, code).status_code == 303
    assert is_in(owner) and not is_in(other)
    assert not (login_files / "password-reset-code.txt").exists()
    assert reset(visitor("192.168.1.51"), code, "another password").status_code == 401
    assert sign_in(visitor()).status_code == 401
    assert sign_in(visitor(), "a new password").status_code == 303


def test_a_code_lasts_15_minutes(visitor, locked, login_files, clock):
    client = visitor()
    client.post("/login/code")
    code = code_in(login_files)
    clock.now += 15 * 60 + 1
    assert reset(client, code).status_code == 401
    assert not (login_files / "password-reset-code.txt").exists()


def test_a_code_allows_five_attempts_even_from_different_places(visitor, locked, login_files):
    visitor().post("/login/code")
    code = code_in(login_files)
    for n in range(5):
        assert reset(visitor(f"203.0.113.{n}"), "WRONGCDE").status_code == 401
    assert reset(visitor(), code).status_code == 401
    assert sign_in(visitor()).status_code == 303


def test_asking_again_keeps_the_code_the_owner_is_typing(visitor, locked, login_files):
    visitor().post("/login/code")
    code = code_in(login_files)
    os.remove(login_files / "password-reset-code.txt")
    visitor("203.0.113.9").post("/login/code")
    assert code_in(login_files) == code
    assert reset(visitor(), code).status_code == 303


@pytest.mark.parametrize("password, repeat", [("short", "short"), ("long enough", "but different"),
                                              ("        ", "        "), ("x" * 1025, "x" * 1025)])
def test_an_unusable_new_password_does_not_use_up_an_attempt(visitor, locked, login_files, password, repeat):
    client = visitor()
    client.post("/login/code")
    for _ in range(6):
        assert reset(client, code_in(login_files), password, repeat).status_code == 400
    assert reset(client, code_in(login_files)).status_code == 303


def test_the_login_can_be_turned_off_with_the_password(visitor, locked, login_files):
    client = visitor()
    assert client.post("/login/off", data={"password": PASSWORD}).status_code == 401
    sign_in(client)
    assert client.get("/login/off").status_code == 200
    assert client.post("/login/off", data={"password": "wrong"}).status_code == 401
    assert not is_in(visitor())
    assert client.post("/login/off", data={"password": PASSWORD}).status_code == 303
    assert is_in(visitor())
    assert not (login_files / "auth.json").exists()


@pytest.mark.parametrize("content", ["", "{", "[]", "{}", "null", '{"salt": 1}', '{"hash": "", "salt": "", "sessions": {}}',
                                     '{"hash": "zz", "salt": "zz", "n": 16, "r": 8, "p": 1, "sessions": []}'])
def test_a_damaged_file_locks_everyone_out_until_a_reset(visitor, login_files, content):
    (login_files / "auth.json").write_text(content, encoding="utf-8")
    client = visitor()
    assert not is_in(client)
    assert sign_in(client, "").status_code in (400, 401)
    assert sign_in(client, PASSWORD).status_code == 401
    client.post("/login/code")
    assert reset(client, code_in(login_files)).status_code == 303
    assert is_in(client)


def test_a_password_set_in_the_terminal_reaches_the_running_app(visitor, locked, monkeypatch):
    """The command runs in a program of its own, so only the file tells."""
    from backend import auth

    client = visitor()
    sign_in(client)
    other = auth._new_state("from the terminal")
    with open(auth.AUTH_FILE, "w", encoding="utf-8") as handle:
        json.dump(other, handle, indent=1)
    assert not is_in(client)
    assert sign_in(client, "from the terminal").status_code == 303


def test_the_terminal_command_sets_a_password(visitor, monkeypatch, capsys):
    from backend import auth

    answers = iter(["short", "long enough", "different one", "long enough", "long enough"])
    monkeypatch.setattr(auth.getpass, "getpass", lambda prompt: next(answers))
    auth.reset_from_terminal()
    assert sign_in(visitor(), "long enough").status_code == 303
    assert "long enough" not in capsys.readouterr().out


@pytest.mark.parametrize("url", ["/login", "/login/code", "/login/reset"])
def test_another_site_cannot_use_the_login_forms(visitor, locked, login_files, url):
    response = visitor().post(url, data={"password": PASSWORD}, headers={"origin": "http://evil.example"})
    assert response.status_code == 403
    assert not (login_files / "password-reset-code.txt").exists()


def test_a_visitor_cannot_send_a_huge_form(visitor, locked):
    assert visitor().post("/login", data={"password": "x" * 100_000}).status_code == 413
    assert visitor().post("/login", content=iter([b"password=x"]),
                          headers={"content-type": "application/x-www-form-urlencoded"}).status_code == 411


def test_text_from_the_address_is_shown_as_text(visitor, locked):
    assert "<script>x" not in visitor().get('/login?next=/"><script>x').text


def test_settings_offers_what_fits(visitor):
    from backend import auth

    client = visitor()
    assert "Turn on the login" in client.get("/settings").text
    auth.set_password(PASSWORD)
    sign_in(client)
    page = client.get("/settings").text
    assert "Sign out" in page and "Turn off the login" in page and "Turn on the login" not in page
