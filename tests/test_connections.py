"""Folders on a drive or another computer that comes and goes."""
import asyncio
import os
import threading
import time
import types

import pytest

from backend import scanner
from backend import survey as surveying
from database import db, folders, photos


@pytest.fixture
def folder(photo_library):
    [listed] = folders.listed()
    return listed


@pytest.fixture
def client(photo_library):
    from fastapi.testclient import TestClient

    import backend.api as api

    return TestClient(api.app)


@pytest.fixture
def scans(monkeypatch):
    asked = []
    monkeypatch.setattr(scanner, "request_scan", lambda folder_id=None, start=None: asked.append(folder_id))
    monkeypatch.setattr(scanner, "_checks", {})
    return asked


def unplug(library):
    library.folder.rename(library.root / "unplugged")


def plug_in(library):
    (library.root / "unplugged").rename(library.folder)


def watch(until, seconds=5):
    """Watch the folders, looking every few milliseconds, until something is true."""
    async def run():
        watching = asyncio.create_task(scanner.watch_folders(interval_sec=0.02))
        end = time.monotonic() + seconds
        while not until() and time.monotonic() < end:
            await asyncio.sleep(0.01)
        watching.cancel()
        assert until(), "it did not happen"

    asyncio.run(run())


def state():
    return folders.listed()[0].state


# Watching

def test_a_folder_that_goes_and_comes_back_is_noticed_and_scanned(photo_library, folder, scans):
    photo_library.add("a.jpg")
    unplug(photo_library)
    watch(lambda: state() == "away")
    assert scans == []
    plug_in(photo_library)
    watch(lambda: scans)
    assert state() == "ready" and scans == [folder.id]


def test_an_interrupted_delete_is_finished_without_waiting_for_a_scan(photo_library, folder, scans, monkeypatch):
    from backend import trash

    ids = [photo_library.add(f"{name}.jpg") for name in "ab"]
    with monkeypatch.context() as patch:
        patch.setattr(trash, "_settle", lambda *_args: 1 / 0)
        for media_id in ids:
            with pytest.raises(ZeroDivisionError):
                trash.delete(media_id)
    watch(lambda: trash.listed(9)[1] == 2)

    # Also later, once a drive is back.
    def interrupt(after=[]):
        if not after:
            after.append(1)
            with monkeypatch.context() as patch:
                patch.setattr(trash, "_settle", lambda *_args: 1 / 0)
                with pytest.raises(ZeroDivisionError):
                    trash.restore(ids[0])
        return trash.listed(9)[1] == 1 and photos.is_shown(ids[0])
    watch(interrupt)
    assert scans == []


def test_a_folder_that_stays_connected_is_not_scanned_each_time(photo_library, folder, scans, monkeypatch):
    photo_library.add("a.jpg")
    looks = []
    look = surveying.look
    monkeypatch.setattr(scanner, "look", lambda folder: looks.append(1) or look(folder))
    watch(lambda: len(looks) > 3)
    assert scans == [] and state() == "ready"


def test_a_drive_that_is_not_mounted_is_not_taken_for_an_empty_one(photo_library, folder, scans):
    photo_library.add("a.jpg")
    (photo_library.folder / "a.jpg").rename(photo_library.root / "a.jpg")
    watch(lambda: state() == "empty")
    (photo_library.folder / "notes.txt").write_text("something, but none of the photos")
    assert surveying.look(folders.listed()[0]) == "empty"
    (photo_library.root / "a.jpg").rename(photo_library.folder / "a.jpg")
    watch(lambda: scans)
    assert state() == "ready"


def test_a_check_that_hangs_does_not_delay_another_folder(photo_library, folder, scans, monkeypatch):
    (photo_library.root / "second").mkdir()
    second = folders.add(photo_library.root / "second")["id"]
    folders.set_state(second, folders.AWAY)
    release, started = threading.Event(), []
    look = surveying.look

    def slow(folder):
        if folder.id == second:
            return look(folder)
        started.append(folder.id)
        release.wait(10)
        return look(folder)

    monkeypatch.setattr(scanner, "look", slow)
    try:
        watch(lambda: scans == [second])
        assert started == [folder.id], "another check was started while one hangs"
    finally:
        release.set()


