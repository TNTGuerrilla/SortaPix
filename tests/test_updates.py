"""Finding an update, checking it, and getting it ready while the app runs."""
import hashlib
import io
import json
import subprocess
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

import launcher
from backend import releases, signatures, updates
from database import folders

KEY = Ed25519PrivateKey.generate()


class Server:
    """Stands in for GitHub: fixed answers at fixed paths. An answer longer
    than its body is a connection that breaks off."""

    def __init__(self):
        self.answers, self.asked = {}, []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.asked.append((self.path, dict(self.headers)))
                answer = outer.answers.get(self.path)
                if answer is None:
                    return self.send_error(404)
                body, length = answer if isinstance(answer, tuple) else (answer, len(answer))
                self.send_response(200)
                self.send_header("Content-Length", str(length))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = f"http://127.0.0.1:{self.http.server_address[1]}"
        threading.Thread(target=self.http.serve_forever, args=(0.01,), daemon=True).start()


def package(files, version="1.2.0", python="3.11", folder="SortaPix/", listed=None):
    """A release file as tools/build_release.py makes it."""
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        names = sorted(files) if listed is None else listed
        archive.writestr(folder + "release.json", json.dumps({"version": version, "python": python, "files": names}))
        for name, text in files.items():
            archive.writestr(folder + name, text)
    return data.getvalue()


def release(address, body, version="1.2.0", **changes):
    asset = {"name": f"sortapix-{version}.zip", "browser_download_url": f"{address}/file",
             "digest": "sha256:" + hashlib.sha256(body).hexdigest(), "size": len(body)}
    signature = {"name": f"sortapix-{version}.zip.sig", "browser_download_url": f"{address}/signature"}
    return {"tag_name": f"v{version}", "html_url": f"https://github.com/TNTGuerrilla/SortaPix/releases/tag/v{version}",
            "draft": False, "prerelease": False, "assets": [asset, signature], **changes}


@pytest.fixture
def server(monkeypatch):
    server = Server()
    monkeypatch.setenv(releases.URL_ENV, f"{server.address}/releases")
    yield server
    server.http.shutdown()


@pytest.fixture
def app(tmp_path, monkeypatch, server, login_files):
    """Version 1.1.0 in a folder of its own, started by the launcher, with the
    login on and version 1.2.0 published."""
    from backend import users

    for name, text in {"backend/api.py": "old", "backend/gone.py": "old", "requirements.txt": "torch==1\n",
                       "requirements-gpu.txt": "torch==1+cu126\n-r requirements.txt\n",
                       "data/config.json": "the user's"}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    (tmp_path / "release.json").write_text(json.dumps(
        {"version": "1.1.0", "files": ["backend/api.py", "backend/gone.py", "requirements.txt", "data/config.json"]}))
    restarts = []
    monkeypatch.setattr(updates, "APP", tmp_path)
    monkeypatch.setattr(updates, "VERSION", "1.1.0")
    monkeypatch.setattr(updates, "restart_to_install", lambda: restarts.append(1))
    monkeypatch.setattr(updates, "settings", {})
    monkeypatch.setattr(updates, "_progress", {})
    users.add("Anna", "a password")
    monkeypatch.setattr(signatures, "public_keys", lambda: [signatures.written(KEY.public_key())])
    publish(server, {"backend/api.py": "new", "requirements.txt": "torch==1\n",
                     "requirements-gpu.txt": "torch==1+cu126\n-r requirements.txt\n"})
    return type("App", (), {"folder": tmp_path, "restarts": restarts, "server": server})


def publish(server, files, body=None, key=KEY, signed_version="1.2.0", **options):
    body = package(files, **options) if body is None else body
    server.answers["/signature"] = signatures.sign(key, signed_version, hashlib.sha256(body).hexdigest()).encode()
    server.answers["/file"] = body
    server.answers["/releases"] = json.dumps([release(server.address, body)]).encode()


def ready(app):
    file = app.folder / "data/updates/ready.json"
    return json.loads(file.read_text()) if file.exists() else None


# Which release

def newest(*published, current="1.1.0"):
    found = releases.newest(list(published), current)
    return found and found.version


def test_the_highest_newer_release_is_found(server):
    some = [release(server.address, b"x", version) for version in ("1.2.0", "1.10.0", "1.9.0", "1.0.0")]
    assert newest(*some) == "1.10.0"
    assert newest(*some, current="1.10.0") is None


