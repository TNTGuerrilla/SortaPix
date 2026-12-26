import sqlite3

import pytest

from database import db, stack_store


@pytest.fixture
def scratch_db(tmp_path, monkeypatch):
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    database = tmp_path / "metadata.db"
    monkeypatch.setattr(db, "DB_PATH", str(database))
    monkeypatch.setattr(db, "PERMANENT_MEDIA_DIR", str(media_dir))
    db.init_db()
    return {"db": str(database), "media": media_dir}


def add(name, modified=1000.0):
    conn = sqlite3.connect(db.DB_PATH)
    cur = conn.execute("INSERT INTO Media (Path, Modified, Size) VALUES (?, ?, 1)", (name, modified))
    conn.commit()
    media_id = cur.lastrowid
    conn.close()
    return media_id


def stack_ids():
    conn = sqlite3.connect(db.DB_PATH)
    rows = dict(conn.execute("SELECT ID, Stack_ID FROM Media").fetchall())
    conn.close()
    return rows


def test_schema_has_stack_columns_and_link_table(scratch_db):
    conn = sqlite3.connect(db.DB_PATH)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(Media)")}
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert {"Perceptual_Hash", "Stack_ID", "Stack_Linked"} <= columns
    assert "StackLink" in tables


def test_auto_links_form_a_stack_and_mark_the_media_linked(scratch_db):
    a, b = add("a.jpg"), add("b.jpg")
    assert stack_store.replace_auto_links(b, [(a, "copy", 0.98)], None)
    assert stack_ids() == {a: a, b: a}
    conn = sqlite3.connect(db.DB_PATH)
    assert conn.execute("SELECT Stack_Linked FROM Media WHERE ID = ?", (b,)).fetchone()[0] == ""
    conn.close()


def test_replacing_links_splits_a_stack(scratch_db):
    a, b, c = add("a.jpg"), add("b.jpg"), add("c.jpg")
    stack_store.replace_auto_links(b, [(a, "copy", 0.98), (c, "copy", 0.97)], None)
    assert set(stack_ids().values()) == {a}
    stack_store.replace_auto_links(b, [(a, "copy", 0.98)], None)
    assert stack_ids() == {a: a, b: a, c: None}


def test_burst_links_of_another_model_survive_a_relink(scratch_db):
    a, b = add("a.jpg"), add("b.jpg")
    stack_store.replace_auto_links(b, [(a, "burst", 0.97)], "old-model")
    stack_store.replace_auto_links(b, [], "new-model")
    assert stack_ids() == {a: a, b: a}


def test_links_to_missing_media_are_dropped(scratch_db):
    a = add("a.jpg")
    assert stack_store.replace_auto_links(a, [(999, "copy", 0.99)], None)
    assert stack_ids() == {a: None}


def test_replace_for_a_missing_media_returns_false(scratch_db):
    assert stack_store.replace_auto_links(999, [], None) is False


def test_remove_from_stack_keeps_the_rest_and_is_permanent(scratch_db):
    a, b, c = add("a.jpg"), add("b.jpg"), add("c.jpg")
    stack_store.replace_auto_links(b, [(a, "copy", 0.98), (c, "copy", 0.97)], None)
    assert stack_store.remove_from_stack(c)
    assert stack_ids() == {a: a, b: a, c: None}
    # A new photo linking to both must not pull c back in.
    d = add("d.jpg")
    stack_store.replace_auto_links(d, [(a, "copy", 0.99), (c, "copy", 0.99)], None)
    ids = stack_ids()
    assert ids[c] is None or ids[c] != ids[a]


def test_unstack_all_separates_every_member(scratch_db):
    a, b, c = add("a.jpg"), add("b.jpg"), add("c.jpg")
    stack_store.replace_auto_links(b, [(a, "copy", 0.98), (c, "copy", 0.97)], None)
    assert stack_store.unstack_all(a)
    assert set(stack_ids().values()) == {None}


def test_stack_together_merges_stacks_and_clears_apart(scratch_db):
    a, b, c = add("a.jpg"), add("b.jpg"), add("c.jpg")
    stack_store.replace_auto_links(b, [(a, "copy", 0.98)], None)
    stack_store.remove_from_stack(b)
    stack_store.stack_together([a, b, c])
    assert set(stack_ids().values()) == {a}


def test_stack_together_needs_two_existing_media(scratch_db):
    a = add("a.jpg")
    with pytest.raises(ValueError):
        stack_store.stack_together([a, 999])


