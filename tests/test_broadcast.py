"""One websocket wire format, matching what static/options.js parses."""
import asyncio
import json
import os

import pytest

from conftest import at


@pytest.fixture
def media_dir(tmp_path, monkeypatch):
    """A temporary media folder holding one photo at the top and one nested."""
    from database import db, folders

    (tmp_path / "photo.jpg").write_bytes(b"x")
    (tmp_path / "Sub Folder").mkdir()
    (tmp_path / "Sub Folder" / "photo.jpg").write_bytes(b"x")
    (tmp_path / "clip.mp4").write_bytes(b"x")
    (tmp_path / "unknown.jpg").write_bytes(b"x")
    folders.add(tmp_path)
    conn = db._connect()
    conn.executemany("INSERT INTO Media (ID, Path, Modified, Size) VALUES (?, ?, 0, 1)", [
        (1, at("photo.jpg")), (2, at("Sub Folder/photo.jpg")), (4, at("clip.mp4"))])
    conn.commit()
    conn.close()
    return tmp_path


@pytest.mark.slow
def test_message_has_the_shape_the_client_parses(media_dir):
    from backend.api import build_media_message

    message = build_media_message(1)
    assert message == {"type": "new_media", "id": 1, "name": "photo.jpg", "video": False}
    message = build_media_message(4)
    assert message == {"type": "new_media", "id": 4, "name": "clip.mp4", "video": True}


@pytest.mark.slow
def test_a_photo_in_a_subfolder_is_found(media_dir):
    from backend.api import build_media_message

    message = build_media_message(2)
    assert message == {"type": "new_media", "id": 2, "name": "photo.jpg", "video": False}


@pytest.mark.slow
@pytest.mark.parametrize("change", ["INSERT INTO HiddenMedia (Media_ID_FKey) VALUES (1)",
                                    "UPDATE Media SET Excluded = 1", "UPDATE Media SET Missing_Since = 1",
                                    "DELETE FROM Media"])
def test_a_photo_out_of_view_is_not_announced(media_dir, change):
    from backend.api import build_media_message
    from database import db

    conn = db._connect()
    conn.execute(change)
    conn.commit()
    conn.close()
    assert build_media_message(1) is None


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
        asyncio.run(api.broadcast_new_media(1))
        assert dead not in api.active_connections, "dead connection was not pruned"
        assert live in api.active_connections
        assert json.loads(live.sent[0]) == {
            "type": "new_media", "id": 1, "name": "photo.jpg", "video": False}
    finally:
        api.active_connections[:] = saved
