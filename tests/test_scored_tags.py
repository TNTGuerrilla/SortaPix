"""Scored object and scene tags: storage, display, search, and user edits.

Every test runs against a scratch database and a scratch media folder, so a
real library is never touched.
"""
import sqlite3

import pytest

from database import db


def number(name):
    return db.media_id_for_path(name)


@pytest.fixture
def scratch_db(tmp_path, monkeypatch):
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    database = tmp_path / "metadata.db"
    monkeypatch.setattr(db, "DB_PATH", str(database))
    monkeypatch.setattr(db, "PERMANENT_MEDIA_DIR", str(media_dir))
    db.init_db()
    return {"db": str(database), "media": media_dir}


def make_media_file(scratch, name):
    """insert_metadata refuses paths that do not exist, so create one."""
    path = scratch["media"] / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * 2048)
    return str(path)


def columns(database, table):
    conn = sqlite3.connect(database)
    names = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    conn.close()
    return names


def test_fresh_database_has_scored_columns(scratch_db):
    for table in ("MediaXREFObject", "MediaXREFScene"):
        assert {"Confidence", "Source", "Model"} <= columns(scratch_db["db"], table)


def test_old_database_is_migrated_in_place(tmp_path, monkeypatch):
    """A library from before scored tags keeps its rows, now marked as AI."""
    database = tmp_path / "old.db"
    conn = sqlite3.connect(database)
    conn.executescript("""
        CREATE TABLE Media (ID INTEGER PRIMARY KEY AUTOINCREMENT, Path TEXT UNIQUE NOT NULL,
                            Modified REAL NOT NULL, Size INTEGER NOT NULL,
                            Created_At TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE Object (ID INTEGER PRIMARY KEY AUTOINCREMENT, Description TEXT UNIQUE NOT NULL);
        CREATE TABLE MediaXREFObject (ID INTEGER PRIMARY KEY AUTOINCREMENT,
                                      Media_ID_FKey INTEGER NOT NULL, Object_ID_FKey INTEGER NOT NULL,
                                      UNIQUE (Media_ID_FKey, Object_ID_FKey));
        INSERT INTO Media (Path, Modified, Size) VALUES ('a.jpg', 1.0, 1);
        INSERT INTO Object (Description) VALUES ('cat');
        INSERT INTO MediaXREFObject (Media_ID_FKey, Object_ID_FKey) VALUES (1, 1);
    """)
    conn.commit()
    conn.close()

    monkeypatch.setattr(db, "DB_PATH", str(database))
    db.init_db()
    db.init_db()  # running twice must be harmless

    conn = sqlite3.connect(database)
    row = conn.execute("SELECT Confidence, Source, Model FROM MediaXREFObject").fetchone()
    conn.close()
    assert row == (None, "ai", None)


def object_rows(database, path):
    conn = sqlite3.connect(database)
    rows = conn.execute("""
        SELECT O.Description, X.Confidence, X.Source, X.Model
        FROM MediaXREFObject X
        JOIN Object O ON X.Object_ID_FKey = O.ID
        JOIN Media M ON X.Media_ID_FKey = M.ID
        WHERE M.Path = ?
        ORDER BY O.Description
    """, (path,)).fetchall()
    conn.close()
    return rows


def set_source(database, path, tag, source):
    """Stand-in for a user edit, written directly to the database."""
    conn = sqlite3.connect(database)
    conn.execute("""
        UPDATE MediaXREFObject SET Source = ?
        WHERE Media_ID_FKey = (SELECT ID FROM Media WHERE Path = ?)
          AND Object_ID_FKey = (SELECT ID FROM Object WHERE Description = ?)
    """, (source, path, tag))
    conn.commit()
    conn.close()


def test_scored_objects_are_stored_with_confidence_and_model(scratch_db):
    path = make_media_file(scratch_db, "a.jpg")
    db.insert_metadata(path, {"objects": {"cat": 0.61, "bed": 0.4}, "object_model": "yolov8s-world"})
    assert object_rows(scratch_db["db"], "a.jpg") == [
        ("bed", 0.4, "ai", "yolov8s-world"),
        ("cat", 0.61, "ai", "yolov8s-world"),
    ]


