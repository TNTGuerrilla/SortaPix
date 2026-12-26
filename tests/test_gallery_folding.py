import sqlite3

import pytest

from backend import gallery
from database import db, stack_store


@pytest.fixture
def scratch_db(tmp_path, monkeypatch):
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "metadata.db"))
    monkeypatch.setattr(db, "PERMANENT_MEDIA_DIR", str(media_dir))
    db.init_db()
    return media_dir


def add(name, modified):
    conn = sqlite3.connect(db.DB_PATH)
    cur = conn.execute("INSERT INTO Media (Path, Modified, Size) VALUES (?, ?, 1)", (name, modified))
    conn.commit()
    media_id = cur.lastrowid
    conn.close()
    return media_id


def stack(*ids):
    stack_store.stack_together(list(ids))


HOME = "SELECT ID AS Media_ID, Modified, 0.0 AS Score FROM Media"


def names(items):
    return [item["name"] for item in items]


def test_a_stack_is_one_tile_shown_by_its_earliest_member(scratch_db):
    b1, b2, b3 = add("b1.jpg", 100.0), add("b2.jpg", 101.0), add("b3.jpg", 102.0)
    other = add("other.jpg", 500.0)
    stack(b1, b2, b3)
    tiles = stack_store.fold_page(HOME, [])
    assert names(tiles) == ["other.jpg", "b1.jpg"]
    assert names(tiles[1]["stack"]) == ["b2.jpg", "b3.jpg"]
    assert tiles[0]["stack"] == []
    assert stack_store.count_tiles(HOME, []) == 2


def test_paging_counts_tiles_so_a_stack_never_splits(scratch_db):
    ids = [add(f"p{i}.jpg", float(i)) for i in range(5)]
    stack(ids[0], ids[1], ids[2])
    first = stack_store.fold_page(HOME, [], limit=2, offset=0)
    second = stack_store.fold_page(HOME, [], limit=2, offset=2)
    assert names(first) == ["p4.jpg", "p3.jpg"]
    assert names(second) == ["p0.jpg"]
    assert names(second[0]["stack"]) == ["p1.jpg", "p2.jpg"]


def test_only_members_in_the_view_fold(scratch_db):
    a, b, c = add("a.jpg", 1.0), add("b.jpg", 2.0), add("c.jpg", 3.0)
    stack(a, b, c)
    view = "SELECT ID AS Media_ID, Modified, 0.0 AS Score FROM Media WHERE ID IN (?, ?)"
    tiles = stack_store.fold_page(view, [b, c])
    assert tiles == [{"id": b, "name": "b.jpg", "video": False, "modified": 2.0,
                      "stack": [{"id": c, "name": "c.jpg", "video": False}]}]


def test_score_order_uses_the_best_member(scratch_db):
    a, b, c = add("a.jpg", 1.0), add("b.jpg", 2.0), add("c.jpg", 3.0)
    stack(a, b)
    view = ("SELECT ID AS Media_ID, Modified, "
            "CASE ID WHEN ? THEN 0.9 WHEN ? THEN 0.1 ELSE 0.5 END AS Score FROM Media")
    tiles = stack_store.fold_page(view, [b, a], order="score")
    assert names(tiles) == ["a.jpg", "c.jpg"]


def test_fold_ids_keeps_rank_order_and_excludes_keys(scratch_db):
    a, b, c = add("a.jpg", 1.0), add("b.jpg", 2.0), add("c.jpg", 3.0)
    stack(a, b)
    tiles = stack_store.fold_ids([c, b, a])
    assert [(t["name"], names(t["stack"])) for t in tiles] == [("c.jpg", []), ("a.jpg", ["b.jpg"])]
    blocked = stack_store.stack_keys([a])
    assert names(stack_store.fold_ids([c, b], exclude_keys=blocked)) == ["c.jpg"]


def test_consecutive_tiles_with_one_label_share_a_group():
    tiles = [{"id": 1, "day": "a"}, {"id": 2, "day": "a"}, {"id": 3, "day": "b"}]
    assert gallery.group_tiles(tiles, lambda tile: tile["day"], is_album=True) == [
        {"date": "a", "tiles": tiles[:2], "is_album": True}, {"date": "b", "tiles": tiles[2:], "is_album": True}]


def test_person_pages_fold_and_group_by_day(scratch_db):
    a, b = add("a.jpg", 1_600_000_000.0), add("b.jpg", 1_600_000_001.0)
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute("INSERT INTO Person (Description) VALUES ('Carol')")
    pid = conn.execute("SELECT ID FROM Person WHERE Description = 'Carol'").fetchone()[0]
    for m in (a, b):
        conn.execute("INSERT INTO MediaXREFPerson (Media_ID_FKey, Person_ID_FKey) VALUES (?, ?)", (m, pid))
    conn.commit()
    conn.close()
    stack(a, b)
    groups = gallery.person_groups("Carol", 50, 0)
    assert len(groups) == 1 and names(groups[0]["tiles"]) == ["a.jpg"]
    assert names(groups[0]["tiles"][0]["stack"]) == ["b.jpg"]
    assert groups[0]["person_name"] == "Carol"
    assert groups[0]["date"] != "Unknown"


def test_tag_search_folds_stacks_and_looks_like_excludes_them(scratch_db, monkeypatch):
    """Through the real tag CTE: a stack with tagged members is one Tagged
    tile shown by its earliest tagged member, paging counts tiles, and
    Looks like leaves out every member of a stack that is under Tagged."""
    from analyzer import embeddings, semantic_index
    from backend import search

    a, b, c = add("a.jpg", 1000.0), add("b.jpg", 1001.0), add("c.jpg", 1002.0)
    d, e = add("d.jpg", 5000.0), add("e.jpg", 6000.0)
    stack(a, b, c)
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute("INSERT INTO Object (Description) VALUES ('cat')")
    for m in (b, c, d):
        conn.execute("INSERT INTO MediaXREFObject (Media_ID_FKey, Object_ID_FKey) VALUES (?, 1)", (m,))
    conn.commit()
    conn.close()

    assert search.tag_count("cat") == 2
    page = search.tag_results("cat", 50, 0)
    assert sorted(names(page)) == ["b.jpg", "d.jpg"]
    # Only the tagged members fold: untagged a is not in the Tagged view.
    assert {t["name"]: names(t["stack"]) for t in page} == {"b.jpg": ["c.jpg"], "d.jpg": []}
    assert search.tag_results("cat", 1, 1)[0]["name"] in ("b.jpg", "d.jpg")
    assert {search.tag_results("cat", 1, 0)[0]["name"], search.tag_results("cat", 1, 1)[0]["name"]} == \
        {"b.jpg", "d.jpg"}

    class FakeIndex:
        def search(self, model, vector, probabilities, exclude):
            return [a, e, b]

    monkeypatch.setattr(embeddings, "active_model_name", lambda: "m")
    monkeypatch.setattr(embeddings, "text_model", lambda: {"name": "m"})
    monkeypatch.setattr(embeddings, "embed_text", lambda text, loaded: [1.0])
    monkeypatch.setattr(semantic_index, "index", FakeIndex())
    looks = search.description_results("cat", search.tag_ids("cat"))
    assert names(looks) == ["e.jpg"]
