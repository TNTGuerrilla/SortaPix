"""Uploads go into one folder of the library, and never replace a file."""
import io
import os
import threading
import time
from pathlib import Path

import pytest

from database import folders
from database.folders import default_uploads

HERE = "New uploads go here. Choose another folder for uploads first."


@pytest.fixture
def client(photo_library, monkeypatch):
    from fastapi.testclient import TestClient

    import backend.api as api
    from analyzer.registry import models

    analyzed = []

    async def process_upload(path):
        analyzed.append(path)

    monkeypatch.setattr(models, "analysis_failure", lambda: None)
    monkeypatch.setattr(api, "process_upload", process_upload)
    client = TestClient(api.app)
    client.analyzed = analyzed
    return client


@pytest.fixture
def chosen(photo_library):
    [folder] = folders.listed()
    folders.use_for_uploads(folder.id)
    return folder


def upload(client, name="beach.jpg", content=b"photo"):
    return client.post("/upload", files={"file": (name, content, "image/jpeg")})


def names(folder):
    return sorted(path.name for path in Path(folder).iterdir())


# Where they go

def test_the_default_is_made_and_listed_at_the_first_upload(client, photo_library):
    place = Path(folders.default_uploads())
    assert folders.uploads_folder() == str(place)
    assert not place.exists() and len(folders.listed()) == 1

    assert upload(client).status_code == 200

    assert (place / "beach.jpg").read_bytes() == b"photo" and client.analyzed == [str(place / "beach.jpg")]
    assert [folder.uploads for folder in folders.listed() if folder.uploads] == [str(place)]
    assert len(folders.listed()) == 2 and names(photo_library.folder) == []


def test_the_default_can_lie_in_a_listed_folder(client, photo_library, monkeypatch):
    place = photo_library.folder / "SortaPix"
    monkeypatch.setattr(folders, "default_uploads", lambda: str(place))
    folders.choose(photo_library.folder, False)
    upload(client)
    [folder] = folders.listed()
    assert folder.uploads == str(place) == folders.uploads_folder() and names(place) == ["beach.jpg"]
    assert folders.rules().included(place / "beach.jpg")
    # Once chosen, it is no longer the default that counts.
    monkeypatch.setattr(folders, "default_uploads", lambda: str(photo_library.root / "other"))
    upload(client)
    assert names(place) == ["beach (2).jpg", "beach.jpg"]


def test_another_folder_can_be_chosen(client, photo_library, chosen):
    upload(client)
    second = photo_library.root / "second"
    second.mkdir()
    folder_id = folders.add(second)["id"]
    folders.use_for_uploads(folder_id)
    upload(client)
    assert names(photo_library.folder) == names(second) == ["beach.jpg"]
    assert [folder.uploads for folder in folders.listed()] == [None, str(second)]


def test_choosing_an_unticked_folder_ticks_it(photo_library):
    folders.choose(photo_library.folder, False)
    media_id = photo_library.add("a.jpg", Excluded=1)
    folders.use_for_uploads(folders.listed()[0].id)
    assert folders.rules().included(photo_library.folder / "new.jpg")
    assert photo_library.row(media_id)["Excluded"] == 0


def test_choosing_a_ticked_folder_leaves_the_checkboxes_below_it(photo_library):
    folders.choose(photo_library.folder / "Screenshots", False)
    folders.use_for_uploads(folders.listed()[0].id)
    assert not folders.rules().included(photo_library.folder / "Screenshots" / "a.jpg")


def test_a_folder_that_cannot_be_written_to_is_refused(photo_library, chosen, monkeypatch):
    second = photo_library.root / "second"
    second.mkdir()
    folder_id = folders.add(second)["id"]

    def refuse(*args, **options):
        raise PermissionError("read-only")

    monkeypatch.setattr(folders.tempfile, "TemporaryFile", refuse)
    with pytest.raises(ValueError, match="SortaPix cannot write to this folder."):
        folders.use_for_uploads(folder_id)
    assert folders.uploads_folder() == chosen.path


def test_choosing_a_folder_leaves_nothing_in_it(photo_library, chosen, untouched):
    photo_library.write("a.jpg")
    with untouched(photo_library.folder):
        folders.use_for_uploads(chosen.id)


def test_the_folder_for_uploads_stays_in_the_library(photo_library, chosen):
    for change in (lambda: folders.remove(chosen.id), lambda: folders.choose(chosen.path, False)):
        with pytest.raises(folders.UploadsHere, match=HERE):
            change()
    folders.choose(photo_library.folder / "Screenshots", False)  # one inside it can go
    assert folders.rules().included(photo_library.folder / "new.jpg")


def test_nor_can_a_folder_around_it_be_unticked(client, photo_library, monkeypatch):
    place = photo_library.folder / "Mine" / "SortaPix"
    monkeypatch.setattr(folders, "default_uploads", lambda: str(place))
    upload(client)
    for path in (place, place.parent, photo_library.folder):
        with pytest.raises(folders.UploadsHere):
            folders.choose(path, False)
    folders.choose(photo_library.folder / "Other", False)


def test_a_folder_added_around_it_keeps_uploads_where_they_were(photo_library, chosen):
    folders.add(photo_library.root)
    [folder] = folders.listed()
    assert folder.path == str(photo_library.root) and folder.uploads == chosen.path


# The default

@pytest.fixture
def home(tmp_path, monkeypatch):
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(folders, "_home", lambda: str(tmp_path / "home"))
    return tmp_path / "home"


