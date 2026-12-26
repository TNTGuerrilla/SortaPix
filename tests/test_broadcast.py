"""One websocket wire format, matching what static/options.js parses."""
import asyncio
import json
import os

import pytest


@pytest.fixture
def media_dir(tmp_path, monkeypatch):
    """A temporary media folder holding one photo at the top and one nested."""
    import backend.api as api
    from database import db

    (tmp_path / "photo.jpg").write_bytes(b"x")
    (tmp_path / "Sub Folder").mkdir()
    (tmp_path / "Sub Folder" / "photo.jpg").write_bytes(b"x")
    (tmp_path / "clip.mp4").write_bytes(b"x")
    (tmp_path / "unknown.jpg").write_bytes(b"x")
    for module in (api, db):
        monkeypatch.setattr(module, "PERMANENT_MEDIA_DIR", str(tmp_path))
    conn = db._connect()
    conn.executemany("INSERT INTO Media (ID, Path, Modified, Size) VALUES (?, ?, 0, 1)", [
        (1, "photo.jpg"), (2, "Sub Folder/photo.jpg"), (3, "gone.jpg"), (4, "clip.mp4")])
    conn.commit()
    conn.close()
    return tmp_path


@pytest.mark.slow
def test_message_has_the_shape_the_client_parses(media_dir):
    from backend.api import build_media_message

    message = build_media_message(os.path.join(media_dir, "photo.jpg"))
    assert message == {"type": "new_media", "id": 1, "name": "photo.jpg", "video": False}
    message = build_media_message(os.path.join(media_dir, "clip.mp4"))
    assert message == {"type": "new_media", "id": 4, "name": "clip.mp4", "video": True}


@pytest.mark.slow
def test_a_photo_in_a_subfolder_is_found(media_dir):
    from backend.api import build_media_message

    message = build_media_message(os.path.join(media_dir, "Sub Folder", "photo.jpg"))
    assert message == {"type": "new_media", "id": 2, "name": "photo.jpg", "video": False}


@pytest.mark.slow
def test_paths_outside_the_media_directory_are_refused():
    from backend.api import build_media_message

    assert build_media_message(os.path.abspath("README.md")) is None


@pytest.mark.slow
def test_missing_files_are_refused(media_dir):
    from backend.api import build_media_message

    assert build_media_message(os.path.join(media_dir, "gone.jpg")) is None


@pytest.mark.slow
def test_a_file_that_is_not_in_the_library_is_refused(media_dir):
    from backend.api import build_media_message

    assert build_media_message(os.path.join(media_dir, "unknown.jpg")) is None


@pytest.mark.slow
def test_broadcast_sends_json_and_prunes_dead_connections(media_dir):
    import backend.api as api

    class DeadSocket:
        async def send_text(self, _payload):
            raise RuntimeError("client went away")

    class LiveSocket:
        def __init__(self):
            self.sent = []

        async def send_text(self, payload):
            self.sent.append(payload)

    dead, live = DeadSocket(), LiveSocket()
    saved = list(api.active_connections)
    api.active_connections[:] = [dead, live]
    try:
        asyncio.run(api.broadcast_new_media(os.path.join(media_dir, "photo.jpg")))
        assert dead not in api.active_connections, "dead connection was not pruned"
        assert live in api.active_connections
        assert json.loads(live.sent[0]) == {
            "type": "new_media", "id": 1, "name": "photo.jpg", "video": False}
    finally:
        api.active_connections[:] = saved