def test_detections_below_the_floor_are_not_stored(scratch_db):
    path = make_media_file(scratch_db, "a.jpg")
    db.insert_metadata(path, {"objects": {"cat": 0.61, "balloon": 0.12}})
    assert [row[0] for row in object_rows(scratch_db["db"], "a.jpg")] == ["cat"]


def test_store_floor_boundary_is_inclusive(scratch_db):
    path = make_media_file(scratch_db, "a.jpg")
    db.insert_metadata(path, {"objects": {"cat": 0.61, "edge": 0.15, "under": 0.1499}})
    assert sorted(row[0] for row in object_rows(scratch_db["db"], "a.jpg")) == ["cat", "edge"]


def test_plain_list_input_still_works(scratch_db):
    """Callers that pass lists leave confidence unknown."""
    path = make_media_file(scratch_db, "a.jpg")
    db.insert_metadata(path, {"objects": ["thing"]})
    assert object_rows(scratch_db["db"], "a.jpg") == [("thing", None, "ai", None)]


def test_scene_scores_are_stored(scratch_db):
    path = make_media_file(scratch_db, "a.jpg")
    db.insert_metadata(path, {"scenes": {"kitchen": 0.33}, "scene_model": "places365"})
    conn = sqlite3.connect(scratch_db["db"])
    row = conn.execute("SELECT Confidence, Source, Model FROM MediaXREFScene").fetchone()
    conn.close()
    assert row == (0.33, "ai", "places365")


def test_reanalysis_replaces_ai_rows(scratch_db):
    path = make_media_file(scratch_db, "a.jpg")
    db.insert_metadata(path, {"objects": {"dog": 0.8}})
    db.insert_metadata(path, {"objects": {"cat": 0.7}})
    assert [row[0] for row in object_rows(scratch_db["db"], "a.jpg")] == ["cat"]


def test_reanalysis_keeps_user_and_rejected_rows(scratch_db):
    path = make_media_file(scratch_db, "a.jpg")
    db.insert_metadata(path, {"objects": {"cat": 0.7, "hamster": 0.8}})
    set_source(scratch_db["db"], "a.jpg", "cat", "user")
    set_source(scratch_db["db"], "a.jpg", "hamster", "rejected")

    # The model still thinks both are present. Neither edit may be undone.
    db.insert_metadata(path, {"objects": {"cat": 0.9, "hamster": 0.95, "bed": 0.6}})

    rows = {tag: (confidence, source) for tag, confidence, source, _ in object_rows(scratch_db["db"], "a.jpg")}
    assert rows == {"cat": (0.7, "user"), "hamster": (0.8, "rejected"), "bed": (0.6, "ai")}


from utils import tag_policy


@pytest.fixture
def no_overrides(tmp_path, monkeypatch):
    """Default thresholds only, so these tests do not depend on the shipped file."""
    monkeypatch.setattr(tag_policy, "OVERRIDES_PATH", str(tmp_path / "none.json"))
    tag_policy.reload_overrides()
    yield
    tag_policy.reload_overrides()


def test_metadata_shows_confident_tags_and_suggests_the_rest(scratch_db, no_overrides):
    path = make_media_file(scratch_db, "a.jpg")
    db.insert_metadata(path, {"objects": {"cat": 0.61, "bed": 0.9, "chair": 0.36, "balloon": 0.25}})
    meta = db.get_metadata(number("a.jpg"))
    assert meta["objects"] == ["bed", "cat"]
    assert meta["suggestions"] == [
        {"tag": "chair", "confidence": 0.36},
        {"tag": "balloon", "confidence": 0.25},
    ]


def test_user_tags_show_first_and_rejected_tags_vanish(scratch_db, no_overrides):
    path = make_media_file(scratch_db, "a.jpg")
    db.insert_metadata(path, {"objects": {"cat": 0.9, "hamster": 0.95, "chair": 0.3}})
    set_source(scratch_db["db"], "a.jpg", "chair", "user")
    set_source(scratch_db["db"], "a.jpg", "hamster", "rejected")
    meta = db.get_metadata(number("a.jpg"))
    assert meta["objects"] == ["chair", "cat"]
    assert meta["suggestions"] == []


