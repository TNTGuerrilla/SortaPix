"""Pointing a folder at the place it has moved to."""
import os
import shutil
import time

import pytest

from backend import host_link, relocate
from backend import folders as page
from database import db, folders, photos


@pytest.fixture(autouse=True)
def nothing_compared(monkeypatch):
    monkeypatch.setattr(relocate, "_comparisons", {})


@pytest.fixture
def folder(photo_library):
    return folders.listed()[0]


@pytest.fixture
def new_place(photo_library):
    return photo_library.root / "new drive"


@pytest.fixture
def scans(monkeypatch):
    asked = []
    monkeypatch.setattr(page.scanner, "request_scan", lambda folder_id=None, start=None: asked.append((folder_id, start)))
    return asked


@pytest.fixture
def client(photo_library, scans):
    from fastapi.testclient import TestClient

    import backend.api as api

    here = TestClient(api.app)
    here.get(host_link.create())
    return here


def compared(folder_id, address):
    """What the comparison says once it is done."""
    relocate.start(folder_id, str(address))
    until = time.monotonic() + 20
    while relocate.progress(folder_id)["working"]:
        assert time.monotonic() < until
        time.sleep(0.01)
    return relocate.progress(folder_id)


def figures(progress):
    assert progress["error"] is None, progress["error"]
    return progress["recognized"], progress["not_found"], progress["new"]


def everything():
    """Every row that a move may touch."""
    conn = db._connect()
    try:
        return {table: conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in ("Media", "Folder", "FolderChoice", "HiddenMedia", "MediaXREFObject")}
    finally:
        conn.close()


def test_a_new_drive_letter_keeps_everything(photo_library, folder, new_place, monkeypatch):
    ids = [photo_library.add(name) for name in ("a.jpg", "sub/b.jpg", "sub/deeper/c.jpg")]
    db.set_object_tag(ids[0], "tractor", "add")
    photos.hide([ids[1]])
    folders.use_for_uploads(folder.id)
    folders.choose(photo_library.folder / "sub" / "deeper", False)
    before, was = everything(), {media_id: photo_library.row(media_id) for media_id in ids}
    photo_library.folder.rename(new_place)
    folders.set_state(folder.id, folders.AWAY)
    monkeypatch.setattr("backend.survey.fingerprint", lambda path: pytest.fail("opened a file"))

    assert figures(compared(folder.id, new_place)) == (2, 0, 0)
    relocate.move(folder.id)

    for media_id, name in zip(ids, ("a.jpg", "sub/b.jpg", "sub/deeper/c.jpg")):
        assert photo_library.row(media_id) == {**was[media_id], "Path": str(new_place / name)}
    after = everything()
    assert after["HiddenMedia"] == before["HiddenMedia"] and after["MediaXREFObject"] == before["MediaXREFObject"]
    [now] = folders.listed()
    assert (now.id, now.path, now.uploads, now.state) == (folder.id, str(new_place), str(new_place), folders.READY)
    assert not folders.rules().included(new_place / "sub" / "deeper") and folders.rules().included(new_place / "sub")
    from backend.survey import survey
    found = survey(now)
    assert (found.new, found.changed, found.missing) == ([], [], 0)


def test_the_counts_come_before_any_change(photo_library, folder, new_place):
    for name in ("same.jpg", "renamed.jpg", "touched.jpg", "lost.jpg"):
        photo_library.add(name)
    shutil.copytree(photo_library.folder, new_place)
    (new_place / "renamed.jpg").rename(new_place / "other.jpg")
    os.utime(new_place / "touched.jpg", (1, 1))
    (new_place / "lost.jpg").unlink()
    for name in ("new 1.jpg", "new 2.jpg"):
        shutil.copy2(photo_library.write(name), new_place / name)
    before = everything()
    assert figures(compared(folder.id, new_place)) == (3, 1, 2)
    assert everything() == before


def test_photos_that_swapped_names_are_followed(photo_library, folder, new_place):
    first, second = photo_library.add("a.jpg"), photo_library.add("b.jpg")
    shutil.copytree(photo_library.folder, new_place)
    (new_place / "a.jpg").rename(new_place / "c.jpg")
    (new_place / "b.jpg").rename(new_place / "a.jpg")
    (new_place / "c.jpg").rename(new_place / "b.jpg")
    assert figures(compared(folder.id, new_place)) == (2, 0, 0)
    relocate.move(folder.id)
    assert photo_library.row(first)["Path"] == str(new_place / "b.jpg")
    assert photo_library.row(second)["Path"] == str(new_place / "a.jpg")