@pytest.mark.parametrize("changes", [
    {"draft": True}, {"prerelease": True}, {"tag_name": "nightly"}, {"tag_name": None}, {"assets": []},
    {"assets": None}, {"html_url": "https://evil.example/"},
])
def test_releases_that_cannot_be_installed_are_passed_over(server, changes):
    assert newest(release(server.address, b"x", **changes)) is None


@pytest.mark.parametrize("asset", [
    {"digest": None}, {"digest": "sha256:abc"}, {"digest": "md5:" + "0" * 64},
    {"browser_download_url": "http://github.com/x.zip"}, {"browser_download_url": "https://github.com.evil.example/x"},
    {"browser_download_url": "file:///C:/x.zip"}, {"browser_download_url": None},
])
def test_files_without_a_checksum_or_from_elsewhere_are_passed_over(server, asset):
    published = release(server.address, b"x")
    published["assets"][0].update(asset)
    assert newest(published) is None


def test_links_to_this_pc_only_count_with_a_test_server(server, monkeypatch):
    published = release(server.address, b"x")
    assert newest(published) == "1.2.0"
    monkeypatch.delenv(releases.URL_ENV)
    assert newest(published) is None


def test_a_redirect_may_not_leave_https():
    import urllib.error
    import urllib.request

    request = urllib.request.Request("https://github.com/x.zip")
    handler = releases._StayOnHttps()
    assert handler.redirect_request(request, None, 302, "", {}, "https://objects.example/x").full_url
    with pytest.raises(urllib.error.URLError):
        handler.redirect_request(request, None, 302, "", {}, "http://objects.example/x")


@pytest.mark.parametrize("answer", [b"not json", b"{}", b"[1, null, {}]", b"[" * 100_000],
                         ids=["text", "object", "wrong items", "very deep"])
def test_a_strange_answer_is_no_update(app, answer):
    app.server.answers["/releases"] = answer
    try:
        assert updates.check() is None
    except releases.UpdateError:
        pass


# Checking

def test_checking_remembers_what_it_found_and_sends_nothing_about_the_library(app):
    assert updates.available() is None
    assert updates.check().version == "1.2.0"
    assert updates.available().version == "1.2.0"
    path, headers = app.server.asked[0]
    assert path == "/releases" and headers["User-Agent"] == "SortaPix"
    assert set(headers) <= {"Host", "User-Agent", "Accept", "Accept-Encoding", "Connection"}


def test_an_update_that_was_installed_is_no_longer_offered(app, monkeypatch):
    updates.check()
    monkeypatch.setattr(updates, "VERSION", "1.2.0")
    assert updates.available() is None


def test_a_check_is_due_once_a_week_unless_turned_off(app, monkeypatch):
    assert updates.is_due()
    updates.check()
    assert not updates.is_due()
    now = time.time()
    monkeypatch.setattr(updates.time, "time", lambda: now + 7 * 24 * 3600 + 1)
    assert updates.is_due()
    updates.settings["CHECK_FOR_UPDATES"] = False
    assert not updates.is_due()


def test_a_failed_check_is_not_repeated_every_hour(app, monkeypatch):
    app.server.answers.clear()
    with pytest.raises(releases.UpdateError):
        updates.check()
    assert not updates.is_due()
    now = time.time()
    monkeypatch.setattr(updates.time, "time", lambda: now + 24 * 3600 + 1)
    assert updates.is_due()


# Preparing

def test_an_update_is_prepared_and_the_app_restarts_to_install_it(app):
    updates.prepare(updates.check())
    plan = ready(app)
    assert plan["version"] == "1.2.0" and plan["packages"] is None
    assert plan["files"] == ["backend/api.py", "release.json", "requirements-gpu.txt", "requirements.txt"]
    assert plan["remove"] == ["backend/gone.py"]
    assert (app.folder / "data/updates/new/backend/api.py").read_text() == "new"
    assert (app.folder / "backend/api.py").read_text() == "old", "nothing may change while the app runs"
    assert app.restarts == [1]


def refused(app, message):
    found = updates.check()
    with pytest.raises(releases.UpdateError, match=message):
        updates.prepare(found)
    assert ready(app) is None and app.restarts == []