def test_legacy_tags_without_confidence_still_show(scratch_db, no_overrides):
    path = make_media_file(scratch_db, "a.jpg")
    db.insert_metadata(path, {"objects": ["thing"]})
    meta = db.get_metadata(number("a.jpg"))
    assert meta["objects"] == ["thing"]
    assert meta["suggestions"] == []


def test_scenes_use_the_scene_threshold(scratch_db, no_overrides):
    path = make_media_file(scratch_db, "a.jpg")
    db.insert_metadata(path, {"scenes": {"kitchen": 0.25, "office": 0.16}})
    assert db.get_metadata(number("a.jpg"))["scenes"] == ["kitchen"]


def test_common_objects_for_a_face_ignore_hidden_tags(scratch_db, no_overrides):
    path = make_media_file(scratch_db, "a.jpg")
    db.insert_metadata(path, {
        "faces": [{"label": "Person 1", "box": [0, 0, 10, 10], "confidence": 0.9}],
        "objects": {"cat": 0.9, "chair": 0.3, "hamster": 0.95},
    })
    set_source(scratch_db["db"], "a.jpg", "hamster", "rejected")
    assert db.get_common_objects_for_face("Person 1") == ["cat"]


def tag_photo(scratch, name, objects, modified=None, **extra):
    path = make_media_file(scratch, name)
    metadata = {"objects": objects, **extra}
    if modified is not None:
        metadata["timestamp"] = modified
    db.insert_metadata(path, metadata)


def test_search_ranks_by_confidence(scratch_db):
    tag_photo(scratch_db, "weak.jpg", {"dinosaur": 0.26})
    tag_photo(scratch_db, "strong.jpg", {"dinosaur": 0.95})
    tag_photo(scratch_db, "middle.jpg", {"dinosaur": 0.6})
    assert db.search_metadata("dinosaur") == ["strong.jpg", "middle.jpg", "weak.jpg"]


def test_search_puts_user_tags_first_and_skips_rejected(scratch_db):
    tag_photo(scratch_db, "ai.jpg", {"cat": 0.99})
    tag_photo(scratch_db, "mine.jpg", {"cat": 0.3})
    tag_photo(scratch_db, "wrong.jpg", {"cat": 0.9})
    set_source(scratch_db["db"], "mine.jpg", "cat", "user")
    set_source(scratch_db["db"], "wrong.jpg", "cat", "rejected")
    assert db.search_metadata("cat") == ["mine.jpg", "ai.jpg"]


def test_search_includes_legacy_rows(scratch_db):
    tag_photo(scratch_db, "old.jpg", ["cat"])
    assert db.search_metadata("cat") == ["old.jpg"]


def test_ties_break_newest_first(scratch_db):
    tag_photo(scratch_db, "older.jpg", {"cat": 0.8}, modified=1000.0)
    tag_photo(scratch_db, "newer.jpg", {"cat": 0.8}, modified=2000.0)
    assert db.search_metadata("cat") == ["newer.jpg", "older.jpg"]


def test_multi_tag_search_rewards_matching_more_tags(scratch_db):
    tag_photo(scratch_db, "both.jpg", {"cat": 0.6, "bed": 0.6})
    tag_photo(scratch_db, "one.jpg", {"cat": 0.9})
    assert db.search_metadata_any(["cat", "bed"]) == ["both.jpg", "one.jpg"]


def test_search_still_finds_people_scenes_text_and_colors(scratch_db):
    tag_photo(scratch_db, "p.jpg", {}, faces=[{"label": "Alice", "box": [0, 0, 5, 5], "confidence": 0.9}])
    tag_photo(scratch_db, "s.jpg", {}, scenes={"kitchen": 0.3})
    tag_photo(scratch_db, "t.jpg", {}, text=["STOP"])
    tag_photo(scratch_db, "c.jpg", {}, colors=["red"])
    assert db.search_metadata("Alice") == ["p.jpg"]
    assert db.search_metadata("kitchen") == ["s.jpg"]
    # Both score 1.0 and may share a modification second, so order is not pinned.
    assert set(db.search_metadata_any(["STOP", "red"])) == {"t.jpg", "c.jpg"}