def test_a_photo_not_found_is_missing_and_comes_back_later(photo_library, folder, new_place):
    from backend.survey import survey

    kept, lost = photo_library.add("a.jpg"), photo_library.add("sub/b.jpg")
    shutil.copytree(photo_library.folder, new_place)
    (new_place / "sub" / "b.jpg").rename(photo_library.root / "b.jpg")
    assert figures(compared(folder.id, new_place)) == (1, 1, 0)
    relocate.move(folder.id)
    assert photo_library.row(kept)["Missing_Since"] is None and photo_library.row(lost)["Missing_Since"]
    assert photo_library.row(lost)["Path"] == str(new_place / "sub" / "b.jpg")

    (photo_library.root / "b.jpg").rename(new_place / "sub" / "b.jpg")
    survey(folders.listed()[0])
    assert photo_library.row(lost)["Missing_Since"] is None


def test_a_missing_photo_that_is_in_the_new_place_is_back(photo_library, folder, new_place):
    media_id = photo_library.add("a.jpg", Missing_Since=5)
    gone = photo_library.add("b.jpg", Missing_Since=5)
    shutil.copytree(photo_library.folder, new_place)
    (new_place / "b.jpg").unlink()
    assert figures(compared(folder.id, new_place)) == (1, 0, 0), "it was not there before either"
    relocate.move(folder.id)
    assert photo_library.row(media_id)["Missing_Since"] is None and photo_library.row(gone)["Missing_Since"] == 5


def test_a_photo_changed_on_the_way_is_analyzed_again(photo_library, folder, new_place):
    from backend.survey import survey

    media_id = photo_library.add("a.jpg")
    photo_library.add("b.jpg")
    shutil.copytree(photo_library.folder, new_place)
    (new_place / "a.jpg").write_bytes(photo_library.write("c.jpg").read_bytes())
    assert figures(compared(folder.id, new_place)) == (2, 0, 0)
    relocate.move(folder.id)
    assert photo_library.row(media_id)["Changed"] == 1
    assert survey(folders.listed()[0]).changed == [str(new_place / "a.jpg")]


def test_a_photo_moved_into_an_unticked_folder_follows_it(photo_library, folder, new_place):
    media_id = photo_library.add("a.jpg")
    photo_library.add("b.jpg")
    folders.choose(photo_library.folder / "private", False)
    shutil.copytree(photo_library.folder, new_place)
    (new_place / "private").mkdir()
    (new_place / "a.jpg").rename(new_place / "private" / "a.jpg")
    shutil.copy2(photo_library.write("c.jpg"), new_place / "private" / "c.jpg")
    assert figures(compared(folder.id, new_place)) == (2, 0, 0), "new ones in there do not count"
    relocate.move(folder.id)
    assert photo_library.row(media_id)["Excluded"] == 1


def test_a_failure_halfway_changes_nothing(photo_library, folder, new_place, monkeypatch):
    photo_library.add("a.jpg")
    folders.choose(photo_library.folder / "sub", False)
    shutil.copytree(photo_library.folder, new_place)
    compared(folder.id, new_place)
    before = everything()

    def fail(conn, top):
        raise RuntimeError("the power went out")

    monkeypatch.setattr(folders, "_apply", fail)
    with pytest.raises(RuntimeError):
        relocate.move(folder.id)
    assert everything() == before


def test_the_new_place_may_not_be_listed_already(photo_library, folder, new_place):
    photo_library.add("a.jpg")
    for name in ("listed/inner", "removed"):
        (photo_library.root / name).mkdir(parents=True)
    folders.add(photo_library.root / "listed" / "inner")
    removed = folders.add(photo_library.root / "removed")["id"]
    db_path = str(photo_library.root / "removed" / "x.jpg")
    conn = db._connect()
    conn.execute("INSERT INTO Media (Path, Modified, Size) VALUES (?, 1, 1)", (db_path,))
    conn.commit()
    conn.close()
    folders.remove(removed)
    (photo_library.root / "listed" / "inner" / "deeper").mkdir()
    before = everything()
    for place, reason in (("photos", "there already"), ("listed", "on the list"), ("listed/inner", "on the list"),
                          ("listed/inner/deeper", "on the list"), ("removed", "knows photos")):
        with pytest.raises(ValueError, match=reason):
            relocate.start(folder.id, str(photo_library.root / place))
    assert everything() == before


def test_an_empty_folder_that_was_removed_is_no_obstacle(photo_library, folder, new_place):
    photo_library.add("a.jpg")
    shutil.copytree(photo_library.folder, new_place)
    folders.remove(folders.add(new_place)["id"])
    assert figures(compared(folder.id, new_place)) == (1, 0, 0)
    relocate.move(folder.id)
    assert folders.known() == [str(new_place)]


def test_a_folder_one_level_further_in(photo_library, folder):
    media_id = photo_library.add("a.jpg")
    inside = photo_library.folder / "photos"
    inside.mkdir()
    (photo_library.folder / "a.jpg").rename(inside / "a.jpg")
    assert figures(compared(folder.id, inside)) == (1, 0, 0)
    relocate.move(folder.id)
    assert photo_library.row(media_id)["Path"] == str(inside / "a.jpg")
    assert folders.listed()[0].path == str(inside)


