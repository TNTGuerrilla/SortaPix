"""Everything a user can do, on one library: the photos themselves stay as
they are. With the real analyzer."""
import contextlib
import json
import os
import shutil
import stat
import subprocess
import time

import cv2
import numpy as np
import pytest

import launcher
from backend import erase, host_link, scanner
from database import db, folders

pytestmark = pytest.mark.slow
LOCK = "*S-1-1-0:(OI)(CI)(WD,AD,WEA,WA,DE,DC)"  # everyone: no writing, changing or deleting


@contextlib.contextmanager
def read_only(folder):
    """A folder that nobody can write to, like a NAS with only read access."""
    everything = [folder, *folder.rglob("*")]
    if os.name == "nt":
        subprocess.run(["icacls", str(folder), "/deny", LOCK, "/T"], check=True, capture_output=True)
    else:
        for path in everything:
            path.chmod(stat.S_IMODE(path.stat().st_mode) & ~0o222)
    try:
        try:
            (folder / "test").write_bytes(b"x")
        except OSError:
            pass
        else:
            pytest.skip("this account may write everywhere")
        yield
    finally:
        if os.name == "nt":
            subprocess.run(["icacls", str(folder), "/remove:d", "*S-1-1-0", "/T"], check=True, capture_output=True)
        else:
            for path in everything:
                path.chmod(stat.S_IMODE(path.stat().st_mode) | 0o200)


@contextlib.contextmanager
def as_it_is(folder):
    yield


@pytest.fixture
def app(categorize, photo_library, monkeypatch):
    import backend.api as api
    import backend.embedding_indexer as embedding_indexer
    from analyzer.identities import IdentityRegistry

    async def idle():
        import asyncio
        await asyncio.Event().wait()

    known = IdentityRegistry()  # the one that the app has is shared with other tests
    monkeypatch.setattr("analyzer.identities.registry", known)
    monkeypatch.setattr(categorize, "identity_registry", known)
    monkeypatch.setattr(api, "PEOPLE_DIR", str(photo_library.root / "people"))
    monkeypatch.setattr(embedding_indexer, "run_indexer", idle)
    monkeypatch.setattr(launcher, "ROOT", photo_library.root / "program")
    return api.app


@contextlib.contextmanager
def started(app):
    """SortaPix from its start to its end, in a browser on its computer."""
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        client.get(host_link.create())
        yield client


def done(response):
    assert response.status_code == 200, (response.request.url, response.text)
    return response


def scanned(client):
    until = time.monotonic() + 120
    while any(folder["scanning"] for folder in client.get("/api/folders").json()["folders"]) \
            or scanner._worker is not None and not scanner._worker.done():
        assert time.monotonic() < until
        time.sleep(0.05)


def tiles(client):
    return {tile["name"]: tile["id"] for group in client.get("/search_lazy").json() for tile in group["tiles"]}