def test_the_default_is_in_the_pictures_folder(home, monkeypatch):
    monkeypatch.setattr(folders, "_pictures", lambda: str(home / "My Pictures"))
    assert default_uploads() == str(home / "My Pictures" / "SortaPix")


@pytest.mark.parametrize("name", ["OneDrive", "OneDriveConsumer", "OneDriveCommercial"])
def test_pictures_that_go_to_the_cloud_are_avoided(home, monkeypatch, name):
    monkeypatch.setattr(folders, "_pictures", lambda: str(home / "Cloud" / "Pictures"))
    monkeypatch.setenv(name, str(home / "Cloud"))
    assert default_uploads() == str(home / "SortaPix")


@pytest.mark.parametrize("cloud", ["OneDrive", "OneDrive - Contoso"])
def test_the_cloud_is_recognized_by_name_too(home, monkeypatch, cloud):
    """The service that starts SortaPix may not know those variables."""
    monkeypatch.setattr(folders, "_pictures", lambda: str(home / cloud / "Pictures"))
    assert default_uploads() == str(home / "SortaPix")


def test_the_default_is_never_the_program_itself(home, monkeypatch):
    monkeypatch.setattr(folders, "_pictures", lambda: str(home / "OneDrive" / "Pictures"))
    monkeypatch.setattr(folders, "PROGRAM", str(home / "SortaPix"))
    assert default_uploads() == str(home / "SortaPix uploads")


def test_the_real_pictures_folder_is_found():
    assert os.path.isabs(folders._pictures()) and "%" not in folders._pictures()


# Saving

def test_a_second_file_of_the_same_name_gets_a_number(client, photo_library, chosen):
    for content in (b"first", b"second", b"third"):
        assert upload(client, content=content).status_code == 200
    contents = [(photo_library.folder / name).read_bytes() for name in ("beach.jpg", "beach (2).jpg", "beach (3).jpg")]
    assert contents == [b"first", b"second", b"third"]


def test_many_uploads_at_once_never_replace_each_other(photo_library, chosen):
    import backend.api as api

    class Slow(io.BytesIO):
        def read(self, *args):
            time.sleep(0.02)
            return super().read(*args)

    contents = [f"photo {number}".encode() for number in range(10)]
    uploads = [threading.Thread(target=api._store_upload, args=(chosen.path, "beach.jpg", Slow(content), len(content)))
               for content in contents]
    for one in uploads:
        one.start()
    for one in uploads:
        one.join()
    assert sorted(path.read_bytes() for path in photo_library.folder.iterdir()) == contents
    assert len(names(photo_library.folder)) == 10


@pytest.mark.parametrize("state", ["away", "empty"])
def test_an_upload_waits_for_its_folder(client, photo_library, chosen, untouched, state):
    folders.set_state(chosen.id, state)
    with untouched(photo_library.root):
        response = upload(client)
    assert response.status_code == 503 and str(photo_library.folder) in response.json()["error"]
    assert client.analyzed == []


def test_a_folder_that_has_just_gone_is_noticed(client, photo_library, chosen):
    photo_library.folder.rmdir()
    response = upload(client)
    assert response.status_code == 503 and "not connected" in response.json()["error"]
    assert not photo_library.folder.exists(), "a folder on a lost drive must not be made again"


def test_a_default_that_cannot_be_made_is_explained(client, photo_library, monkeypatch):
    (photo_library.root / "file").write_text("in the way")
    monkeypatch.setattr(folders, "default_uploads", lambda: str(photo_library.root / "file" / "SortaPix"))
    response = upload(client)
    assert response.status_code == 503 and "SortaPix" in response.json()["error"]
    assert len(folders.listed()) == 1


def test_a_failed_copy_leaves_nothing_behind(client, photo_library, chosen, monkeypatch):
    import backend.api as api

    photo_library.write("beach.jpg")
    before = names(photo_library.folder)

    def full(source, target, *args):
        target.write(b"half")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(api.shutil, "copyfileobj", full)
    response = upload(client)
    assert response.status_code == 507 and "No space left on device" in response.json()["error"]
    assert names(photo_library.folder) == before and client.analyzed == []


def test_an_incomplete_copy_is_noticed(photo_library, chosen):
    import backend.api as api

    with pytest.raises(OSError):
        api._store_upload(chosen.path, "beach.jpg", io.BytesIO(b"half"), 8)
    assert names(photo_library.folder) == []


@pytest.mark.slow
def test_an_upload_whose_analysis_fails_is_tried_again_by_the_next_scan(client, photo_library, chosen, monkeypatch):
    from analyzer import categorize
    from backend.survey import survey

    path = photo_library.write("beach.jpg")

    def fail(*args):
        raise RuntimeError("no model")

    monkeypatch.setattr(categorize, "look_at_file", fail)
    with pytest.raises(RuntimeError, match="no model"):
        categorize.process_file(str(path))
    assert survey(folders.listed()[0]).new == [str(path)]


@pytest.mark.slow
def test_a_file_outside_the_library_is_not_analyzed(photo_library, monkeypatch):
    from analyzer import categorize

    monkeypatch.setattr(categorize, "look_at_file", lambda path: pytest.fail("looked at"))
    outside = photo_library.root / "outside.jpg"
    outside.write_bytes(b"x" * 2000)
    assert categorize.process_file(str(outside)) == {}
