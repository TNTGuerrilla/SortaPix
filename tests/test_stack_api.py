import sqlite3

import pytest

from database import db, stack_store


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
    monkeypatch.setattr(db, "PERMANENT_MEDIA_DIR", str(media_dir))
    db.init_db()
    import backend.api as api
    monkeypatch.setattr(api, "DB_PATH", str(tmp_path / "metadata.db"), raising=False)
    return TestClient(api.app)


def add(name, modified):
    conn = sqlite3.connect(db.DB_PATH)
    cur = conn.execute("INSERT INTO Media (Path, Modified, Size) VALUES (?, ?, 1)", (name, modified))
    conn.commit()
    media_id = cur.lastrowid
    conn.close()
    return media_id


def test_stack_lists_members_earliest_first(client):
    a, b = add("b/late.jpg", 2.0), add("b/early.jpg", 1.0)
    stack_store.stack_together([a, b])
    assert client.get("/api/stack", params={"path": "b/late.jpg"}).json() == {
        "members": ["b/early.jpg", "b/late.jpg"]}
    assert client.get("/api/stack", params={"path": "missing.jpg"}).json() == {"members": []}


def test_remove_and_unstack(client):
    a, b, c = add("a.jpg", 1.0), add("b.jpg", 2.0), add("c.jpg", 3.0)
    stack_store.stack_together([a, b, c])
    r = client.post("/api/stacks/remove", json={"path": "c.jpg"})
    assert r.status_code == 200 and r.json() == {"ok": True, "changed": True}
    assert stack_store.stack_paths(c) == ["c.jpg"]
    r = client.post("/api/stacks/unstack", json={"path": "a.jpg"})
    assert r.json() == {"ok": True, "changed": True}
    assert stack_store.stack_paths(b) == ["b.jpg"]


def test_remove_needs_json_and_a_known_path(client):
    assert client.post("/api/stacks/remove", data="path=a.jpg",
                       headers={"Content-Type": "application/x-www-form-urlencoded"}).status_code == 415
    assert client.post("/api/stacks/remove", json={"path": 5}).status_code == 400
    assert client.post("/api/stacks/remove", json={"path": "missing.jpg"}).status_code == 404


def test_home_page_renders_a_stack_badge_and_data_attributes(client):
    a, b = add("a.jpg", 1.0), add("b.jpg", 2.0)
    stack_store.stack_together([a, b])
    html = client.get("/").text
    assert 'data-path="a.jpg"' in html
    assert "data-stack='[\"b.jpg\"]'" in html
    assert 'class="stack-badge"' in html
    assert 'data-path="b.jpg"' not in html


def test_stack_these_joins_the_selection(client):
    a, b, c = add("a.jpg", 1.0), add("b.jpg", 2.0), add("c.jpg", 3.0)
    r = client.post("/api/stacks", json={"paths": ["a.jpg", "c.jpg", "a.jpg"]})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert stack_store.stack_paths(a) == ["a.jpg", "c.jpg"]


def test_stack_these_validation(client):
    add("a.jpg", 1.0)
    assert client.post("/api/stacks", json={"paths": ["a.jpg"]}).status_code == 400
    assert client.post("/api/stacks", json={"paths": ["a.jpg", 3]}).status_code == 400
    assert client.post("/api/stacks", json={"paths": ["a.jpg", "gone.jpg"]}).status_code == 400
    assert client.post("/api/stacks", json={"paths": "a.jpg"}).status_code == 400


def test_similar_page_reports_not_in_library(client):
    from backend import similar

    r = client.get("/similar", params={"path": "missing.jpg"})
    assert r.status_code == 200
    assert similar.NOT_IN_LIBRARY in r.text


def test_search_similar_is_gone(client):
    r = client.post("/search_similar", json={"tags": ["a"]})
    assert r.status_code in (404, 405)
