"""Uploaded files must actually reach the library.

The upload endpoint writes to a staging directory and queues process_upload,
which must ask for the file to be moved into the media directory. Without
move_to_permanent, process_file finds the file outside the media root, finds no
file of the same name already there, and returns without indexing, so uploads
accumulate in the staging directory forever.
"""
import io
import os

import cv2
import numpy as np
import pytest


def make_test_jpeg(path, size=(240, 320)):
    """A small image, so analysis in the pipeline test stays quick."""
    image = np.full((size[0], size[1], 3), 200, dtype=np.uint8)
    cv2.rectangle(image, (40, 40), (160, 200), (40, 90, 160), -1)
    cv2.imwrite(str(path), image)
    return str(path)


@pytest.mark.slow
def test_upload_endpoint_asks_for_the_file_to_be_moved(tmp_path, monkeypatch):
    """The move is requested by an argument, so assert on the queued call."""
    from starlette.background import BackgroundTasks
    from fastapi import UploadFile

    import backend.api as api

    monkeypatch.setattr(api, "TEMP_UPLOAD_DIR", str(tmp_path))

    source = make_test_jpeg(tmp_path / "source.jpg")
    with open(source, "rb") as handle:
        payload = handle.read()

    tasks = BackgroundTasks()
    upload = UploadFile(file=io.BytesIO(payload), filename="uploaded.jpg")
    api.upload_file(tasks, upload)

    assert len(tasks.tasks) == 1, "upload did not queue any processing"
    queued = tasks.tasks[0]
    assert queued.func is api.process_upload
    assert queued.kwargs.get("move_to_permanent") is True, (
        "upload queued processing without asking for the file to be moved, "
        "so it would never be indexed"
    )


@pytest.mark.slow
def test_upload_endpoint_refuses_when_the_detector_failed(tmp_path, monkeypatch):
    """Without its models SortaPix cannot tag a photo, so accepting an upload
    anyway would leave the file in staging, where nothing retries it. It must
    be refused before it is even saved there."""
    from fastapi.testclient import TestClient
    from analyzer.registry import models

    import backend.api as api

    monkeypatch.setattr(api, "TEMP_UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(models, "failure", lambda name: RuntimeError("no download for the detector"))
    # TestClient runs queued background tasks, so if the gate ever regressed the
    # real process_upload would move the file into the live library and write
    # the live database. Record instead of processing.
    queued = []

    async def record(*args, **kwargs):
        queued.append(args)

    monkeypatch.setattr(api, "process_upload", record)

    client = TestClient(api.app)

    source = make_test_jpeg(tmp_path / "source.jpg")
    with open(source, "rb") as handle:
        response = client.post("/upload", files={"file": ("uploaded.jpg", handle, "image/jpeg")})

    assert response.status_code == 503
    assert "no download for the detector" in response.json()["error"]
    assert not os.path.exists(os.path.join(str(tmp_path), "uploaded.jpg")), (
        "the file was saved to staging even though the detector is unavailable"
    )
    assert queued == [], "the upload was queued for analysis even though the detector is unavailable"


@pytest.mark.slow
def test_upload_endpoint_refuses_when_only_the_face_models_failed(tmp_path, monkeypatch):
    """Analysis needs the face models too, so a photo accepted without them
    would never appear in the library."""
    from fastapi.testclient import TestClient
    from analyzer.registry import models

    import backend.api as api

    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setattr(api, "TEMP_UPLOAD_DIR", str(staging))
    monkeypatch.setattr(models, "failure",
                        lambda name: RuntimeError("no download") if name == "faces" else None)
    # Recorded rather than run, so a regression cannot touch the live library.
    queued = []

    async def record(*args, **kwargs):
        queued.append(args)

    monkeypatch.setattr(api, "process_upload", record)

    source = make_test_jpeg(tmp_path / "source.jpg")
    with open(source, "rb") as handle:
        response = TestClient(api.app).post(
            "/upload", files={"file": ("uploaded.jpg", handle, "image/jpeg")})

    assert response.status_code == 503
    error = response.json()["error"]
    assert "face models could not be loaded" in error and "no download" in error
    assert "restart SortaPix once" in error
    assert "so its models can download" not in error
    assert os.listdir(staging) == [], "the file was saved to staging"
    assert queued == []


@pytest.mark.slow
def test_process_file_moves_and_indexes_a_staged_file(tmp_path, monkeypatch):
    """End to end for the staging path, against a scratch library."""
    import sqlite3
    import shutil

    import analyzer.categorize as categorize
    from database import db

    import utils.image as image_utils

    media_dir = tmp_path / "media"
    staging = tmp_path / "staging"
    people_dir = tmp_path / "people"
    media_dir.mkdir()
    staging.mkdir()

    scratch_db = tmp_path / "metadata.db"
    monkeypatch.setattr(db, "DB_PATH", str(scratch_db))
    monkeypatch.setattr(db, "PERMANENT_MEDIA_DIR", str(media_dir))
    monkeypatch.setattr(categorize, "PERMANENT_MEDIA_DIR", str(media_dir))
    # A fixture image containing a face would otherwise mint an identity into
    # the real data/people, since categorize.py's face pipeline still reads
    # utils.image.PEOPLE_DIR directly.
    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(people_dir))
    db.init_db()

    staged = make_test_jpeg(staging / "holiday.jpg")
    assert os.path.exists(staged)

    result = categorize.process_file(staged, move_to_permanent=True)

    assert result, "process_file returned nothing, so nothing would be broadcast"
    assert not os.path.exists(staged), "the staged file was left behind"
    assert os.path.exists(media_dir / "holiday.jpg"), "the file never reached the library"

    conn = sqlite3.connect(str(scratch_db))
    paths = [r[0] for r in conn.execute("SELECT Path FROM Media")]
    conn.close()
    assert "holiday.jpg" in paths, "the moved file was not indexed"