@pytest.mark.parametrize("typed", ["Tractor", "TRACTOR", "tractor"])
def test_search_ignores_capitals(scratch_db, typed):
    """Phones start a search with a capital letter."""
    tag_photo(scratch_db, "object.jpg", {"tractor": 0.9})
    tag_photo(scratch_db, "person.jpg", {}, faces=[{"label": "Tractor", "box": [0, 0, 5, 5], "confidence": 0.9}])
    tag_photo(scratch_db, "scene.jpg", {}, scenes={"tractor": 0.9})
    tag_photo(scratch_db, "text.jpg", {}, text=["tractor"])
    tag_photo(scratch_db, "color.jpg", {}, colors=["tractor"])
    assert len(db.search_metadata(typed)) == 5
    assert db.count_tag_matches([typed]) == len(db.tag_match_ids([typed])) == 5


def test_one_tag_under_two_spellings_counts_once(scratch_db):
    tag_photo(scratch_db, "twice.jpg", {"tractor": 0.6}, text=["Tractor"])
    tag_photo(scratch_db, "both.jpg", {"tractor": 0.6, "cat": 0.6})
    assert db.search_metadata_any(["Tractor", "tractor", "cat"]) == ["both.jpg", "twice.jpg"]


def test_a_phrase_finds_photos_whose_text_has_all_of_its_words(scratch_db):
    tag_photo(scratch_db, "sign.jpg", {}, text=["for", "owner", "sale"])
    tag_photo(scratch_db, "store.jpg", {}, text=["sale", "today"])
    assert db.search_metadata("For Sale") == ["sign.jpg"]
    assert db.search_metadata('"sale!"') and len(db.search_metadata('"sale!"')) == 2
    assert db.search_metadata("sale sale") and len(db.search_metadata("sale sale")) == 2


def test_words_too_short_to_be_stored_do_not_spoil_a_phrase(scratch_db):
    tag_photo(scratch_db, "sign.jpg", {}, text=["open", "sunday"])
    assert db.search_metadata("open on sunday") == ["sign.jpg"]
    assert db.search_metadata("on a") == []
    assert db.search_metadata("!!") == []


def test_phrases_of_one_search_are_matched_apart(scratch_db):
    tag_photo(scratch_db, "mixed.jpg", {}, text=["for", "today"])
    tag_photo(scratch_db, "sign.jpg", {}, text=["for", "sale", "open", "today"])
    assert db.search_metadata_any("for sale, open today") == ["sign.jpg"]
    assert db.search_metadata_any("for sale, for sale") == ["sign.jpg"]


def test_text_stored_with_punctuation_is_still_found_as_typed(scratch_db):
    """Photos analyzed by an earlier version."""
    tag_photo(scratch_db, "old.jpg", {}, text=["sale,"])
    assert db.search_metadata("sale,x") == []
    assert db.search_metadata('"sale') == []
    tag_photo(scratch_db, "dash.jpg", {}, text=["#1-rated"])
    assert db.search_metadata("#1-Rated") == ["dash.jpg"]


def test_a_search_may_hold_very_many_tags(scratch_db):
    tag_photo(scratch_db, "sign.jpg", {}, text=["for", "sale"])
    assert db.search_metadata_any([f"tag {i}" for i in range(1500)] + ["for sale"]) == ["sign.jpg"]


def test_search_paginates(scratch_db):
    for i in range(5):
        tag_photo(scratch_db, f"{i}.jpg", {"cat": 0.5 + i / 10})
    assert db.search_metadata("cat", limit=2, offset=1) == ["3.jpg", "2.jpg"]


def test_add_creates_a_user_tag(scratch_db, no_overrides):
    tag_photo(scratch_db, "a.jpg", {"cat": 0.9})
    assert db.set_object_tag(number("a.jpg"), "pet hamster", "add") is True
    assert db.get_metadata(number("a.jpg"))["objects"] == ["pet hamster", "cat"]
    assert ("pet hamster", 1.0, "user", None) in object_rows(scratch_db["db"], "a.jpg")


def test_add_on_an_existing_ai_row_overwrites_its_confidence_and_model(scratch_db, no_overrides):
    """Add always writes 1.0/user/NULL, whether or not a row existed:
    this is what tells add apart from confirm for the model's own suggestion."""
    tag_photo(scratch_db, "a.jpg", {"chair": 0.3}, object_model="yolov8s-world")
    db.set_object_tag(number("a.jpg"), "chair", "add")
    assert object_rows(scratch_db["db"], "a.jpg") == [("chair", 1.0, "user", None)]