def test_a_folder_that_does_not_answer_is_not_connected(photo_library, folder, scans, monkeypatch):
    """Each page would wait for it as long as the check does."""
    release = threading.Event()
    monkeypatch.setattr(scanner, "PATIENCE_SEC", 0.05)
    monkeypatch.setattr(scanner, "look", lambda folder: release.wait(10) and "ready")
    try:
        watch(lambda: state() == "away")
    finally:
        release.set()


def test_an_analysis_stops_when_the_folder_goes(photo_library, folder, monkeypatch, capsys):
    from analyzer.registry import models

    paths = [str(photo_library.write(f"{number}.jpg")) for number in range(5)]
    tried = []

    def process_files(paths):
        for path in paths:
            tried.append(path)
            if len(tried) == 2:
                unplug(photo_library)
            yield (path, {"media_id": 1}, None) if len(tried) < 2 else (path, {}, OSError("the drive is gone"))

    monkeypatch.setattr(models, "failure", lambda name: None)
    monkeypatch.setattr(scanner, "_analyze_files", process_files)

    async def announce(media_id):
        pass

    assert asyncio.run(scanner._analyze_folder(folder.id, folder.path, iter(paths), announce))
    assert len(tried) == 2 and state() == "away"
    assert "not connected" in capsys.readouterr().out


# An empty folder

def test_an_empty_folder_can_be_accepted(photo_library, folder):
    media_id = photo_library.add("a.jpg")
    (photo_library.folder / "a.jpg").unlink()
    surveying.survey(folder)
    assert state() == "empty" and media_id not in photos.not_shown()
    folders.accept_empty(folder.id)
    assert state() == "ready" and media_id in photos.not_shown()
    assert surveying.survey(folder).state == state() == "ready"


@pytest.mark.parametrize("now", ["ready", "away"])
def test_only_an_empty_folder_can_be_accepted_as_empty(photo_library, folder, now):
    """The page that offered it may be an hour old."""
    media_id = photo_library.add("a.jpg")
    folders.set_state(folder.id, now)
    folders.accept_empty(folder.id)
    assert state() == now and media_id not in photos.not_shown()


# Pages

def text(library):
    return f"This photo's folder is not connected: {library.folder}"


@pytest.fixture
def away(photo_library, folder, client, monkeypatch):
    """Two photos of a folder that is not connected, where looking at the disk
    is an error. Only the first has a preview."""
    ids = [photo_library.add("a.jpg"), photo_library.add("b.jpg")]
    db.set_object_tag(ids[0], "our farm", "add")
    assert client.get(f"/image_thumb?id={ids[0]}").status_code == 200
    unplug(photo_library)
    folders.set_state(folder.id, folders.AWAY)
    real = os.stat

    def stat(path, *args, **kwargs):
        if isinstance(path, (str, os.PathLike)) and str(path).startswith(str(photo_library.folder)):
            pytest.fail(f"looked for {path}")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    monkeypatch.setattr(os.path, "exists", lambda path: _exists(stat, path))
    return ids


def _exists(stat, path):
    try:
        stat(path)
    except (OSError, ValueError):
        return False
    return True


def test_the_preview_is_still_shown(client, away):
    response = client.get(f"/image_thumb?id={away[0]}")
    assert response.status_code == 200 and response.headers["content-type"] == "image/jpeg"


@pytest.mark.parametrize("address", ["/media_proxy?id={}", "/download/{}", "/image_thumb?id={}"])
def test_what_needs_the_file_says_why_there_is_none(client, away, photo_library, address):
    response = client.get(address.format(away[1]))
    assert response.status_code == 404
    assert response.json()["detail"] == text(photo_library)


def test_the_details_are_still_shown(client, away, photo_library):
    about = client.get(f"/metadata/{away[0]}").json()
    assert about["tags"]["objects"] == ["our farm"]
    assert about["unavailable"] == text(photo_library)


def test_a_connected_photo_has_no_such_text(client, photo_library):
    assert "unavailable" not in client.get(f"/metadata/{photo_library.add('a.jpg')}").json()