def test_a_file_that_does_not_match_its_checksum_is_refused(app):
    found = json.loads(app.server.answers["/releases"])
    app.server.answers["/file"] += b"x"
    app.server.answers["/releases"] = json.dumps(found).encode()
    refused(app, "checksum")


@pytest.mark.parametrize("options", [
    {"key": Ed25519PrivateKey.generate()},
    {"signed_version": "1.0.0"},  # an old version that was signed, offered as a new one
])
def test_an_update_that_the_maker_did_not_sign_is_refused(app, options):
    publish(app.server, {"backend/api.py": "evil"}, **options)
    refused(app, "not signed by the maker of SortaPix")
    assert not (app.folder / "data/updates/new").exists()


@pytest.mark.parametrize("signature", [b"", b"not a signature", b"\xff\x00", b"A" * 88, b"A" * 5_000_000],
                         ids=["empty", "text", "bytes", "wrong", "endless"])
def test_a_strange_signature_is_refused(app, signature):
    app.server.answers["/signature"] = signature
    refused(app, "not signed by the maker of SortaPix")


def test_a_copy_without_a_key_installs_nothing(app, monkeypatch):
    monkeypatch.setattr(signatures, "public_keys", lambda: [])
    refused(app, "not signed by the maker of SortaPix")


def test_a_release_without_a_signature_is_passed_over(server):
    published = release(server.address, b"x")
    published["assets"].pop()
    assert newest(published) is None


def test_a_download_that_breaks_off_is_refused(app):
    body = app.server.answers["/file"]
    app.server.answers["/file"] = (body[:50], len(body))
    refused(app, "interrupted")


def test_a_download_that_never_ends_is_refused(app, monkeypatch):
    monkeypatch.setattr(releases, "MAX_DOWNLOAD_BYTES", 100)
    refused(app, "too large")


@pytest.mark.parametrize("name", [
    "../outside.py", "/etc/passwd", "C:/Windows/x.dll", "backend\\\\..\\\\..\\\\x.py", "backend/../../x.py", "a//b.py", "x.py.",
    "data/config.json", "DATA/Config.JSON", "data/media/metadata.db", "data/people/a.jpg", "data/auth.json",
    "data/host-browsers.json",
    "data/updates/ready.json", "media/photo.jpg", "static/thumbs/x.jpg", ".venv/x.py", ".git/config",
])
def test_an_update_may_not_touch_the_users_files_or_leave_the_folder(app, name):
    publish(app.server, {"backend/api.py": "new", "requirements.txt": "torch==1\n", name: "bad"})
    refused(app, "not allowed")


def test_a_folder_of_photos_is_protected_even_after_it_was_removed(app):
    folders.remove(folders.add(app.folder / "my photos")["id"])
    publish(app.server, {"my photos/x.jpg": "bad", "requirements.txt": "torch==1\n"})
    refused(app, "not allowed")


def test_an_old_file_list_cannot_delete_the_users_files(app):
    (app.folder / "release.json").write_text(json.dumps({"files": ["data/config.json", "../x", "backend/gone.py", 5]}))
    updates.prepare(updates.check())
    assert ready(app)["remove"] == ["backend/gone.py"]


@pytest.mark.parametrize("options, message", [
    ({"version": "1.3.0"}, "different version"), ({"python": "9.1"}, "Python 9.1"), ({"folder": "Other/"}, "not a SortaPix"),
])
def test_a_release_that_does_not_fit_is_refused(app, options, message):
    publish(app.server, {"requirements.txt": "torch==1\n"}, **options)
    refused(app, message)


def test_a_file_that_is_no_zip_is_refused(app):
    publish(app.server, {}, body=b"hello")
    refused(app, "not a SortaPix")


def test_a_zip_that_unpacks_to_far_too_much_is_refused(app, monkeypatch):
    monkeypatch.setattr(updates, "MAX_UNPACKED_BYTES", 10)
    refused(app, "too large")


# Packages

@pytest.fixture
def pip(app, monkeypatch):
    """Records what would be installed instead of installing it."""
    calls = []
    packages = app.folder / ".venv/Lib/site-packages"
    packages.mkdir(parents=True)
    monkeypatch.setattr(updates, "_environment", lambda: (app.folder / ".venv", packages))
    monkeypatch.setattr(updates, "_installed_torch", lambda: "1")

    def run(*command):
        calls.append([str(part) for part in command])
        if "venv" in calls[-1]:
            (app.folder / ".venv-update/Lib/site-packages").mkdir(parents=True)

    monkeypatch.setattr(updates, "_run", run)
    return calls