@pytest.mark.slow
def test_move_works_when_staging_is_on_another_volume(tmp_path, monkeypatch):
    """os.rename raises EXDEV across drives/filesystems, which is the normal
    shape when the library lives on a different disk from the staging
    directory (Windows: WinError 17, "cannot move between disks", surfaces as
    errno.EXDEV through Python's os layer)."""
    import errno
    import analyzer.categorize as categorize

    media_dir = tmp_path / "media"
    media_dir.mkdir()
    monkeypatch.setattr(categorize, "PERMANENT_MEDIA_DIR", str(media_dir))

    staged = make_test_jpeg(tmp_path / "cross.jpg")
    moved = {}

    def fake_rename(src, dst):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    def fake_look(path):
        moved["path"] = path

    monkeypatch.setattr(os, "rename", fake_rename)
    monkeypatch.setattr(categorize, "look_at_file", fake_look)

    categorize.process_file(staged, move_to_permanent=True)

    assert os.path.exists(media_dir / "cross.jpg"), (
        "the move did not fall back to a copy, so a library on another drive "
        "would lose every upload"
    )
    assert not os.path.exists(staged), (
        "the staged file was left behind, so this was a copy, not a move"
    )
    assert moved.get("path", "").endswith("cross.jpg")


@pytest.mark.slow
@pytest.mark.parametrize("failing", ["looking", "saving"])
def test_an_upload_whose_analysis_fails_returns_to_staging(tmp_path, monkeypatch, failing):
    """Left in the library without a row, it would never be shown."""
    import analyzer.categorize as categorize
    from database import db

    media_dir = tmp_path / "media"
    media_dir.mkdir()
    monkeypatch.setattr(categorize, "PERMANENT_MEDIA_DIR", str(media_dir))
    monkeypatch.setattr(db, "PERMANENT_MEDIA_DIR", str(media_dir))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "metadata.db"))
    db.init_db()
    staged = make_test_jpeg(tmp_path / "holiday.jpg")

    def fail(*args):
        raise RuntimeError("no model")

    look = categorize.Look({"objects": {}}, fail)
    monkeypatch.setattr(categorize, "look_at_file", fail if failing == "looking" else lambda path: look)

    with pytest.raises(RuntimeError, match="no model"):
        categorize.process_file(staged, move_to_permanent=True)

    assert os.path.exists(staged)
    assert os.listdir(media_dir) == []


@pytest.mark.slow
def test_two_uploads_with_one_name_never_overwrite_each_other(tmp_path, monkeypatch):
    import threading
    import time

    import analyzer.categorize as categorize

    media_dir = tmp_path / "media"
    media_dir.mkdir()
    monkeypatch.setattr(categorize, "PERMANENT_MEDIA_DIR", str(media_dir))
    monkeypatch.setattr(categorize, "look_at_file", lambda path: None)
    staged = []
    for folder in ("first", "second"):
        (tmp_path / folder).mkdir()
        staged.append(tmp_path / folder / "holiday.jpg")
        staged[-1].write_text(folder)
    move = categorize.shutil.move
    monkeypatch.setattr(categorize.shutil, "move", lambda *args: (time.sleep(0.2), move(*args)))

    uploads = [threading.Thread(target=categorize._prepare_file, args=(str(path), True)) for path in staged]
    [upload.start() for upload in uploads]
    [upload.join() for upload in uploads]

    kept = [path.read_text() for path in [*staged, media_dir / "holiday.jpg"] if path.exists()]
    assert sorted(kept) == ["first", "second"]