@pytest.mark.parametrize("protected", [as_it_is, read_only])
def test_nothing_a_user_does_changes_a_photo(app, photo_library, untouched, protected):
    for name in ("a.jpg", "b.jpg", "c.jpg", "trip/d.jpg", "private/e.jpg"):
        photo_library.write(name)
    old, new = photo_library.folder, photo_library.root / "new place"
    shutil.copytree(old, new)
    (new / "a.jpg").rename(new / "renamed.jpg")
    noise = np.random.default_rng(1).integers(0, 255, (60, 60, 3), dtype=np.uint8)
    picture = cv2.imencode(".jpg", noise)[1].tobytes()
    [folder] = folders.listed()

    def post(address, body=None):
        return done(client.post(address, json=body or {}))

    with untouched(old), untouched(new), protected(old), protected(new), started(app) as client:
        post("/scan")
        scanned(client)
        ids = {os.path.relpath(path, old).replace(os.sep, "/"): media_id for media_id, path in _paths()}
        assert set(ids) == {"a.jpg", "b.jpg", "c.jpg", "trip/d.jpg", "private/e.jpg"}
        a, b, c = ids["a.jpg"], ids["b.jpg"], ids["c.jpg"]

        post("/api/folders/choose", {"path": str(old / "private"), "included": False})
        post("/api/folders/choose", {"path": str(old / "private"), "included": True})
        post("/hide", {"ids": [a, b]})
        post("/restore", {"ids": [a]})
        post("/rename_file", {"id": a, "new_name": "Another name"})
        post("/tags", {"media_id": a, "tag": "tractor", "action": "add"})
        post("/api/stacks", {"ids": [a, c]})
        post("/api/stacks/unstack", {"media_id": a})
        client.post("/manual_add_face", json={"media_id": a, "name": "Anna", "box": [5, 5, 35, 35]})
        post("/correct_face_instance", {"media_id": a, "old_name": "Anna", "new_name": "Berta", "box": [5, 5, 35, 35]})
        done(client.post("/rename_person", data={"original": "Berta", "new_name": "Carla"}))
        for kind, target in (("person", "Carla"), ("album", "Trip")):
            post("/add_to_album", {"media_id": a, "album": "Trip"})
            done(client.post("/api/save_avatar", files={"file": ("x.jpg", picture, "image/jpeg")},
                             data={"type": kind, "target": target, "original_id": a}))
        for address in (f"/image_thumb?id={a}", f"/media_proxy?id={a}", f"/download/{a}", f"/metadata/{a}",
                        f"/file_details/{a}", "/people",
                        "/albums", "/person_picture/Carla", "/export_person/Carla", "/hidden", "/map_data"):
            done(client.get(address))
        done(client.post("/upload", files={"file": ("up.jpg", picture, "image/jpeg")}))
        scanned(client)

        post(f"/api/folders/{folder.id}/compare", {"address": str(new)})
        while (progress := client.get(f"/api/folders/{folder.id}/compare").json())["working"]:
            time.sleep(0.02)
        assert (progress["recognized"], progress["not_found"], progress["error"]) == (5, 0, None)
        post(f"/api/folders/{folder.id}/move")
        scanned(client)
        assert photo_library.row(a)["Path"] == str(new / "renamed.jpg") and "Another name.jpg" in tiles(client)

        post(f"/api/folders/{folder.id}/remove")
        chosen, _lines = erase._find()
        assert len(chosen) == 5
        erase.erase(chosen)
        assert [os.path.basename(path) for _id, path in _paths()] == ["up.jpg"]


def _paths():
    conn = db._connect()
    try:
        return conn.execute("SELECT ID, Path FROM Media").fetchall()
    finally:
        conn.close()


def test_two_folders_with_the_same_names(app, photo_library):
    other = photo_library.root / "other"
    other.mkdir()
    photo_library.write("holiday.jpg", color=(255, 0, 0)).rename(other / "holiday.jpg")
    photo_library.write("holiday.jpg", color=(0, 0, 255))
    with started(app) as client:
        done(client.post("/api/folders", json={"address": str(other)}))
        done(client.post("/scan"))
        scanned(client)
        ids = {path: media_id for media_id, path in _paths()}
        assert set(ids) == {str(other / "holiday.jpg"), str(photo_library.folder / "holiday.jpg")}
        shown = [tile for group in client.get("/search_lazy").json() for tile in group["tiles"]]
        assert len(shown) + sum(len(tile["stack"]) for tile in shown) == 2
        for path, media_id in ids.items():
            assert done(client.get(f"/download/{media_id}")).content == open(path, "rb").read()
            assert client.get(f"/metadata/{media_id}").json()["address"] == path
        assert len({client.get(f"/image_thumb?id={media_id}").content for media_id in ids.values()}) == 2
        done(client.post("/tags", json={"media_id": ids[str(other / "holiday.jpg")], "tag": "blue thing", "action": "add"}))
        tagged = {path: "blue thing" in json.dumps(client.get(f"/metadata/{media_id}").json())
                  for path, media_id in ids.items()}
        assert tagged == {str(other / "holiday.jpg"): True, str(photo_library.folder / "holiday.jpg"): False}


def test_a_restart_forgets_nothing_and_analyzes_nothing_again(app, photo_library, monkeypatch):
    for name in ("a.jpg", "trip/b.jpg"):
        photo_library.write(name)
    with started(app) as client:
        done(client.post("/scan"))
        scanned(client)
        ids = {os.path.basename(path): media_id for media_id, path in _paths()}
        done(client.post("/rename_file", json={"id": ids["a.jpg"], "new_name": "First"}))
        done(client.post("/hide", json={"ids": [ids["b.jpg"]]}))
        before = tiles(client)

    analyzed = []
    monkeypatch.setattr(scanner, "_analyze_files", lambda paths: analyzed.extend(paths) or iter(()))
    with started(app) as client:
        assert tiles(client) == before == {"First.jpg": ids["a.jpg"]}
        done(client.post("/scan"))
        scanned(client)
        assert tiles(client) == before and "b.jpg" in client.get("/hidden").text
    assert analyzed == []