def test_a_comparison_is_not_applied_after_the_library_changed(photo_library, folder, new_place):
    media_id = photo_library.add("a.jpg")
    shutil.copytree(photo_library.folder, new_place)
    changes = [lambda: photo_library.add("late.jpg"),
               lambda: folders.choose(photo_library.folder / "sub", False),
               lambda: folders.add(new_place)]
    for change in changes:
        compared(folder.id, new_place)
        change()
        before = everything()
        with pytest.raises(ValueError, match="again|on the list"):
            relocate.move(folder.id)
        assert everything() == before
    assert photo_library.row(media_id)["Path"] == str(photo_library.folder / "a.jpg")


def test_the_wrong_folder_is_refused(photo_library, folder, new_place):
    photo_library.add("a.jpg")
    new_place.mkdir()
    progress = compared(folder.id, new_place)
    assert "None of the photos" in progress["error"]
    before = everything()
    with pytest.raises(ValueError):
        relocate.move(folder.id)
    assert everything() == before


def test_a_connection_lost_while_comparing_is_said(photo_library, folder, new_place, monkeypatch):
    photo_library.add("a.jpg")
    shutil.copytree(photo_library.folder, new_place)
    monkeypatch.setattr(folders, "opens", lambda path: False)
    assert "cannot open" in compared(folder.id, new_place)["error"]


def test_a_subfolder_that_cannot_be_read_keeps_its_photos(photo_library, folder, new_place, monkeypatch):
    photo_library.add("a.jpg")
    media_id = photo_library.add("locked/b.jpg")
    shutil.copytree(photo_library.folder, new_place)
    real = os.scandir

    def scandir(path):
        if str(path).endswith("locked"):
            raise PermissionError
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    assert figures(compared(folder.id, new_place)) == (1, 1, 0)
    relocate.move(folder.id)
    row = photo_library.row(media_id)
    assert row["Missing_Since"] is None and row["Path"] == str(new_place / "locked" / "b.jpg")


def test_an_unexpected_problem_ends_the_comparison(photo_library, folder, new_place, monkeypatch):
    photo_library.add("a.jpg")
    shutil.copytree(photo_library.folder, new_place)

    def fail(*args):
        raise RuntimeError("x")

    monkeypatch.setattr("backend.survey.walk", fail)
    assert "did not work" in compared(folder.id, new_place)["error"]


def test_the_routes(client, scans, photo_library, folder, new_place):
    photo_library.add("a.jpg")
    shutil.copytree(photo_library.folder, new_place)
    base = f"/api/folders/{folder.id}"
    assert client.get(f"{base}/compare").status_code == 404
    assert client.post(f"{base}/move").status_code == 400
    assert client.post("/api/folders/99/compare", json={"address": str(new_place)}).status_code == 404
    for address in ("nowhere", str(new_place / "a.jpg")):
        response = client.post(f"{base}/compare", json={"address": address})
        assert (response.status_code, response.json()) == (400, {"error": page.CANNOT_OPEN})
    response = client.post(f"{base}/compare", json={"address": folder.path})
    assert response.status_code == 400 and "there already" in response.json()["error"]

    assert client.post(f"{base}/compare", json={"address": str(new_place)}).status_code == 200
    until = time.monotonic() + 20
    while (progress := client.get(f"{base}/compare").json())["working"]:
        assert time.monotonic() < until
        time.sleep(0.01)
    assert progress == {"working": False, "checked": 1, "recognized": 1, "not_found": 0, "new": 0, "error": None}
    assert client.post(f"{base}/move").status_code == 200
    assert folders.listed()[0].path == str(new_place) and scans == [(folder.id, None)]
    assert client.post(f"{base}/move").status_code == 400, "a comparison counts once"


def test_without_a_login_only_this_computer_moves_a_folder(client, photo_library, folder, new_place):
    from fastapi.testclient import TestClient

    photo_library.add("a.jpg")
    shutil.copytree(photo_library.folder, new_place)
    compared(folder.id, new_place)
    assert TestClient(client.app).post(f"/api/folders/{folder.id}/move").status_code == 403
    assert folders.listed()[0].path == folder.path
    assert client.post(f"/api/folders/{folder.id}/move").status_code == 200


def test_a_folder_that_is_being_scanned_is_not_moved(client, photo_library, folder, new_place, monkeypatch):
    photo_library.add("a.jpg")
    shutil.copytree(photo_library.folder, new_place)
    compared(folder.id, new_place)
    monkeypatch.setattr(page.scanner, "is_busy", lambda folder_id: True)
    response = client.post(f"/api/folders/{folder.id}/move")
    assert response.status_code == 400 and "being scanned" in response.json()["error"]
    assert folders.listed()[0].path == folder.path