def test_confirm_promotes_a_suggestion_and_keeps_its_score(scratch_db, no_overrides):
    tag_photo(scratch_db, "a.jpg", {"chair": 0.36})
    db.set_object_tag(number("a.jpg"), "chair", "confirm")
    assert object_rows(scratch_db["db"], "a.jpg") == [("chair", 0.36, "user", None)]
    assert db.get_metadata(number("a.jpg"))["suggestions"] == []


def test_confirm_on_a_tag_with_no_row_behaves_like_add(scratch_db, no_overrides):
    tag_photo(scratch_db, "a.jpg", {"cat": 0.9})
    db.set_object_tag(number("a.jpg"), "ghost", "confirm")
    assert ("ghost", 1.0, "user", None) in object_rows(scratch_db["db"], "a.jpg")


def test_remove_keeps_existing_confidence_and_model(scratch_db, no_overrides):
    tag_photo(scratch_db, "a.jpg", {"chair": 0.3}, object_model="yolov8s-world")
    db.set_object_tag(number("a.jpg"), "chair", "remove")
    assert object_rows(scratch_db["db"], "a.jpg") == [("chair", 0.3, "rejected", "yolov8s-world")]


def test_remove_rejects_and_survives_reanalysis(scratch_db, no_overrides):
    tag_photo(scratch_db, "a.jpg", {"hamster": 0.8, "cat": 0.9})
    db.set_object_tag(number("a.jpg"), "hamster", "remove")
    db.insert_metadata(make_media_file(scratch_db, "a.jpg"), {"objects": {"hamster": 0.95, "cat": 0.9}})
    assert db.get_metadata(number("a.jpg"))["objects"] == ["cat"]
    assert db.search_metadata("hamster") == []


def test_removing_a_tag_the_model_never_found_blocks_it_later(scratch_db, no_overrides):
    tag_photo(scratch_db, "a.jpg", {"cat": 0.9})
    db.set_object_tag(number("a.jpg"), "dinosaur", "remove")
    db.insert_metadata(make_media_file(scratch_db, "a.jpg"), {"objects": {"dinosaur": 0.99}})
    assert "dinosaur" not in db.get_metadata(number("a.jpg"))["objects"]


def test_rename_tag_keeps_the_decided_row_on_conflict(scratch_db):
    """A rejected row on the old label must survive a rename into a label the
    photo already has an ai row for; the reverse (ai old, decided new) must
    keep the decided new row too."""
    tag_photo(scratch_db, "a.jpg", {"dog": 0.9, "puppy": 0.9})
    db.set_object_tag(number("a.jpg"), "puppy", "remove")
    db.rename_tag("puppy", "dog")
    rows = {tag: (confidence, source) for tag, confidence, source, _ in object_rows(scratch_db["db"], "a.jpg")}
    assert rows == {"dog": (0.9, "rejected")}

    tag_photo(scratch_db, "b.jpg", {"dog": 0.9, "puppy": 0.9})
    db.set_object_tag(number("b.jpg"), "dog", "remove")
    db.rename_tag("puppy", "dog")
    rows = {tag: (confidence, source) for tag, confidence, source, _ in object_rows(scratch_db["db"], "b.jpg")}
    assert rows == {"dog": (0.9, "rejected")}


def test_rename_tag_keeps_target_when_both_are_decided(scratch_db):
    """When both old and target labels have decided rows (user or rejected),
    keep the target row and discard the old row."""
    tag_photo(scratch_db, "a.jpg", {"dog": 0.9, "puppy": 0.8})
    db.set_object_tag(number("a.jpg"), "puppy", "add")
    db.set_object_tag(number("a.jpg"), "dog", "remove")
    db.rename_tag("puppy", "dog")
    rows = {tag: (confidence, source) for tag, confidence, source, _ in object_rows(scratch_db["db"], "a.jpg")}
    assert rows == {"dog": (0.9, "rejected")}

    tag_photo(scratch_db, "b.jpg", {"dog": 0.9, "puppy": 0.8})
    db.set_object_tag(number("b.jpg"), "puppy", "remove")
    db.set_object_tag(number("b.jpg"), "dog", "add")
    db.rename_tag("puppy", "dog")
    rows = {tag: (confidence, source) for tag, confidence, source, _ in object_rows(scratch_db["db"], "b.jpg")}
    assert rows == {"dog": (1.0, "user")}


