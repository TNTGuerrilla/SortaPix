"""Custom tag endpoints over a scratch database, with the workflow faked where
a model would be needed."""
import pytest

from database import db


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
    return TestClient(api.app)


JSON = {"Content-Type": "application/json"}


@pytest.fixture
def photo(client):
    conn = db._connect()
    media_id = conn.execute("INSERT INTO Media (Path, Modified, Size) VALUES ('photo.jpg', 0, 1)").lastrowid
    conn.commit()
    conn.close()
    return media_id


def test_create_list_and_delete(client):
    created = client.post("/api/custom_tags", json={"name": "koozie", "phrase": "a foam can sleeve"})
    assert created.status_code == 200
    tag_id = created.json()["id"]
    assert client.post("/api/custom_tags", json={"name": "koozie"}).status_code == 409
    assert client.post("/api/custom_tags", json={"name": "a, b"}).status_code == 400
    [entry] = client.get("/api/custom_tags").json()
    assert entry["name"] == "koozie" and entry["phrase"] == "a foam can sleeve"
    assert client.delete(f"/api/custom_tags/{tag_id}").status_code == 200
    assert client.delete(f"/api/custom_tags/{tag_id}").status_code == 404


def test_state_changes_require_json(client):
    body = '{"name": "koozie"}'
    assert client.post("/api/custom_tags", content=body, headers={"Content-Type": "text/plain"}).status_code == 415
    assert client.post("/api/custom_tags", content="[]", headers=JSON).status_code == 400
    assert db.list_custom_tags() == []


def test_ranking_and_line_endpoints_report_unknown_tags(client):
    assert client.get("/api/custom_tags/999/ranking").status_code == 404
    assert client.post("/api/custom_tags/999/line", json={"media_id": 1}).status_code == 400
    assert client.post("/api/custom_tags/999", json={"phrase": "x"}).status_code == 404


def test_ids_too_large_for_sqlite_are_not_found(client):
    huge = 2 ** 63
    assert client.get(f"/custom_tags/{huge}").status_code == 404
    assert client.get(f"/api/custom_tags/{huge}/ranking").status_code == 404
    assert client.post(f"/api/custom_tags/{huge}", json={"phrase": "x"}).status_code == 404
    assert client.delete(f"/api/custom_tags/{huge}").status_code == 404
    assert client.post(f"/api/custom_tags/{huge}/line", json={"media_id": 1}).status_code == 400
    assert client.delete(f"/api/custom_tag_examples/{huge}").status_code == 404
    tag_id = db.create_custom_tag("koozie", "koozie")
    assert client.post(f"/api/custom_tags/{tag_id}/line", json={"media_id": huge}).status_code == 400


def test_example_errors_map_to_status_codes(client, photo, monkeypatch):
    from analyzer import custom_tags

    def raiser(exc):
        def fake(names, media_id, box):
            raise exc
        return fake

    body = {"media_id": photo, "box": [0, 0, 10, 10], "name": "koozie"}
    monkeypatch.setattr(custom_tags, "add_examples", raiser(ValueError("tiny box")))
    assert client.post("/api/custom_tag_examples", json=body).status_code == 400
    monkeypatch.setattr(custom_tags, "add_examples", raiser(LookupError("missing")))
    assert client.post("/api/custom_tag_examples", json=body).status_code == 404
    monkeypatch.setattr(custom_tags, "add_examples", raiser(RuntimeError("not ready")))
    assert client.post("/api/custom_tag_examples", json=body).status_code == 503
    assert client.post("/api/custom_tag_examples", json={"media_id": photo, "name": "k"}).status_code == 400


def test_example_rejects_non_finite_box_values(client, photo, monkeypatch):
    from analyzer import custom_tags

    calls = []
    monkeypatch.setattr(custom_tags, "add_examples", lambda names, media_id, box: calls.append(box))

    for bad in ["NaN", "Infinity", "-Infinity"]:
        body = '{"media_id": %d, "name": "k", "box": [0, 0, %s, 10]}' % (photo, bad)
        response = client.post("/api/custom_tag_examples", content=body, headers=JSON)
        assert response.status_code == 400
    assert calls == []


