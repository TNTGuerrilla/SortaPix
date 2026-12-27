import sqlite3

import pytest

from conftest import at
from database import db, folders, stack_store


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from analyzer.registry import models

    def refuse(name, timeout=None):
        raise TimeoutError(f"{name} deliberately withheld")

    monkeypatch.setattr(models, "get", refuse)
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "metadata.db"))
    db.init_db()
    folders.add(media_dir)
    import backend.api as api
    return TestClient(api.app)


def add(name, modified):
    conn = sqlite3.connect(db.DB_PATH)
    cur = conn.execute("INSERT INTO Media (Path, Modified, Size) VALUES (?, ?, 1)", (at(name), modified))
    conn.commit()
    media_id = cur.lastrowid
    conn.close()
    return media_id


def members(media_id):
    return [m["name"] for m in stack_store.stack_members(media_id)]


def test_stack_lists_members_earliest_first(client):
    a, b = add("b/late.jpg", 2.0), add("b/early.jpg", 1.0)
    stack_store.stack_together([a, b])
    assert client.get("/api/stack", params={"id": a}).json() == {
        "members": [{"id": b, "name": "early.jpg", "video": False}, {"id": a, "name": "late.jpg", "video": False}]}
    assert client.get("/api/stack", params={"id": 999}).json() == {"members": []}


def test_remove_and_unstack(client):
    a, b, c = add("a.jpg", 1.0), add("b.jpg", 2.0), add("c.jpg", 3.0)
    stack_store.stack_together([a, b, c])
    r = client.post("/api/stacks/remove", json={"media_id": c})
    assert r.status_code == 200 and r.json() == {"ok": True, "changed": True}
    assert members(c) == ["c.jpg"]
    r = client.post("/api/stacks/unstack", json={"media_id": a})
    assert r.json() == {"ok": True, "changed": True}
    assert members(b) == ["b.jpg"]


def test_remove_needs_json_and_a_known_photo(client):
    assert client.post("/api/stacks/remove", data="media_id=1",
                       headers={"Content-Type": "application/x-www-form-urlencoded"}).status_code == 415
    assert client.post("/api/stacks/remove", json={"media_id": "a.jpg"}).status_code == 400
    assert client.post("/api/stacks/remove", json={"media_id": 999}).status_code == 404


def test_home_page_renders_a_stack_badge_and_data_attributes(client):
    a, b = add("a.jpg", 1.0), add("b.jpg", 2.0)
    stack_store.stack_together([a, b])
    html = client.get("/").text
    assert f'data-id="{a}" data-name="a.jpg"' in html
    assert f"data-stack='[{{\"id\": {b}, \"name\": \"b.jpg\", \"video\": false}}]'" in html
    assert 'class="stack-badge"' in html
    assert f'data-id="{b}"' not in html


def test_stack_these_joins_the_selection(client):
    a, b, c = add("a.jpg", 1.0), add("b.jpg", 2.0), add("c.jpg", 3.0)
    r = client.post("/api/stacks", json={"ids": [a, c, a]})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert members(a) == ["a.jpg", "c.jpg"]


def test_stack_these_validation(client):
    a = add("a.jpg", 1.0)
    assert client.post("/api/stacks", json={"ids": [a]}).status_code == 400
    assert client.post("/api/stacks", json={"ids": [a, "b.jpg"]}).status_code == 400
    assert client.post("/api/stacks", json={"ids": [a, 999]}).status_code == 400
    assert client.post("/api/stacks", json={"ids": a}).status_code == 400


def test_similar_page_reports_not_in_library(client):
    from backend import similar

    r = client.get("/similar", params={"id": 999})
    assert r.status_code == 200
    assert similar.NOT_IN_LIBRARY in r.text


def test_search_similar_is_gone(client):
    r = client.post("/search_similar", json={"tags": ["a"]})
    assert r.status_code in (404, 405)


def test_stacks_change_without_loading_the_page_again():
    """That would lead back to the first photos, away from the ones in view."""
    from pathlib import Path

    for name in ("stack", "select"):
        script = (Path(__file__).parent.parent / f"static/{name}.js").read_text(encoding="utf-8")
        assert "renewTiles()" in script and "location.reload" not in script, name