def test_stack_members_are_listed_earliest_first(scratch_db):
    late, early = add("late.jpg", 2000.0), add("early.jpg", 1000.0)
    stack_store.replace_auto_links(late, [(early, "copy", 0.98)], None)
    assert [m["id"] for m in stack_store.stack_members(late)] == [early, late]
    lone = add("lone.jpg")
    assert stack_store.stack_members(lone) == [{"id": lone, "name": "lone.jpg", "video": False}]
    assert stack_store.stack_members(999) == []


def test_deleting_a_media_rebuilds_its_former_stack(scratch_db):
    a, b, c = add("a.jpg"), add("b.jpg"), add("c.jpg")
    # b is the bridge between a and c.
    stack_store.replace_auto_links(b, [(a, "copy", 0.98), (c, "copy", 0.97)], None)
    (scratch_db["media"] / "b.jpg").write_bytes(b"x")
    db.delete_metadata("b.jpg")
    assert stack_ids() == {a: None, c: None}


def test_remove_first_of_stack_these_keeps_the_rest(scratch_db):
    """Stack these writes together links as a star from the lowest id.
    Removing that hub must leave the other members stacked."""
    a, b, c, d = add("a.jpg"), add("b.jpg"), add("c.jpg"), add("d.jpg")
    stack_store.stack_together([a, b, c, d])
    assert set(stack_ids().values()) == {a}
    assert stack_store.remove_from_stack(a)
    assert stack_ids() == {a: None, b: b, c: b, d: b}
    # The chain is user intent: it stays after the removed photo is gone.
    conn = sqlite3.connect(db.DB_PATH)
    kinds = {(r[0], r[1]): r[2] for r in conn.execute("SELECT Media_A, Media_B, Kind FROM StackLink")}
    conn.close()
    assert kinds[(b, c)] == "together" and kinds[(b, d)] == "together"


def test_remove_a_middle_member_keeps_apart_intact(scratch_db):
    a, b, c = add("a.jpg"), add("b.jpg"), add("c.jpg")
    stack_store.stack_together([a, b, c])
    assert stack_store.remove_from_stack(b)
    assert stack_ids() == {a: a, b: None, c: a}


def test_cleanup_invalid_paths_rebuilds_the_former_stack(scratch_db):
    a, c = add("a.jpg"), add("c.jpg")
    bridge = add(r"..\bridge.jpg")
    stack_store.replace_auto_links(bridge, [(a, "copy", 0.98), (c, "copy", 0.97)], None)
    assert set(stack_ids().values()) == {a}
    db.cleanup_invalid_paths()
    assert stack_ids() == {a: None, c: None}


def failing_rebuild(conn, seeds):
    raise RuntimeError("rebuild failed")


def test_delete_and_rebuild_are_one_transaction(scratch_db, monkeypatch):
    """A failed rebuild must not leave the media deleted with its former
    stack still pointing at it."""
    a, b, c = add("a.jpg"), add("b.jpg"), add("c.jpg")
    stack_store.replace_auto_links(b, [(a, "copy", 0.98), (c, "copy", 0.97)], None)
    monkeypatch.setattr(stack_store, "_rebuild", failing_rebuild)
    with pytest.raises(RuntimeError):
        db.delete_metadata("b.jpg")
    assert stack_ids() == {a: a, b: a, c: a}


def test_cleanup_delete_and_rebuild_are_one_transaction(scratch_db, monkeypatch):
    a, c = add("a.jpg"), add("c.jpg")
    bridge = add(r"..\bridge.jpg")
    stack_store.replace_auto_links(bridge, [(a, "copy", 0.98), (c, "copy", 0.97)], None)
    monkeypatch.setattr(stack_store, "_rebuild", failing_rebuild)
    with pytest.raises(RuntimeError):
        db.cleanup_invalid_paths()
    assert stack_ids() == {a: a, c: a, bridge: a}


def test_chain_pulls_in_a_non_mate_partner_and_evicts_a_member(scratch_db):
    """P=1, M=2, Q=3, R=4. The user separated Q from R, then stacked P+M,
    P+R, and M+Q (Q stays out: apart with R). Removing M must leave P and R
    stacked; Q was never in this stack."""
    p, m, q, r = add("p.jpg"), add("m.jpg"), add("q.jpg"), add("r.jpg")
    stack_store.stack_together([q, r])
    assert stack_store.remove_from_stack(q)
    stack_store.stack_together([p, m])
    stack_store.stack_together([p, r])
    stack_store.stack_together([m, q])
    before = stack_ids()
    assert before[p] == before[m] == before[r] == p and before[q] is None
    assert stack_store.remove_from_stack(m)
    after = stack_ids()
    assert after[p] == after[r] == p, after
    assert after[q] is None, after