def test_the_same_packages_are_left_alone(app, pip):
    updates.prepare(updates.check())
    assert pip == []


def test_changed_packages_go_into_an_environment_beside_the_current_one(app, pip):
    publish(app.server, {"requirements.txt": "torch==2\n", "requirements-gpu.txt": "torch==1+cu126\n-r requirements.txt\n"})
    updates.prepare(updates.check())
    assert ready(app)["packages"] == {"current": str(app.folder / ".venv/Lib/site-packages"),
                                      "new": str(app.folder / ".venv-update/Lib/site-packages")}
    assert pip[0][1:3] == ["-m", "venv"]
    assert pip[1][-1] == str(app.folder / "data/updates/new/requirements.txt")


def test_the_graphics_card_version_stays_the_graphics_card_version(app, pip, monkeypatch):
    monkeypatch.setattr(updates, "_installed_torch", lambda: "1+cu126")
    publish(app.server, {"requirements.txt": "torch==2\n", "requirements-gpu.txt": "url/cu130\ntorch==2+cu130\n-r requirements.txt\n"})
    updates.prepare(updates.check())
    assert Path(pip[1][-1]).read_text() == "url/cu130\ntorch==2+cu130\n-r requirements.txt\n"


def test_a_card_that_needs_another_cuda_version_keeps_it(app, pip, monkeypatch):
    """The README tells owners of an RTX 50 card to change cu126 to cu128."""
    monkeypatch.setattr(updates, "_installed_torch", lambda: "1+cu128")
    publish(app.server, {"requirements.txt": "torch==2\n", "requirements-gpu.txt": "url/cu126\ntorch==2+cu126\n-r requirements.txt\n"})
    updates.prepare(updates.check())
    assert Path(pip[1][-1]).read_text() == "url/cu128\ntorch==2+cu128\n-r requirements.txt\n"


def test_a_change_for_the_card_only_does_not_concern_the_processor_version(app, pip):
    publish(app.server, {"requirements.txt": "torch==1\n", "requirements-gpu.txt": "torch==1+cu130\n-r requirements.txt\n"})
    updates.prepare(updates.check())
    assert pip == []


def test_packages_are_not_installed_into_a_shared_python(app, monkeypatch):
    monkeypatch.setattr(updates, "_environment", lambda: None)
    publish(app.server, {"requirements.txt": "torch==2\n"})
    refused(app, "virtual environment")


def test_a_full_disk_is_noticed_beforehand(app, pip, monkeypatch):
    (app.folder / ".venv/Lib/site-packages/big").write_bytes(b"x" * 1000)
    monkeypatch.setattr(updates.shutil, "disk_usage", lambda path: type("Usage", (), {"free": 1500}))
    publish(app.server, {"requirements.txt": "torch==2\n"})
    refused(app, "free space")
    assert pip == []


def test_a_failing_pip_names_the_reason(tmp_path, monkeypatch):
    import sys

    monkeypatch.setattr(updates, "APP", tmp_path)
    (tmp_path / "data/updates").mkdir(parents=True)
    with pytest.raises(releases.UpdateError, match="no such package"):
        updates._run(sys.executable, "-c", "print('ERROR: no such package'); print('notice'); raise SystemExit(1)")


def test_installing_packages_ends_with_the_server(tmp_path, monkeypatch):
    """It would hold on to files that the next try has to replace."""
    monkeypatch.setattr(updates, "APP", tmp_path)
    monkeypatch.setattr(updates, "_stopped", False)
    monkeypatch.setattr(updates, "_command", None)
    (tmp_path / "data/updates").mkdir(parents=True)
    failed = []

    def install():
        try:
            updates._run(sys.executable, "-c", "import time; time.sleep(60)")
        except releases.UpdateError as error:
            failed.append(error)

    thread = threading.Thread(target=install)
    thread.start()
    for _ in range(1000):
        if updates._command is not None:
            break
        time.sleep(0.01)
    updates.stop_preparing()
    thread.join(10)
    assert failed and updates._command.poll() is not None
    with pytest.raises(releases.UpdateError, match="stopped"):
        updates._run(sys.executable, "-c", "")