def test_unknown_photo_returns_false(scratch_db):
    assert db.set_object_tag(number("missing.jpg"), "cat", "add") is False


def test_unknown_action_raises(scratch_db):
    tag_photo(scratch_db, "a.jpg", {"cat": 0.9})
    with pytest.raises(ValueError):
        db.set_object_tag(number("a.jpg"), "cat", "delete")


@pytest.mark.slow
def test_tags_endpoint(scratch_db, no_overrides, monkeypatch):
    """Importing the app is slow, so this stays with the other slow API tests."""
    from fastapi.testclient import TestClient
    from analyzer.registry import models

    def refuse(name, timeout=None):
        raise TimeoutError(f"{name} deliberately withheld")

    monkeypatch.setattr(models, "get", refuse)
    import backend.api as api

    tag_photo(scratch_db, "a.jpg", {"cat": 0.9})
    client = TestClient(api.app)

    ok = client.post("/tags", json={"media_id": number("a.jpg"), "tag": " pet  hamster ", "action": "add"})
    assert ok.status_code == 200 and ok.json() == {"ok": True}
    assert "pet hamster" in db.get_metadata(number("a.jpg"))["objects"]

    assert client.post("/tags", json={"media_id": number("a.jpg"), "tag": "cat", "action": "delete"}).status_code == 400
    assert client.post("/tags", json={"media_id": number("a.jpg"), "tag": "   ", "action": "add"}).status_code == 400
    assert client.post("/tags", json={"media_id": 999, "tag": "cat", "action": "add"}).status_code == 404


@pytest.mark.slow
def test_tags_endpoint_rejects_non_json_content_type(scratch_db, no_overrides, monkeypatch):
    """A cross-site HTML form cannot set Content-Type to application/json, so
    requiring it here forces a CORS preflight that this app never answers."""
    from fastapi.testclient import TestClient
    from analyzer.registry import models

    def refuse(name, timeout=None):
        raise TimeoutError(f"{name} deliberately withheld")

    monkeypatch.setattr(models, "get", refuse)
    import backend.api as api

    tag_photo(scratch_db, "a.jpg", {"cat": 0.9})
    client = TestClient(api.app)

    body = '{"media_id": %d, "tag": "dog", "action": "remove"}' % number("a.jpg")
    res = client.post("/tags", content=body, headers={"Content-Type": "text/plain"})
    assert res.status_code == 415
    assert [r[0] for r in object_rows(scratch_db["db"], "a.jpg")] == ["cat"]

    res = client.post("/tags", content=body,
                       headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert res.status_code == 415
    assert [r[0] for r in object_rows(scratch_db["db"], "a.jpg")] == ["cat"]

    # A charset parameter on the real media type must still be accepted.
    ok = client.post("/tags", content=body, headers={"Content-Type": "application/json; charset=utf-8"})
    assert ok.status_code == 200


@pytest.mark.slow
def test_tags_endpoint_rejects_bad_bodies(scratch_db, no_overrides, monkeypatch):
    from fastapi.testclient import TestClient
    from analyzer.registry import models

    def refuse(name, timeout=None):
        raise TimeoutError(f"{name} deliberately withheld")

    monkeypatch.setattr(models, "get", refuse)
    import backend.api as api

    tag_photo(scratch_db, "a.jpg", {"cat": 0.9})
    client = TestClient(api.app)
    headers = {"Content-Type": "application/json"}

    # Missing or non-object JSON body.
    assert client.post("/tags", content="", headers=headers).status_code == 400
    assert client.post("/tags", content="not json", headers=headers).status_code == 400
    assert client.post("/tags", content="[]", headers=headers).status_code == 400
    assert client.post("/tags", content="null", headers=headers).status_code == 400

    # A list must not reach the database or leak internals.
    res = client.post("/tags", json={"media_id": [1], "tag": "cat", "action": "add"})
    assert res.status_code == 400
    assert res.json()["error"] == "media_id must be a whole number"