def test_example_with_several_names_returns_every_tag(client, photo, monkeypatch):
    from analyzer import custom_tags

    seen = []

    def fake(names, media_id, box):
        seen.append(names)
        return [(7, "Farmall"), (8, "tractor")]

    monkeypatch.setattr(custom_tags, "add_examples", fake)
    body = {"media_id": photo, "box": [0, 0, 10, 10], "name": "Farmall, Tractor"}
    response = client.post("/api/custom_tag_examples", json=body)
    assert response.status_code == 200
    assert response.json() == {"tags": [{"tag_id": 7, "name": "Farmall"}, {"tag_id": 8, "name": "tractor"}],
                               "tag_id": 7, "name": "Farmall"}
    body = {"media_id": photo, "box": [0, 0, 10, 10], "names": ["Farmall", "Tractor"]}
    assert client.post("/api/custom_tag_examples", json=body).status_code == 200
    assert seen == ["Farmall, Tractor", ["Farmall", "Tractor"]]
    for bad in [{"names": "Farmall"}, {"names": ["ok", 3]}, {"names": []}, {"name": 5}, {}]:
        body = {"media_id": photo, "box": [0, 0, 10, 10], **bad}
        assert client.post("/api/custom_tag_examples", json=body).status_code == 400
    assert len(seen) == 2


def test_example_with_one_name_still_works(client, photo, monkeypatch):
    from analyzer import custom_tags

    monkeypatch.setattr(custom_tags, "add_examples", lambda names, media_id, box: [(3, "koozie")])
    body = {"media_id": photo, "box": [0, 0, 10, 10], "name": "Koozie"}
    response = client.post("/api/custom_tag_examples", json=body)
    assert response.json() == {"tags": [{"tag_id": 3, "name": "koozie"}], "tag_id": 3, "name": "koozie"}


def test_create_duplicate_name_with_zero_width_space_is_409(client):
    assert client.post("/api/custom_tags", json={"name": "koozie"}).status_code == 200
    assert client.post("/api/custom_tags", json={"name": "koo​zie"}).status_code == 409


def test_create_matches_existing_names_whatever_the_case(client):
    path = f"{db.PERMANENT_MEDIA_DIR}/a.jpg"
    with open(path, "wb") as f:
        f.write(b"x" * 2048)
    db.insert_metadata(path, {"objects": {"tractor": 0.9}})
    created = client.post("/api/custom_tags", json={"name": "Tractor"})
    assert created.status_code == 200 and created.json()["name"] == "tractor"
    assert client.post("/api/custom_tags", json={"name": "TRACTOR"}).status_code == 409


def test_tag_name_autocomplete(client):
    media_dir = db.PERMANENT_MEDIA_DIR
    path = f"{media_dir}/a.jpg"
    with open(path, "wb") as f:
        f.write(b"x" * 2048)
    db.insert_metadata(path, {"objects": {"Koala": 0.9, "kettle": 0.9, "car": 0.9}})
    db.create_custom_tag("koozie", "koozie")
    assert client.get("/api/tag_names", params={"prefix": "k"}).json() == ["kettle", "Koala", "koozie"]


def test_pages_render(client):
    assert client.get("/custom_tags").status_code == 200
    tag_id = db.create_custom_tag("koozie", "koozie")
    assert client.get(f"/custom_tags/{tag_id}").status_code == 200
    assert client.get("/custom_tags/999").status_code == 404


def test_merge_warns_when_a_custom_tag_could_not_be_renamed(client, tmp_path, monkeypatch):
    import backend.api as api

    monkeypatch.setattr(api, "PEOPLE_DIR", str(tmp_path / "people"))
    monkeypatch.setattr(api, "_migrate_identity_artifacts", lambda original, new_name: None)
    path = f"{db.PERMANENT_MEDIA_DIR}/a.jpg"
    with open(path, "wb") as f:
        f.write(b"x" * 2048)
    db.insert_metadata(path, {"objects": {"farmall": 0.9}})
    db.create_custom_tag("farmall", "farmall")
    db.create_custom_tag("tractor", "tractor")
    merged = client.post("/merge_people", json={"source": "farmall", "target": "tractor"})
    assert merged.status_code == 200 and "custom tag" in merged.json()["warning"]
    plain = client.post("/merge_people", json={"source": "rust", "target": "paint"})
    assert "warning" not in plain.json()
