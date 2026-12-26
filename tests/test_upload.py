"""Uploading is refused while photos cannot be analyzed, and an uploaded photo
ends up in the library."""
import os

import cv2
import numpy as np
import pytest

from database import folders


def make_test_jpeg(path, size=(240, 320)):
    """A small image, so analysis in the pipeline test stays quick."""
    image = np.full((size[0], size[1], 3), 200, dtype=np.uint8)
    cv2.rectangle(image, (40, 40), (160, 200), (40, 90, 160), -1)
    cv2.imwrite(str(path), image)
    return str(path)


@pytest.mark.slow
def test_upload_endpoint_refuses_when_the_detector_failed(tmp_path, monkeypatch):
    """Without its models SortaPix cannot tag a photo, so accepting an upload
    anyway would leave someone waiting for it to appear. It must be refused
    before it is even saved."""
    from fastapi.testclient import TestClient
    from analyzer.registry import models

    import backend.api as api

    monkeypatch.setattr(models, "failure", lambda name: RuntimeError("no download for the detector"))
    # TestClient runs queued background tasks, so if the gate ever regressed the
    # real process_upload would run. Record instead of processing.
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
    assert not os.path.exists(folders.uploads_folder()), "the file was saved"
    assert queued == [], "the upload was queued for analysis even though the detector is unavailable"


@pytest.mark.slow
def test_upload_endpoint_refuses_when_only_the_face_models_failed(tmp_path, monkeypatch):
    """Analysis needs the face models too, so a photo accepted without them
    would never appear in the library."""
    from fastapi.testclient import TestClient
    from analyzer.registry import models

    import backend.api as api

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
    assert not os.path.exists(folders.uploads_folder()), "the file was saved"
    assert queued == []


@pytest.mark.slow
def test_an_upload_is_analyzed_and_shown(photo_library):
    """The whole way, with the real models."""
    from fastapi.testclient import TestClient
    from analyzer.registry import models

    import backend.api as api

    models.start()
    models.wait_all(timeout=300)
    folders.use_for_uploads(folders.listed()[0].id)
    source = make_test_jpeg(photo_library.root / "holiday.jpg")
    client = TestClient(api.app)  # which waits for the background work too
    with open(source, "rb") as handle:
        response = client.post("/upload", files={"file": ("holiday.jpg", handle, "image/jpeg")})

    assert response.status_code == 200
    [group] = client.get("/search_lazy").json()
    assert [tile["name"] for tile in group["tiles"]] == ["holiday.jpg"]
