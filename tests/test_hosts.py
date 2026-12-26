"""Another site can point its own name at this computer (DNS rebinding), and
its pages then look like SortaPix's own. Only the name in the Host header
gives them away."""
import json

import pytest

pytestmark = pytest.mark.slow

ALWAYS_KNOWN = [
    "localhost", "localhost:8000", "LOCALHOST:8000", "localhost.", "127.0.0.1:8000", "[::1]:8000",
    # Home networks, and what Tailscale, Hamachi and ZeroTier hand out.
    "192.168.1.20:8000", "10.0.0.5", "172.16.4.4:8000", "100.101.102.103:8000", "25.10.20.30:8000",
    "[fd7a:115c:a1e0::1]:8000", "[2001:db8::5]:8000", "203.0.113.9:8000",
    "my-pc:8000", "my_pc", "My-PC.local:8000", "my-pc.lan", "my-pc.home", "my-pc.home.arpa",
    "nas.internal", "my-pc.localdomain", "sortapix.localhost", "my-pc.tail1234.ts.net",
]
UNKNOWN = [
    "evil.example", "evil.example:8000", "evil.example.", "photos.example.com", "localhost.evil.example",
    "192.168.1.20.evil.example", "127.0.0.1.nip.io", "my-pc.local.evil.example", "evillocal.example",
    "notts.net", "ts.net.evil.example", "", ":8000", "[::1", "a..b",
]


@pytest.fixture
def client(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    import backend.api as api
    import config

    saved = dict(config.settings)
    monkeypatch.setattr(config, "CONFIG_FILE", str(tmp_path / "config.json"))
    config.settings["ALLOWED_HOSTS"] = []
    yield TestClient(api.app, follow_redirects=False)
    config.settings.clear()
    config.settings.update(saved)


def allow(*names):
    import config

    config.settings["ALLOWED_HOSTS"] = list(names)


def get(client, host, url="/static/theme.js"):
    return client.get(url, headers={"host": host})


def listen(client, host):
    """Whether a page opened under this name can listen for new photos."""
    from starlette.websockets import WebSocketDisconnect

    try:
        with client.websocket_connect("/ws/updates", headers={"host": host, "origin": f"http://{host}"}):
            return True
    except WebSocketDisconnect:
        return False


@pytest.mark.parametrize("host", ALWAYS_KNOWN)
def test_addresses_only_this_network_can_give_out_work_without_setup(client, host):
    assert get(client, host).status_code == 200
    assert listen(client, host)


@pytest.mark.parametrize("host", UNKNOWN)
def test_a_name_that_could_belong_to_another_site_is_refused(client, host):
    assert get(client, host).status_code == 403
    assert not listen(client, host)


@pytest.mark.parametrize("method, url", [("GET", "/"), ("GET", "/static/style.css"), ("GET", "/person_picture/a"),
                                         ("POST", "/scan"), ("DELETE", "/delete/a.jpg"), ("GET", "/no-such-page")])
def test_the_whole_app_is_covered(client, method, url):
    """The page's own requests look same-origin, so nothing else stops them."""
    response = client.request(method, url, headers={
        "host": "evil.example:8000", "origin": "http://evil.example:8000", "sec-fetch-site": "same-origin"})
    assert response.status_code == 403


def test_the_refusal_says_how_to_allow_the_name(client):
    page = get(client, "photos.example.com").text
    assert "photos.example.com" in page
    assert "http://localhost:" in page and "/settings" in page
    assert "<script" not in get(client, "<script>.example.com").text


@pytest.mark.parametrize("saved", [["photos.example.com"], "photos.example.com", ["https://Photos.Example.com/"],
                                   ["other.example", "photos.example.com:443"]])
def test_an_added_name_works_and_only_that_name(client, saved):
    import config

    config.settings["ALLOWED_HOSTS"] = saved
    assert get(client, "photos.example.com").status_code == 200
    assert listen(client, "photos.example.com")
    assert get(client, "www.photos.example.com").status_code == 403
    assert get(client, "evil.example").status_code == 403


def test_a_name_with_other_letters_matches_what_browsers_send(client):
    allow("fotos.münchen.example")
    assert get(client, "fotos.xn--mnchen-3ya.example").status_code == 200


def test_a_star_accepts_every_name(client):
    allow("*")
    assert get(client, "anything.example").status_code == 200


@pytest.mark.parametrize("broken", [None, 5, "", [], [None, 5, "", "http://["]])
def test_a_broken_setting_allows_nothing_and_breaks_nothing(client, broken):
    import config

    config.settings["ALLOWED_HOSTS"] = broken
    assert get(client, "localhost").status_code == 200
    assert get(client, "evil.example").status_code == 403


def save(client, **extra):
    return client.post("/settings", data={"upload_dir": "u", "media_dir": "m", "thumb_dir": "t",
                                          "scan_dir": "s", **extra})


def test_the_settings_page_adds_and_removes_names_at_once(client):
    import config

    assert save(client, allowed_hosts=" https://photos.example.com/ , Album.example, ,").status_code == 303
    assert json.load(open(config.CONFIG_FILE))["ALLOWED_HOSTS"] == ["photos.example.com", "album.example"]
    assert get(client, "photos.example.com").status_code == 200
    assert "photos.example.com, album.example" in client.get("/settings").text

    assert save(client, allowed_hosts="").status_code == 303
    assert get(client, "photos.example.com").status_code == 403