def test_the_icon_knows_while_an_update_is_prepared(app, monkeypatch, capsys):
    release = updates.check()
    monkeypatch.setattr(updates, "prepare", lambda release: 1 / 0)
    updates._install(release)
    assert launcher.PREPARING not in capsys.readouterr().out, "there is no icon"
    monkeypatch.setattr(launcher, "with_icon", True)
    updates._install(release)
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == launcher.PREPARING and lines[-1] == launcher.NOT_PREPARING
    assert json.loads(lines[-2].removeprefix(launcher.PROGRESS)) == {"version": "1.2.0", "failed": "division by zero"}


def test_each_step_of_preparing_gets_further(app, pip, monkeypatch, capsys):
    monkeypatch.setattr(launcher, "with_icon", True)
    updates.prepare(updates.check())
    steps = [json.loads(line.removeprefix(launcher.PROGRESS)) for line in capsys.readouterr().out.splitlines()
             if line.startswith(launcher.PROGRESS)]
    parts = [step["part"] for step in steps]
    assert parts == sorted(parts) and len(set(parts)) > 3
    assert all(step["part"] < step["until"] <= 100 and step["text"] for step in steps)
    assert updates._progress["part"] == parts[-1]


def test_leftovers_are_deleted_at_the_next_start(app, pip):
    updates_folder = app.folder / "data/updates"
    for name in ("new/x.py", "backup/files/x.py"):
        (updates_folder / name).parent.mkdir(parents=True)
        (updates_folder / name).write_text("x")
    (updates_folder / "ready.json").write_text("{}")
    (app.folder / ".venv-update").mkdir()
    updates.clean_up()
    assert sorted(path.name for path in updates_folder.iterdir()) == ["backup"]
    assert not (app.folder / ".venv-update").exists() and (app.folder / ".venv").exists()


# Building a release

def test_a_built_release_can_be_installed_and_holds_nothing_of_the_user(app):
    import subprocess

    from tools import build_release

    repo = app.folder / "repo"
    for name, text in {"config.py": 'VERSION = "1.2.0"\n', "backend/api.py": "a\nb\n", "data/config.json": "mine",
                       "data/tag_thresholds.json": "{}", "tests/test_x.py": "",
                       "requirements.txt": "torch==1\n", "requirements-gpu.txt": "torch==1+cu126\n-r requirements.txt\n",
                       "untracked.txt": "private"}.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_bytes(text.encode())
    run = lambda *arguments: subprocess.run(["git", "-C", str(repo), *arguments], check=True, capture_output=True)
    run("init")
    run("add", "config.py", "backend", "data", "tests", "requirements.txt", "requirements-gpu.txt")
    run("-c", "user.name=x", "-c", "user.email=x@example.com", "-c", "commit.gpgsign=false", "commit", "-m", "x")
    file = build_release.build(app.folder / "out", repo=repo)
    assert file.name == "sortapix-1.2.0.zip"
    publish(app.server, {}, body=file.read_bytes())
    updates.prepare(updates.check())
    assert ready(app)["files"] == ["backend/api.py", "config.py", "data/tag_thresholds.json", "release.json",
                                   "requirements-gpu.txt", "requirements.txt"]
    assert (app.folder / "data/updates/new/backend/api.py").read_bytes() == b"a\nb\n"
    with zipfile.ZipFile(file) as archive:
        inside = {name.removeprefix("SortaPix/") for name in archive.namelist() if not name.endswith("/")}
    assert inside == set(ready(app)["files"])


# The page

@pytest.fixture
def client(app):
    from backend import auth, host_link, users

    website = FastAPI()
    website.include_router(updates.router)
    website.include_router(host_link.router)
    website.add_middleware(auth.LoginRequired)
    client = TestClient(website)
    client.cookies.set(auth.COOKIE, users.start_session(users.everyone()[0].id, True)[0])
    return client


def wait_until_idle(client):
    for _ in range(200):
        status = client.get("/updates/status").json()
        if not status["working"]:
            return status
        time.sleep(0.02)
    raise AssertionError("still working")


def test_the_button_checks_and_installs(client, app):
    status = client.post("/updates/check").json()
    assert status["version"] == "1.1.0" and status["available"]["version"] == "1.2.0"
    assert status["available"]["page"].startswith("https://github.com/") and status["obstacle"] is None
    assert client.post("/updates/install").status_code == 200
    for _ in range(200):
        if app.restarts:
            break
        time.sleep(0.02)
    assert app.restarts == [1]
    assert client.get("/updates/status").json()["working"], "it is restarting, so the button must stay away"