def test_a_folder_that_has_just_gone_is_noticed_by_a_page(client, photo_library, folder):
    media_id = photo_library.add("a.jpg")
    unplug(photo_library)
    response = client.get(f"/media_proxy?id={media_id}")
    assert response.json()["detail"] == text(photo_library) and state() == "away"


def test_a_photo_that_is_gone_from_a_connected_folder_does_not_blame_the_folder(client, photo_library, folder):
    media_id = photo_library.add("a.jpg")
    (photo_library.folder / "a.jpg").unlink()
    response = client.get(f"/media_proxy?id={media_id}")
    assert response.status_code == 404 and "not connected" not in response.json()["detail"]
    assert state() == "ready"


@pytest.fixture
def silent(photo_library, folder, monkeypatch):
    """A drive that does not answer, before a check has noticed it. Whoever
    asks for a file on it waits. Returns the number of a photo there."""
    media_id = db.insert_metadata(photo_library.write("a.jpg"), {"objects": {"our farm": 0.9}})
    answer, stat = threading.Event(), os.stat

    def slow(path, *args, **kwargs):
        if isinstance(path, (str, os.PathLike)) and folders.key(os.fspath(path)).startswith(folders.key(folder.path)):
            answer.wait(4)
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", slow)
    monkeypatch.setattr(os.path, "exists", lambda path: _exists(slow, path))
    monkeypatch.setattr(scanner, "PATIENCE_SEC", 0.3)
    yield media_id
    answer.set()


def test_the_details_do_not_wait_for_the_drive(client, silent, monkeypatch):
    monkeypatch.setattr(scanner, "PATIENCE_SEC", 20)
    started = time.monotonic()
    about = client.get(f"/metadata/{silent}").json()
    assert time.monotonic() - started < 3
    assert about["filename"] == "a.jpg" and about["tags"]["objects"] == ["our farm"] and "unavailable" not in about


@pytest.mark.parametrize("address", ["/media_proxy?id={}", "/download/{}", "/file_details/{}"])
def test_nobody_waits_long_for_a_drive_that_does_not_answer(client, silent, photo_library, address):
    started = time.monotonic()
    response = client.get(address.format(silent))
    assert time.monotonic() - started < 3
    assert (response.status_code, response.json()["detail"]) == (404, text(photo_library))
    # The next one is told at once.
    assert state() == "away"


def test_a_person_is_described_and_exported_from_what_is_connected(client, photo_library, folder, away):
    for media_id in away:
        db.add_manual_face(media_id, "Anna", [1, 1, 20, 20])
    about = client.get("/person_details/Anna").json()
    assert about["total"] == 2 and about["min_size"] > 0
    response = client.get("/export_person/Anna")
    assert response.status_code == 404 and "not connected" in response.json()["error"]


# Network folders

MOUNTS = """\
/dev/sda2 / ext4 rw 0 0
nas:/photos /mnt/nas nfs4 rw 0 0
//nas/photos /mnt/our\\040photos cifs rw 0 0
/dev/sdb1 /mnt/nas/usb ext4 rw 0 0
me@pi:/ /home/me/pi fuse.sshfs rw 0 0
"""


@pytest.mark.parametrize("path, expected", [
    ("/mnt/nas", True), ("/mnt/nas/trip", True), ("/mnt/our photos/trip", True), ("/home/me/pi/a", True),
    ("/mnt/nas/usb/a", False), ("/mnt/nasty", False), ("/home/me", False)])
def test_network_folders_are_recognized_on_linux(path, expected):
    assert folders.mounted_over_network(path, MOUNTS) is expected


@pytest.mark.skipif(os.name != "nt", reason="Windows addresses")
def test_network_folders_are_recognized_on_windows(monkeypatch):
    import ctypes

    kinds = {"D:\\": 3, "Z:\\": 4}
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(
        kernel32=types.SimpleNamespace(GetDriveTypeW=lambda root: kinds[root])))
    assert folders.on_network(r"\\nas\photos\trip")
    assert folders.on_network(r"Z:\trip")
    assert not folders.on_network("D:\\")