def test_a_failure_is_shown_and_can_be_tried_again(client, app):
    client.post("/updates/check")
    good, app.server.answers["/file"] = app.server.answers["/file"], b"broken"
    client.post("/updates/install")
    assert "checksum" in wait_until_idle(client)["error"]
    app.server.answers["/file"] = good
    client.post("/updates/install")
    for _ in range(200):
        if app.restarts:
            break
        time.sleep(0.02)
    assert app.restarts == [1]


def test_a_failed_check_is_shown(client, app):
    app.server.answers.clear()
    assert "Could not reach" in client.post("/updates/check").json()["error"]


@pytest.mark.parametrize("obstacle, message", [("login", "login"), ("git", "git pull"), ("launcher", "main_web.py")])
def test_what_stands_in_the_way_is_explained_and_enforced(client, app, monkeypatch, obstacle, message):
    from backend import users

    client.post("/updates/check")
    if obstacle == "login":
        users.turn(False)
    elif obstacle == "git":
        (app.folder / ".git").mkdir()
    else:
        monkeypatch.setattr(updates, "restart_to_install", None)
    assert message in client.get("/updates/status").json()["obstacle"]
    assert client.post("/updates/install").status_code == 403
    assert ready(app) is None


def test_without_a_login_only_this_computer_installs_updates(client, app):
    from backend import host_link, users

    users.turn(False)
    client.post("/updates/check")
    client.get(host_link.create("guests"), follow_redirects=False)
    assert client.post("/updates/install").status_code == 403 and ready(app) is None
    client.get(host_link.create(), follow_redirects=False)
    assert client.get("/updates/status").json()["obstacle"] is None
    assert client.post("/updates/install").status_code == 200
    for _ in range(200):
        if app.restarts:
            break
        time.sleep(0.02)
    assert app.restarts == [1]


def test_the_icon_installs_an_update_without_a_login(app):
    """Whoever can press it is at the computer that runs SortaPix."""
    from backend import users

    users.turn(False)
    updates.check()
    updates.begin()
    for _ in range(200):
        if app.restarts:
            break
        time.sleep(0.02)
    assert app.restarts == [1]


def test_the_icon_installs_nothing_over_a_copy_from_git(app):
    (app.folder / ".git").mkdir()
    updates.check()
    updates.begin()
    assert ready(app) is None and not updates._progress.get("working")


def test_visitors_who_are_not_signed_in_see_and_start_nothing(client):
    client.cookies.clear()
    assert client.get("/updates/status").status_code == 401
    for path in ("/updates/check", "/updates/install", "/updates/automatic"):
        assert client.post(path).status_code == 401


def test_the_weekly_check_can_be_turned_off(client, monkeypatch):
    saved = []
    monkeypatch.setattr(updates, "save_settings", saved.append)
    client.post("/updates/automatic", data={"on": "no"})
    client.post("/updates/automatic", data={"on": "yes"})
    assert [new["CHECK_FOR_UPDATES"] for new in saved] == [False, True]


def test_the_result_of_the_last_update_is_shown_while_it_matters(client, app, monkeypatch):
    client.post("/updates/check")
    file = app.folder / "data/updates/result.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps({"ok": False, "version": "1.2.0", "message": "It was put back."}))
    assert client.get("/updates/status").json()["result"] == {"ok": False, "message": "It was put back."}
    file.write_text(json.dumps({"ok": True, "version": "1.2.0", "message": "Updated."}))
    monkeypatch.setattr(updates, "VERSION", "1.2.0")
    assert client.get("/updates/status").json()["result"]["ok"]
    monkeypatch.setattr(updates, "VERSION", "1.3.0")
    assert client.get("/updates/status").json()["result"] is None


def test_an_update_may_bring_every_file_of_sortapix():
    """One that it may not makes it refuse the whole release."""
    names = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=Path(__file__).parent.parent,
                           capture_output=True, text=True, check=True).stdout.splitlines()
    shipped = [name for name in names if name != "data/config.json"]
    assert "backend/towns.npz" in shipped
    assert [name for name in shipped if not updates._is_program_file(name, set())] == []
