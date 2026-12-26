"""Custom tag storage and application. Every test uses a scratch database."""
import os
import sqlite3

import numpy as np
import pytest

from conftest import at
from database import db, folders


@pytest.fixture
def scratch_db(tmp_path, monkeypatch):
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    database = tmp_path / "metadata.db"
    monkeypatch.setattr(db, "DB_PATH", str(database))
    db.init_db()
    folders.add(media_dir)
    return {"db": str(database), "media": media_dir}


def add_media(scratch, name, objects=None, model="yoloe-26s"):
    path = scratch["media"] / name
    path.write_bytes(b"x" * 2048)
    db.insert_metadata(str(path), {"objects": objects or {}, "object_model": model})
    return db.media_id_for_path(at(name))


def number(name):
    return db.media_id_for_path(at(name))


def rows(scratch, tag):
    conn = sqlite3.connect(scratch["db"])
    found = conn.execute("""
        SELECT M.Path, X.Confidence, X.Source, X.Model, X.Detector_Confidence, X.Detector_Model
        FROM MediaXREFObject X JOIN Object O ON X.Object_ID_FKey = O.ID
        JOIN Media M ON X.Media_ID_FKey = M.ID
        WHERE O.Description = ? ORDER BY M.Path
    """, (tag,)).fetchall()
    conn.close()
    return [(os.path.basename(path), *rest) for path, *rest in found]


def test_detector_rows_record_their_own_score(scratch_db):
    add_media(scratch_db, "a.jpg", {"hamster": 0.4})
    assert rows(scratch_db, "hamster") == [("a.jpg", 0.4, "ai", "yoloe-26s", 0.4, "yoloe-26s")]


def test_custom_tag_crud_round_trip(scratch_db):
    tag_id = db.create_custom_tag("koozie", "a foam sleeve on a drink can")
    with pytest.raises(ValueError):
        db.create_custom_tag("koozie", "again")
    db.update_custom_tag(tag_id, threshold=1.5, phrase_vector=np.array([3.0, 4.0], np.float32),
                         model="m", text_mean=0.1, text_std=0.2, stats_media_count=10)
    tag = db.get_custom_tag(tag_id)
    assert tag["name"] == "koozie" and tag["threshold"] == 1.5 and tag["stats_media_count"] == 10
    assert tag["phrase_vector"].astype(np.float32) == pytest.approx([0.6, 0.8], abs=1e-3)
    assert db.get_custom_tag_by_name("koozie")["id"] == tag_id
    assert [t["name"] for t in db.list_custom_tags()] == ["koozie"]
    db.update_custom_tag(tag_id, phrase_vector=None)
    assert db.get_custom_tag(tag_id)["phrase_vector"] is None
    with pytest.raises(ValueError):
        db.update_custom_tag(tag_id, name="nope")
    db.delete_custom_tag(tag_id)
    assert db.get_custom_tag(tag_id) is None


def test_examples_round_trip_and_cascade(scratch_db):
    media = add_media(scratch_db, "a.jpg")
    tag_id = db.create_custom_tag("koozie", "koozie")
    ex = db.add_custom_tag_example(tag_id, media, [1, 2, 30, 40], "m", np.array([1.0, 0.0], np.float32))
    [found] = db.list_custom_tag_examples(tag_id)
    assert found["id"] == ex and found["path"] == at("a.jpg") and found["box"] == [1, 2, 30, 40]
    db.update_custom_tag_example_vector(ex, "m2", np.array([0.0, 1.0], np.float32))
    assert db.list_custom_tag_examples(tag_id)[0]["model"] == "m2"
    db.delete_metadata(at("a.jpg"))  # deleting the photo removes its example
    assert db.list_custom_tag_examples(tag_id) == []
    ex2 = db.add_custom_tag_example(tag_id, add_media(scratch_db, "b.jpg"), [0, 0, 9, 9], "m",
                                    np.array([1.0, 0.0], np.float32))
    assert db.delete_custom_tag_example(ex2) == tag_id
    assert db.delete_custom_tag_example(ex2) is None


def test_load_media_embeddings_is_one_media_only(scratch_db):
    a, b = add_media(scratch_db, "a.jpg"), add_media(scratch_db, "b.jpg")
    db.store_embeddings_by_id(a, "m", [(0.0, np.array([1.0, 0.0], np.float32)), (5.0, np.array([0.0, 1.0], np.float32))])
    db.store_embeddings_by_id(b, "m", [(0.0, np.array([1.0, 1.0], np.float32))])
    ids, secs, matrix = db.load_media_embeddings(a, "m")
    assert ids.tolist() == [a, a] and secs.tolist() == [0.0, 5.0] and matrix.shape == (2, 2)
    assert db.load_media_embeddings(a, "other")[2] is None


def test_apply_writes_above_the_floor_and_keeps_the_higher_score(scratch_db):
    a = add_media(scratch_db, "a.jpg", {"hamster": 0.4})
    b = add_media(scratch_db, "b.jpg", {"hamster": 0.9})
    c = add_media(scratch_db, "c.jpg")
    d = add_media(scratch_db, "d.jpg")
    db.apply_custom_tag("hamster", "custom:m", {a: 0.8, b: 0.6, c: 0.7, d: 0.1})
    assert rows(scratch_db, "hamster") == [
        ("a.jpg", 0.8, "ai", "custom:m", 0.4, "yoloe-26s"),   # custom won
        ("b.jpg", 0.9, "ai", "yoloe-26s", 0.9, "yoloe-26s"),  # detector kept
        ("c.jpg", 0.7, "ai", "custom:m", None, None),         # custom alone
    ]                                                          # d below the floor


def test_reapply_withdraws_and_restores_the_detector(scratch_db):
    a = add_media(scratch_db, "a.jpg", {"hamster": 0.4})
    c = add_media(scratch_db, "c.jpg")
    db.apply_custom_tag("hamster", "custom:m", {a: 0.8, c: 0.7})
    db.apply_custom_tag("hamster", "custom:m", {a: 0.2, c: 0.05})
    assert rows(scratch_db, "hamster") == [("a.jpg", 0.4, "ai", "yoloe-26s", 0.4, "yoloe-26s")]


def insert_pre_c2_row(scratch, media_id, tag, confidence, model):
    """A detector row from an older schema: Detector_Confidence and Detector_Model NULL."""
    conn = sqlite3.connect(scratch["db"])
    object_id = db.get_or_create_id(conn.cursor(), "Object", tag)
    conn.execute("""
        INSERT INTO MediaXREFObject (Media_ID_FKey, Object_ID_FKey, Confidence, Source, Model)
        VALUES (?, ?, ?, 'ai', ?)
    """, (media_id, object_id, confidence, model))
    conn.commit()
    conn.close()


def test_startup_backfills_detector_columns_on_pre_c2_rows(scratch_db):
    a = add_media(scratch_db, "a.jpg")
    b = add_media(scratch_db, "b.jpg")
    insert_pre_c2_row(scratch_db, a, "hamster", 0.3, "yolo-old")
    insert_pre_c2_row(scratch_db, b, "hamster", 0.7, "custom:m")  # a custom-only row
    db.init_db()
    db.init_db()  # runs on every start; must stay correct when repeated
    assert rows(scratch_db, "hamster") == [
        ("a.jpg", 0.3, "ai", "yolo-old", 0.3, "yolo-old"),
        ("b.jpg", 0.7, "ai", "custom:m", None, None),  # never mistaken for a detector row
    ]


def test_pre_c2_detector_row_survives_repeated_reapply(scratch_db):
    a = add_media(scratch_db, "a.jpg")
    insert_pre_c2_row(scratch_db, a, "hamster", 0.3, "yolo-old")
    db.init_db()
    db.apply_custom_tag("hamster", "custom:m", {a: 0.8})   # custom overrides the old row
    db.apply_custom_tag("hamster", "custom:m", {a: 0.05})  # withdrawn: the old row comes back
    db.apply_custom_tag("hamster", "custom:m", {a: 0.05})
    assert rows(scratch_db, "hamster") == [("a.jpg", 0.3, "ai", "yolo-old", 0.3, "yolo-old")]


def test_user_decisions_are_never_touched(scratch_db):
    a = add_media(scratch_db, "a.jpg")
    b = add_media(scratch_db, "b.jpg")
    db.set_object_tag(number("a.jpg"), "hamster", "remove")
    db.set_object_tag(number("b.jpg"), "hamster", "add")
    db.apply_custom_tag("hamster", "custom:m", {a: 0.99, b: 0.2})
    got = {path: source for path, _, source, *_ in rows(scratch_db, "hamster")}
    assert got == {"a.jpg": "rejected", "b.jpg": "user"}


def test_scoped_apply_leaves_other_media_alone(scratch_db):
    a, b = add_media(scratch_db, "a.jpg"), add_media(scratch_db, "b.jpg")
    db.apply_custom_tag("koozie", "custom:m", {a: 0.8, b: 0.8})
    db.apply_custom_tag("koozie", "custom:m", {a: 0.05}, media_ids=[a])
    assert [r[0] for r in rows(scratch_db, "koozie")] == ["b.jpg"]


def test_apply_skips_media_that_no_longer_exist(scratch_db):
    a = add_media(scratch_db, "a.jpg")
    db.apply_custom_tag("koozie", "custom:m", {a: 0.8, 999: 0.9})
    assert [r[0] for r in rows(scratch_db, "koozie")] == ["a.jpg"]


def test_scoped_apply_never_reads_the_whole_media_table(scratch_db, monkeypatch):
    a = add_media(scratch_db, "a.jpg")
    statements = []
    real_connect = db._connect

    def traced():
        conn = real_connect()
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(db, "_connect", traced)
    db.apply_custom_tag("koozie", "custom:m", {a: 0.8}, media_ids=[a])
    assert not [s for s in statements if "FROM Media" in s and "WHERE" not in s.split("FROM Media", 1)[1]]
    assert [r[0] for r in rows(scratch_db, "koozie")] == ["a.jpg"]


def test_apply_for_a_deleted_tag_writes_nothing(scratch_db):
    """score_media may have read the tag list just before the tag was deleted."""
    a = add_media(scratch_db, "a.jpg", {"koozie": 0.3})
    tag_id = db.create_custom_tag("koozie", "koozie")
    db.apply_custom_tag("koozie", "custom:m", {a: 0.8}, tag_id=tag_id)
    assert rows(scratch_db, "koozie")[0][1] == 0.8
    assert db.delete_custom_tag(tag_id) is True
    assert db.get_custom_tag(tag_id) is None
    assert rows(scratch_db, "koozie") == [("a.jpg", 0.3, "ai", "yoloe-26s", 0.3, "yoloe-26s")]
    db.apply_custom_tag("koozie", "custom:m", {a: 0.9}, media_ids=[a], tag_id=tag_id)
    assert rows(scratch_db, "koozie") == [("a.jpg", 0.3, "ai", "yoloe-26s", 0.3, "yoloe-26s")]
    assert db.delete_custom_tag(tag_id) is False


def test_renaming_a_name_renames_its_custom_tag_too(scratch_db):
    """rename_tag (people rename and merge) renames an Object of the same
    name; a custom tag of that name must follow, or its rows are orphaned."""
    a = add_media(scratch_db, "a.jpg")
    tag_id = db.create_custom_tag("farmall", "farmall")
    db.apply_custom_tag("farmall", "custom:m", {a: 0.8}, tag_id=tag_id)
    db.rename_tag("farmall", "tractor")
    assert db.get_custom_tag(tag_id)["name"] == "tractor"
    assert db.delete_custom_tag(tag_id)
    assert rows(scratch_db, "tractor") == []  # withdrawn under the new name, nothing orphaned


def test_renaming_onto_another_custom_tag_leaves_both_tags_alone(scratch_db):
    a = add_media(scratch_db, "a.jpg")
    first = db.create_custom_tag("farmall", "farmall")
    second = db.create_custom_tag("tractor", "tractor")
    db.apply_custom_tag("farmall", "custom:m", {a: 0.8}, tag_id=first)
    db.rename_tag("farmall", "tractor")
    assert db.get_custom_tag(first)["name"] == "farmall"
    assert db.get_custom_tag(second)["name"] == "tractor"
    assert [r[0] for r in rows(scratch_db, "farmall")] == ["a.jpg"]


def reanalyze(scratch, name, objects, model="yoloe-26s"):
    db.insert_metadata(str(scratch["media"] / name), {"objects": objects, "object_model": model})


def test_reanalysis_keeps_custom_rows_when_nothing_rescores_them(scratch_db):
    """With description search off, no scoring pass follows a re-analysis."""
    a = add_media(scratch_db, "a.jpg", {"hamster": 0.4, "koozie": 0.9})
    db.apply_custom_tag("hamster", "custom:m", {a: 0.8})
    db.apply_custom_tag("dually", "custom:m", {a: 0.7})
    db.apply_custom_tag("koozie", "custom:m", {a: 0.6})
    reanalyze(scratch_db, "a.jpg", {"hamster": 0.5, "koozie": 0.3})
    assert rows(scratch_db, "hamster") == [("a.jpg", 0.8, "ai", "custom:m", 0.5, "yoloe-26s")]
    assert rows(scratch_db, "dually") == [("a.jpg", 0.7, "ai", "custom:m", None, None)]
    # koozie's custom score had lost to the detector, so it had no row of its own to keep.
    assert rows(scratch_db, "koozie") == [("a.jpg", 0.3, "ai", "yoloe-26s", 0.3, "yoloe-26s")]
    db.apply_custom_tag("hamster", "custom:m", {})  # a later withdrawal restores the new detector score
    assert rows(scratch_db, "hamster") == [("a.jpg", 0.5, "ai", "yoloe-26s", 0.5, "yoloe-26s")]


def test_object_tag_rows_and_media_lookup(scratch_db):
    a = add_media(scratch_db, "a.jpg", {"cat": 0.7})
    assert db.object_tag_rows("cat") == [(a, 0.7, "ai")]
    assert db.media_id_for_path(at("missing.jpg")) is None


# The workflow, with fake embeddings: vectors in 2 dimensions so answers are obvious.
from analyzer import custom_tags, embeddings


@pytest.fixture
def fake_models(monkeypatch):
    """A fake loaded model named "m": image and text embeddings from a lookup."""
    text_vectors = {}
    image = {"name": "m"}
    text = {"name": "m"}
    monkeypatch.setattr(embeddings, "active_model_name", lambda: "m")
    monkeypatch.setattr(embeddings, "image_model_if_ready", lambda: image)
    monkeypatch.setattr(embeddings, "text_model", lambda wait=False: text)
    monkeypatch.setattr(embeddings, "embed_text", lambda t, loaded=None: text_vectors[t])
    monkeypatch.setattr(embeddings, "embed_image",
                        lambda image_bgr, loaded=None: np.array([0.0, 1.0], np.float32))
    return text_vectors


def library(scratch, vectors, start=0):
    """Media named <start>.jpg, <start+1>.jpg ... with one embedding each."""
    ids = []
    for i, vector in enumerate(vectors, start):
        media = add_media(scratch, f"{i}.jpg")
        db.store_embeddings_by_id(media, "m", [(0.0, np.asarray(vector, np.float32))])
        ids.append(media)
    return ids


def test_create_embeds_the_phrase_with_the_query_template(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    tag_id = custom_tags.create_tag(" koozie ")
    tag = db.get_custom_tag(tag_id)
    assert tag["name"] == "koozie" and tag["phrase"] == "koozie" and tag["model"] == "m"
    with pytest.raises(ValueError):
        custom_tags.create_tag("red, white")  # commas cannot be searched


def test_a_new_tag_takes_the_spelling_of_an_existing_detector_tag(scratch_db, fake_models):
    fake_models["a photo of tractor."] = np.array([1.0, 0.0], np.float32)
    add_media(scratch_db, "a.jpg", {"tractor": 0.9})
    tag_id = custom_tags.create_tag("Tractor")
    assert db.get_custom_tag(tag_id)["name"] == "tractor"  # combines with the detector's tag


def test_tag_names_are_unique_whatever_the_case(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    custom_tags.create_tag("koozie")
    with pytest.raises(db.DuplicateTagError):
        custom_tags.create_tag("KOOZIE")


def test_an_example_reuses_a_tag_whatever_the_case(scratch_db, fake_models):
    import cv2

    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    library(scratch_db, [[1, 0]])
    cv2.imwrite(str(scratch_db["media"] / "0.jpg"), np.full((64, 64, 3), 100, np.uint8))
    tag_id = custom_tags.create_tag("koozie")
    assert custom_tags.add_example("Koozie", number("0.jpg"), [4, 4, 40, 40]) == tag_id
    assert db.object_tag_rows("koozie")[0][2] == "user"
    assert db.object_tag_rows("Koozie") == []


def test_an_example_reuses_a_tag_created_by_a_concurrent_request(scratch_db, fake_models, monkeypatch):
    import cv2

    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    library(scratch_db, [[1, 0]])
    cv2.imwrite(str(scratch_db["media"] / "0.jpg"), np.full((64, 64, 3), 100, np.uint8))
    tag_id = custom_tags.create_tag("koozie")
    real_lookup = db.get_custom_tag_by_name
    calls = []

    def lookup_before_the_other_request_committed(name):
        calls.append(name)
        return None if len(calls) == 1 else real_lookup(name)

    monkeypatch.setattr(db, "get_custom_tag_by_name", lookup_before_the_other_request_committed)
    assert custom_tags.add_example("koozie", number("0.jpg"), [4, 4, 40, 40]) == tag_id


def photo_to_box(scratch, fake_models, names):
    """One embedded photo, 0.jpg, readable as an image; phrases for `names`."""
    import cv2

    for name in names:
        fake_models[f"a photo of {name}."] = np.array([1.0, 0.0], np.float32)
    library(scratch, [[1, 0]])
    cv2.imwrite(str(scratch["media"] / "0.jpg"), np.full((64, 64, 3), 100, np.uint8))


def count_embeds(monkeypatch):
    calls = []

    def fake(image_bgr, loaded=None):
        calls.append(image_bgr.shape)
        return np.array([0.0, 1.0], np.float32)

    monkeypatch.setattr(embeddings, "embed_image", fake)
    return calls


def test_one_box_with_several_names_makes_one_example_each(scratch_db, fake_models, monkeypatch):
    photo_to_box(scratch_db, fake_models, ["Farmall", "tractor", "rust"])
    add_media(scratch_db, "other.jpg", {"tractor": 0.9})  # the detector's spelling
    existing = custom_tags.create_tag("rust")
    embeds = count_embeds(monkeypatch)
    added = custom_tags.add_examples("Farmall, Tractor ,rust", number("0.jpg"), [4, 4, 40, 40])
    assert [name for _id, name in added] == ["Farmall", "tractor", "rust"]
    assert added[2][0] == existing
    assert len(embeds) == 1  # the box is cropped and embedded once
    vectors = []
    for tag_id, name in added:
        [example] = db.list_custom_tag_examples(tag_id)
        assert example["path"] == at("0.jpg") and example["box"] == [4, 4, 40, 40]
        vectors.append(example["vector"])
        assert (db.media_id_for_path(at("0.jpg")), 1.0, "user") in db.object_tag_rows(name)
    assert all(np.array_equal(v, vectors[0]) for v in vectors)


def test_several_names_also_come_as_a_list(scratch_db, fake_models):
    photo_to_box(scratch_db, fake_models, ["Farmall", "tractor"])
    added = custom_tags.add_examples(["Farmall", " tractor "], number("0.jpg"), [4, 4, 40, 40])
    assert [name for _id, name in added] == ["Farmall", "tractor"]


def test_repeated_names_collapse_to_the_first_spelling(scratch_db, fake_models, monkeypatch):
    photo_to_box(scratch_db, fake_models, ["Farmall", "rust"])
    embeds = count_embeds(monkeypatch)
    added = custom_tags.add_examples("Farmall, rust, farmall, , FARMALL,", number("0.jpg"), [4, 4, 40, 40])
    assert [name for _id, name in added] == ["Farmall", "rust"]
    assert len(embeds) == 1
    assert [len(db.list_custom_tag_examples(tag_id)) for tag_id, _name in added] == [1, 1]
    assert [t["name"] for t in db.list_custom_tags()] == ["Farmall", "rust"]


def test_one_bad_name_saves_none_of_them(scratch_db, fake_models, monkeypatch):
    photo_to_box(scratch_db, fake_models, ["Farmall", "tractor"])
    embeds = count_embeds(monkeypatch)
    with pytest.raises(ValueError):
        custom_tags.add_examples(["Farmall", "x" * 65, "tractor"], number("0.jpg"), [4, 4, 40, 40])
    assert embeds == []
    assert db.list_custom_tags() == []
    assert db.object_tag_rows("Farmall") == [] and db.object_tag_rows("tractor") == []
    conn = sqlite3.connect(scratch_db["db"])
    assert conn.execute("SELECT COUNT(*) FROM MediaXREFObject").fetchone()[0] == 0
    conn.close()


def test_no_names_at_all_is_an_error(scratch_db, fake_models):
    photo_to_box(scratch_db, fake_models, [])
    for empty in [" , ,", "", []]:
        with pytest.raises(ValueError):
            custom_tags.add_examples(empty, number("0.jpg"), [4, 4, 40, 40])
    assert db.list_custom_tags() == []


def test_several_names_reuse_tags_whatever_the_case(scratch_db, fake_models):
    photo_to_box(scratch_db, fake_models, ["koozie", "Can"])
    koozie = custom_tags.create_tag("koozie")
    added = custom_tags.add_examples("KOOZIE, Can", number("0.jpg"), [4, 4, 40, 40])
    assert added[0] == (koozie, "koozie")
    assert db.object_tag_rows("KOOZIE") == []
    assert [t["name"] for t in db.list_custom_tags()] == ["Can", "koozie"]


def test_ranking_orders_by_score_and_nothing_is_applied_before_a_line(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0], [0.8, 0.6], [0, 1]])
    tag_id = custom_tags.create_tag("koozie")
    result = custom_tags.ranking(tag_id)
    assert [item["media_id"] for item in result["items"]] == ids
    assert result["line_after"] is None and result["above_count"] == 0
    assert db.object_tag_rows("koozie") == []


def test_line_applies_the_tag_to_that_photo_and_everything_above(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0], [0.8, 0.6], [0, 1]])
    tag_id = custom_tags.create_tag("koozie")
    assert custom_tags.set_line(tag_id, ids[1])
    shown = [m for m, conf, source in db.object_tag_rows("koozie")
             if custom_tags.tag_policy.is_displayed("koozie", conf, source)]
    assert shown == ids[:2]
    result = custom_tags.ranking(tag_id)
    assert result["line_after"] == 1 and result["above_count"] == 2


def test_rejected_photos_are_dimmed_and_never_tagged(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0], [0.8, 0.6], [0, 1]])
    db.set_object_tag(number("0.jpg"), "koozie", "remove")
    tag_id = custom_tags.create_tag("koozie")
    custom_tags.set_line(tag_id, ids[1])
    result = custom_tags.ranking(tag_id)
    assert result["items"][0]["removed"] is True
    assert result["above_count"] == 1
    assert (ids[0], None, "rejected") in db.object_tag_rows("koozie")


def test_ranking_reports_a_line_even_when_nothing_counts_above_it(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0], [0.8, 0.6], [0, 1]])
    tag_id = custom_tags.create_tag("koozie")
    custom_tags.set_line(tag_id, ids[1])
    db.set_object_tag(number("0.jpg"), "koozie", "remove")
    db.set_object_tag(number("1.jpg"), "koozie", "remove")
    result = custom_tags.ranking(tag_id)
    assert (result["has_line"], result["line_after"], result["above_count"]) == (True, 1, 0)

    db.update_custom_tag(tag_id, threshold=99.0)  # e.g. the line's photo was deleted
    result = custom_tags.ranking(tag_id)
    assert (result["has_line"], result["line_after"], result["above_count"]) == (True, -1, 0)

    fake_models["a photo of dually."] = np.array([0.0, 1.0], np.float32)
    assert custom_tags.ranking(custom_tags.create_tag("dually"))["has_line"] is False


def test_an_example_finds_what_the_phrase_misses(scratch_db, fake_models, tmp_path):
    import cv2

    fake_models["a photo of dually."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0], [0, 1], [0.1, 0.99]])
    cv2.imwrite(str(scratch_db["media"] / "1.jpg"), np.full((64, 64, 3), 100, np.uint8))
    tag_id = custom_tags.add_example("dually", number("1.jpg"), [4, 4, 40, 40])
    assert db.get_custom_tag(tag_id)["name"] == "dually"
    assert (ids[1], 1.0, "user") in db.object_tag_rows("dually")  # you pointed at it
    # The fake crop embeds as [0, 1]. The phrase alone ranks photo 1 last
    # (z about -0.82); with the example it rises to second (z about 0.72).
    ranked = [item["media_id"] for item in custom_tags.ranking(tag_id)["items"]]
    assert ranked == [ids[0], ids[1], ids[2]]


def test_tiny_boxes_are_refused(scratch_db, fake_models):
    import cv2

    library(scratch_db, [[1, 0]])
    cv2.imwrite(str(scratch_db["media"] / "0.jpg"), np.full((64, 64, 3), 100, np.uint8))
    with pytest.raises(ValueError):
        custom_tags.add_example("dot", number("0.jpg"), [10, 10, 14, 14])


def test_examples_on_videos_unreadable_or_unknown_photos_are_clear_errors(scratch_db, fake_models):
    add_media(scratch_db, "clip.mp4")
    with pytest.raises(ValueError, match="photos"):
        custom_tags.add_example("koozie", number("clip.mp4"), [4, 4, 40, 40])
    add_media(scratch_db, "broken.jpg")  # not an image at all
    with pytest.raises(ValueError, match="could not be read"):
        custom_tags.add_example("koozie", number("broken.jpg"), [4, 4, 40, 40])
    with pytest.raises(LookupError, match="has not been analyzed yet"):
        custom_tags.add_example("koozie", number("elsewhere.jpg"), [4, 4, 40, 40])
    assert db.list_custom_tags() == []


def test_new_photo_is_scored_against_tags_with_a_line(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0], [0.8, 0.6], [0, 1]])
    tag_id = custom_tags.create_tag("koozie")
    custom_tags.set_line(tag_id, ids[1])
    [new] = library(scratch_db, [[0.95, 0.31]], start=3)
    assert custom_tags.score_media(new) == 1
    assert new in [m for m, conf, source in db.object_tag_rows("koozie")
                   if custom_tags.tag_policy.is_displayed("koozie", conf, source)]


def test_reanalysis_of_a_photo_with_custom_rows_is_scored_again(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0], [0.8, 0.6], [0, 1]])
    tag_id = custom_tags.create_tag("koozie")
    custom_tags.set_line(tag_id, ids[1])
    before = rows(scratch_db, "koozie")
    reanalyze(scratch_db, "0.jpg", {"koozie": 0.2})  # the detector now finds it weakly
    assert custom_tags.score_media(ids[0]) == 1
    after = rows(scratch_db, "koozie")
    assert after[1:] == before[1:]
    path, confidence, source, model, detector_confidence, detector_model = after[0]
    assert (path, source, model) == ("0.jpg", "ai", "custom:m")
    assert confidence == pytest.approx(before[0][1])
    assert (detector_confidence, detector_model) == (0.2, "yoloe-26s")


def test_delete_keeps_user_decisions(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0], [0.8, 0.6], [0, 1]])
    tag_id = custom_tags.create_tag("koozie")
    custom_tags.set_line(tag_id, ids[1])
    db.set_object_tag(number("2.jpg"), "koozie", "add")
    assert custom_tags.delete_tag(tag_id)
    assert db.get_custom_tag(tag_id) is None
    assert db.object_tag_rows("koozie") == [(ids[2], 1.0, "user")]


def test_stats_refit_when_the_library_grows(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    library(scratch_db, [[1, 0]] * 10)
    tag_id = custom_tags.create_tag("koozie")
    custom_tags.rescore_tag(tag_id)
    assert db.get_custom_tag(tag_id)["stats_media_count"] == 10
    library(scratch_db, [[0, 1]], start=10)    # 11 is 10% more
    assert custom_tags.maintain() == 1
    assert db.get_custom_tag(tag_id)["stats_media_count"] == 11


def test_phrase_waits_for_the_text_tower_then_maintenance_fills_it(scratch_db, fake_models, monkeypatch):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    monkeypatch.setattr(embeddings, "text_model", lambda wait=False: None)
    tag_id = custom_tags.create_tag("koozie")
    assert db.get_custom_tag(tag_id)["phrase_vector"] is None
    monkeypatch.setattr(embeddings, "text_model", lambda wait=False: {"name": "m"})
    custom_tags.maintain()
    assert db.get_custom_tag(tag_id)["phrase_vector"] is not None


def test_line_stays_on_the_chosen_photo_when_statistics_refit(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0]] * 10)
    tag_id = custom_tags.create_tag("koozie")
    line_id = ids[5]
    assert custom_tags.set_line(tag_id, line_id)
    tag = db.get_custom_tag(tag_id)
    assert tag["line_media_id"] == line_id and tag["threshold"] == pytest.approx(0.0, abs=1e-6)

    # An 11th photo, unlike the rest, shifts the mean and std on refit (>=10% growth).
    [new_id] = library(scratch_db, [[0, 1]], start=10)
    assert custom_tags.maintain() == 1
    tag = db.get_custom_tag(tag_id)
    assert tag["line_media_id"] == line_id
    assert tag["threshold"] != pytest.approx(0.0, abs=1e-6)  # the stored z moved with the refit

    shown = {m for m, conf, source in db.object_tag_rows("koozie")
             if custom_tags.tag_policy.is_displayed("koozie", conf, source)}
    assert shown == set(ids)  # every original photo (same score as the line) still shows
    assert new_id not in shown  # the new, lower-scoring photo does not


def test_line_keeps_its_threshold_when_the_chosen_photo_is_deleted(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0]] * 10)
    tag_id = custom_tags.create_tag("koozie")
    line_id = ids[5]
    custom_tags.set_line(tag_id, line_id)
    threshold_before = db.get_custom_tag(tag_id)["threshold"]

    db.delete_metadata(at("5.jpg"))  # the line photo is gone
    library(scratch_db, [[0, 1], [0, 1]], start=10)  # still enough growth to trigger a refit
    assert custom_tags.maintain() == 1
    tag = db.get_custom_tag(tag_id)
    assert tag["line_media_id"] == line_id
    assert tag["threshold"] == pytest.approx(threshold_before, abs=1e-6)


def shown(tag):
    return [m for m, conf, source in db.object_tag_rows(tag)
            if custom_tags.tag_policy.is_displayed(tag, conf, source)]


def test_a_failed_reapply_is_retried_by_maintenance(scratch_db, fake_models, monkeypatch):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    fake_models["a photo of cup."] = np.array([0.0, 1.0], np.float32)
    ids = library(scratch_db, [[1, 0], [0.8, 0.6], [0, 1]])
    tag_id = custom_tags.create_tag("koozie")
    custom_tags.set_line(tag_id, ids[1])
    assert shown("koozie") == ids[:2]

    real_apply = db.apply_custom_tag

    def broken(*args, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(db, "apply_custom_tag", broken)
    with pytest.raises(RuntimeError):
        custom_tags.update_phrase(tag_id, "cup")  # new vector and statistics saved, never applied
    monkeypatch.setattr(db, "apply_custom_tag", real_apply)

    assert custom_tags.maintain() == 1
    assert shown("koozie") == ids[1:]  # the new phrase, with the line still on photo 1
    assert custom_tags.maintain() == 0  # nothing left to do


def test_a_deleted_example_photo_reapplies_the_tag(scratch_db, fake_models):
    import cv2

    fake_models["a photo of tractor."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0], [0.8, 0.6], [0.6, 0.8], [0, 1], [0.1, 0.99]])
    cv2.imwrite(str(scratch_db["media"] / "3.jpg"), np.full((64, 64, 3), 100, np.uint8))
    tag_id = custom_tags.add_example("tractor", number("3.jpg"), [4, 4, 40, 40])  # crop embeds as [0, 1]
    custom_tags.set_line(tag_id, ids[1])
    assert ids[4] in shown("tractor")  # found only through the example

    db.delete_metadata(at("3.jpg"))  # the example cascades away
    assert custom_tags.maintain() == 1
    assert ids[4] not in shown("tractor")
    assert custom_tags.maintain() == 0


def test_viewing_the_ranking_does_not_save_a_refit(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0]] * 10)
    tag_id = custom_tags.create_tag("koozie")
    custom_tags.set_line(tag_id, ids[5])
    library(scratch_db, [[0, 1]], start=10)  # 10% growth
    before = db.get_custom_tag(tag_id)
    result = custom_tags.ranking(tag_id)
    assert result["above_count"] == 10
    after = db.get_custom_tag(tag_id)
    assert (after["stats_media_count"], after["threshold"]) == (before["stats_media_count"], before["threshold"])
    assert custom_tags.maintain() == 1  # the growth refit is still pending, and applied
    assert db.get_custom_tag(tag_id)["stats_media_count"] == 11


def test_a_refit_never_overwrites_a_line_moved_meanwhile(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0], [0.8, 0.6], [0.6, 0.8], [0, 1]])
    tag_id = custom_tags.create_tag("koozie")
    custom_tags.set_line(tag_id, ids[1])
    stale = db.get_custom_tag(tag_id)  # a background refit read the tag here
    custom_tags.set_line(tag_id, ids[2])  # the user moves the line
    moved = db.get_custom_tag(tag_id)["threshold"]
    custom_tags.library_scores(stale, "m", refit=True)  # the refit finishes
    tag = db.get_custom_tag(tag_id)
    assert tag["line_media_id"] == ids[2] and tag["threshold"] == pytest.approx(moved)


@pytest.fixture
def switchable_models(monkeypatch):
    """Like fake_models, but state["model"] can be changed, as by a Settings
    size switch and a restart."""
    state = {"model": "m", "text": {"a photo of tractor.": np.array([1.0, 0.0], np.float32)}}
    monkeypatch.setattr(embeddings, "active_model_name", lambda: state["model"])
    monkeypatch.setattr(embeddings, "image_model_if_ready", lambda: {"name": state["model"]})
    monkeypatch.setattr(embeddings, "text_model", lambda wait=False: {"name": state["model"]})
    monkeypatch.setattr(embeddings, "embed_text", lambda t, loaded=None: state["text"][t])
    monkeypatch.setattr(embeddings, "embed_image",
                        lambda image_bgr, loaded=None: np.array([0.0, 1.0], np.float32))
    return state


def embed(media_id, vector, model):
    db.store_embeddings_by_id(media_id, model, [(0.0, np.asarray(vector, np.float32))])


def test_model_change_keeps_rows_until_the_library_is_re_embedded(scratch_db, switchable_models):
    vectors = [[1, 0], [0.9, 0.44], [0.8, 0.6], [0.6, 0.8], [0.3, 0.95], [0, 1]]
    ids = library(scratch_db, vectors)
    tag_id = custom_tags.create_tag("tractor")
    custom_tags.set_line(tag_id, ids[2])
    assert shown("tractor") == ids[:3]

    switchable_models["model"] = "n"
    db.delete_embeddings_except("n")
    for i in (4, 5):  # the indexer's first batch, not yet the line photo
        embed(ids[i], vectors[i], "n")
        assert custom_tags.score_media(ids[i]) == 0  # old statistics are not used on new vectors
    assert custom_tags.maintain(library_ready=False) == 0
    assert shown("tractor") == ids[:3]
    assert db.get_custom_tag(tag_id)["model"] == "m"  # nothing re-embedded yet


def test_model_change_reapplies_once_the_library_is_re_embedded(scratch_db, switchable_models):
    import cv2

    vectors = [[1, 0], [0.8, 0.6], [0.6, 0.8], [0, 1], [0.1, 0.99]]
    ids = library(scratch_db, vectors)
    cv2.imwrite(str(scratch_db["media"] / "3.jpg"), np.full((64, 64, 3), 100, np.uint8))
    tag_id = custom_tags.add_example("tractor", number("3.jpg"), [4, 4, 40, 40])
    custom_tags.set_line(tag_id, ids[1])
    before = shown("tractor")

    switchable_models["model"] = "n"
    db.delete_embeddings_except("n")
    assert custom_tags.maintain() == 0  # nothing embedded under "n" yet
    for media_id, vector in zip(ids, vectors):
        embed(media_id, vector, "n")
        custom_tags.score_media(media_id)
    assert custom_tags.maintain() == 1

    tag = db.get_custom_tag(tag_id)
    assert (tag["model"], tag["stats_model"]) == ("n", "n")
    assert [e["model"] for e in db.list_custom_tag_examples(tag_id)] == ["n"]
    assert shown("tractor") == before
    conn = sqlite3.connect(scratch_db["db"])
    models = {m for (m,) in conn.execute(
        "SELECT DISTINCT Model FROM MediaXREFObject WHERE Model LIKE 'custom:%'")}
    conn.close()
    assert models == {"custom:n"}
    assert custom_tags.maintain() == 0


def test_growth_refits_wait_for_the_indexer_to_catch_up(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    library(scratch_db, [[1, 0]] * 10)
    tag_id = custom_tags.create_tag("koozie")
    custom_tags.rescore_tag(tag_id)
    library(scratch_db, [[0, 1]] * 2, start=10)
    for i in range(12, 17):
        add_media(scratch_db, f"{i}.jpg")  # still waiting for the indexer
    assert custom_tags.maintain() == 0
    assert db.get_custom_tag(tag_id)["stats_media_count"] == 10
    for i in range(12, 17):
        embed(db.media_id_for_path(at(f"{i}.jpg")), [0, 1], "m")
    assert custom_tags.maintain() == 1
    assert db.get_custom_tag(tag_id)["stats_media_count"] == 17


def test_list_tags_counts_shown_photos_and_examples(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0], [0.8, 0.6], [0, 1]])
    tag_id = custom_tags.create_tag("koozie")
    custom_tags.set_line(tag_id, ids[1])
    [entry] = custom_tags.list_tags()
    assert entry == {"id": tag_id, "name": "koozie", "phrase": "koozie", "tagged": 2,
                     "examples": 0, "has_line": True}


@pytest.mark.slow
def test_process_file_scores_custom_tags_after_analysis(scratch_db, monkeypatch):
    import analyzer.categorize as categorize

    path = scratch_db["media"] / "a.jpg"
    path.write_bytes(b"x" * 2048)

    monkeypatch.setattr(categorize, "look_at_file",
                        lambda file_path: categorize.Look({"objects": {}}, lambda rejected_faces, source: []))
    scored = []
    monkeypatch.setattr(custom_tags, "score_media", lambda media_id: scored.append(media_id) or 0)
    categorize.process_file(str(path))
    assert scored == [db.media_id_for_path(at("a.jpg"))]


def test_owner_phrase_edit_during_a_maintenance_refit_is_repaired(scratch_db, fake_models, monkeypatch):
    """A refit that scored the old phrase must not store a key claiming its
    rows are current, so the next maintenance applies the tag again."""
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    fake_models["a photo of cup."] = np.array([0.0, 1.0], np.float32)
    ids = library(scratch_db, [[1, 0], [0.9, 0.44], [0.8, 0.6], [0.6, 0.8], [0.3, 0.95],
                               [0.1, 0.99], [0, 1], [0.2, 0.98], [0.95, 0.3], [0.5, 0.86]])
    tag_id = custom_tags.create_tag("koozie")
    custom_tags.set_line(tag_id, ids[2])
    library(scratch_db, [[0.7, 0.71]], start=10)  # 10% growth: maintenance refits

    real_load = db.load_embedding_matrix
    state = {"fired": False}

    def load_then_owner_edits(model):
        result = real_load(model)
        if not state["fired"]:
            state["fired"] = True
            custom_tags.update_phrase(tag_id, "cup")  # the edit completes while maintenance scores
        return result

    monkeypatch.setattr(db, "load_embedding_matrix", load_then_owner_edits)
    custom_tags.maintain()
    monkeypatch.setattr(db, "load_embedding_matrix", real_load)

    assert custom_tags.maintain() == 1
    after_maintain = sorted(shown("koozie"))
    custom_tags.rescore_tag(tag_id, refit=True)  # a clean rescore of the current phrase
    assert after_maintain == sorted(shown("koozie"))
    assert custom_tags.maintain() == 0


def test_a_refit_of_an_old_phrase_never_overwrites_the_new_statistics(scratch_db, fake_models):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    fake_models["a photo of cup."] = np.array([0.0, 1.0], np.float32)
    library(scratch_db, [[1, 0], [0.9, 0.44], [0.8, 0.6], [0, 1]])
    tag_id = custom_tags.create_tag("koozie")
    custom_tags.rescore_tag(tag_id, refit=True)
    stale = db.get_custom_tag(tag_id)  # a background refit read the tag here
    custom_tags.update_phrase(tag_id, "cup")
    fresh = db.get_custom_tag(tag_id)
    custom_tags.library_scores(stale, "m", refit=True)  # the refit finishes
    tag = db.get_custom_tag(tag_id)
    assert (tag["text_mean"], tag["text_std"]) == (fresh["text_mean"], fresh["text_std"])


def test_rename_onto_a_detector_tag_reapplies_under_the_new_name(scratch_db, fake_models):
    fake_models["a photo of Farmall."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0], [0.9, 0.44], [0.8, 0.6], [0, 1]])
    # the detector found "tractor" weakly on photo 0
    db.insert_metadata(str(scratch_db["media"] / "0.jpg"), {"objects": {"tractor": 0.2}, "object_model": "y"})
    tag_id = custom_tags.create_tag("Farmall")
    custom_tags.set_line(tag_id, ids[2])
    assert sorted(shown("Farmall")) == sorted(ids[:3])
    db.rename_tag("Farmall", "tractor")
    assert db.get_custom_tag(tag_id)["name"] == "tractor"
    assert custom_tags.maintain() == 1  # the name is part of the applied key
    assert ids[0] in shown("tractor")


def test_a_rename_during_a_rescore_writes_nothing_under_the_old_name(scratch_db, fake_models, monkeypatch):
    fake_models["a photo of Farmall."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0], [0.9, 0.44], [0.8, 0.6], [0, 1]])
    tag_id = custom_tags.create_tag("Farmall")
    custom_tags.set_line(tag_id, ids[2])
    real_apply = db.apply_custom_tag

    def rename_first(name, *a, **k):
        db.rename_tag("Farmall", "Bessie")
        return real_apply(name, *a, **k)

    monkeypatch.setattr(db, "apply_custom_tag", rename_first)
    custom_tags.rescore_tag(tag_id, refit=True)
    monkeypatch.setattr(db, "apply_custom_tag", real_apply)
    assert rows(scratch_db, "Farmall") == []
    custom_tags.maintain()
    assert sorted(shown("Bessie")) == sorted(ids[:3])


def test_the_same_box_twice_is_one_example(scratch_db):
    media = add_media(scratch_db, "a.jpg")
    tag_id = db.create_custom_tag("koozie", "koozie")
    vector = np.array([1.0, 0.0], np.float32)
    first = db.add_custom_tag_example(tag_id, media, [10, 10, 50, 50], "m", vector)
    assert db.add_custom_tag_example(tag_id, media, [11, 9, 50, 51], "m", vector) == first
    assert len(db.list_custom_tag_examples(tag_id)) == 1
    db.add_custom_tag_example(tag_id, media, [30, 30, 60, 60], "m", vector)  # another object
    db.add_custom_tag_example(tag_id, media, [10, 10, 50, 50], "n", vector)  # another model
    assert len(db.list_custom_tag_examples(tag_id)) == 3


def test_a_failed_write_for_one_name_saves_none_of_them(scratch_db, fake_models, monkeypatch):
    photo_to_box(scratch_db, fake_models, ["Farmall", "tractor"])
    real = db._upsert_user_object_tag
    calls = []

    def fail_second(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)

    monkeypatch.setattr(db, "_upsert_user_object_tag", fail_second)
    with pytest.raises(sqlite3.OperationalError):
        custom_tags.add_examples("Farmall, tractor", number("0.jpg"), [4, 4, 40, 40])
    monkeypatch.setattr(db, "_upsert_user_object_tag", real)
    assert all(db.list_custom_tag_examples(t["id"]) == [] for t in db.list_custom_tags())
    assert rows(scratch_db, "Farmall") == [] and rows(scratch_db, "tractor") == []
    custom_tags.add_examples("Farmall, tractor", number("0.jpg"), [4, 4, 40, 40])  # the user retries
    state = {t["name"]: len(db.list_custom_tag_examples(t["id"])) for t in db.list_custom_tags()}
    assert state == {"Farmall": 1, "tractor": 1}


def test_a_retry_after_a_failed_rescore_adds_no_duplicate_example(scratch_db, fake_models, monkeypatch):
    photo_to_box(scratch_db, fake_models, ["Farmall", "tractor"])
    real = custom_tags.rescore_tag
    calls = []

    def fail_second(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)

    monkeypatch.setattr(custom_tags, "rescore_tag", fail_second)
    with pytest.raises(sqlite3.OperationalError):
        custom_tags.add_examples("Farmall, tractor", number("0.jpg"), [4, 4, 40, 40])
    monkeypatch.setattr(custom_tags, "rescore_tag", real)
    custom_tags.add_examples("Farmall, tractor", number("0.jpg"), [4, 4, 40, 40])  # the user retries
    state = {t["name"]: len(db.list_custom_tag_examples(t["id"])) for t in db.list_custom_tags()}
    assert state == {"Farmall": 1, "tractor": 1}


def test_an_unreadable_example_is_tried_once_after_a_model_change(scratch_db, switchable_models, monkeypatch):
    import cv2

    vectors = [[1, 0], [0.8, 0.6], [0.6, 0.8], [0, 1], [0.1, 0.99]]
    ids = library(scratch_db, vectors)
    for name in ("3.jpg", "4.jpg"):
        cv2.imwrite(str(scratch_db["media"] / name), np.full((64, 64, 3), 100, np.uint8))
    tag_id = custom_tags.add_example("tractor", number("3.jpg"), [4, 4, 40, 40])
    custom_tags.add_example("tractor", number("4.jpg"), [4, 4, 40, 40])
    custom_tags.set_line(tag_id, ids[1])
    good, bad = db.list_custom_tag_examples(tag_id)
    (scratch_db["media"] / "4.jpg").write_bytes(b"not an image any more")

    switchable_models["model"] = "n"
    db.delete_embeddings_except("n")
    for media_id, vector in zip(ids, vectors):
        embed(media_id, vector, "n")
    tried = []
    real_crop = custom_tags._crop_vector

    def counting_crop(path, box, loaded):
        tried.append(path)
        return real_crop(path, box, loaded)

    monkeypatch.setattr(custom_tags, "_crop_vector", counting_crop)
    monkeypatch.setattr(custom_tags, "_failed_examples", set())
    assert custom_tags.maintain() == 1  # applied with the phrase and the example that could be read
    assert custom_tags.maintain() == 0
    assert custom_tags.maintain() == 0
    assert tried.count(at("4.jpg")) == 1
    models = {e["id"]: e["model"] for e in db.list_custom_tag_examples(tag_id)}
    assert models == {good["id"]: "n", bad["id"]: "m"}
    assert db.get_custom_tag(tag_id)["stats_model"] == "n"
    assert shown("tractor")  # the tag is applied, not stuck


def test_rename_reports_a_skipped_custom_tag_rename(scratch_db):
    first = db.create_custom_tag("farmall", "farmall")
    db.create_custom_tag("tractor", "tractor")
    db.apply_custom_tag("farmall", "custom:m", {add_media(scratch_db, "a.jpg"): 0.8}, tag_id=first)
    assert db.rename_tag("farmall", "tractor") is True  # skipped
    assert db.rename_tag("tractor", "rust") is False


def test_a_rename_between_resolving_the_name_and_the_boxed_write_uses_the_new_name(
        scratch_db, fake_models, monkeypatch):
    photo_to_box(scratch_db, fake_models, ["Farmall"])
    custom_tags.add_examples("Farmall", number("0.jpg"), [4, 4, 40, 40])
    real = db.add_boxed_examples

    def rename_first(*args, **kwargs):
        db.rename_tag("Farmall", "Bessie")
        return real(*args, **kwargs)

    monkeypatch.setattr(db, "add_boxed_examples", rename_first)
    added = custom_tags.add_examples("Farmall", number("0.jpg"), [50, 4, 90, 40])
    monkeypatch.setattr(db, "add_boxed_examples", real)
    assert [name for _id, name in added] == ["Bessie"]
    assert rows(scratch_db, "Farmall") == []
    assert (db.media_id_for_path(at("0.jpg")), 1.0, "user") in db.object_tag_rows("Bessie")


def test_a_delete_between_resolving_the_name_and_the_boxed_write_raises_lookup_error(
        scratch_db, fake_models, monkeypatch):
    photo_to_box(scratch_db, fake_models, ["Farmall"])
    tag_id = custom_tags.add_example("Farmall", number("0.jpg"), [4, 4, 40, 40])
    real = db.add_boxed_examples

    def delete_first(*args, **kwargs):
        db.delete_custom_tag(tag_id)
        return real(*args, **kwargs)

    before = rows(scratch_db, "Farmall")
    monkeypatch.setattr(db, "add_boxed_examples", delete_first)
    with pytest.raises(LookupError):
        custom_tags.add_examples("Farmall", number("0.jpg"), [50, 4, 90, 40])
    monkeypatch.setattr(db, "add_boxed_examples", real)
    assert rows(scratch_db, "Farmall") == before  # the second box left nothing behind
    assert db.get_custom_tag(tag_id) is None
    assert len(db.list_custom_tag_examples(tag_id)) == 0  # no example survives its tag


def test_score_media_counts_only_successful_applies(scratch_db, fake_models, monkeypatch):
    fake_models["a photo of koozie."] = np.array([1.0, 0.0], np.float32)
    ids = library(scratch_db, [[1, 0], [0.8, 0.6], [0, 1]])
    tag_id = custom_tags.create_tag("koozie")
    custom_tags.set_line(tag_id, ids[1])
    [new] = library(scratch_db, [[0.95, 0.31]], start=3)
    monkeypatch.setattr(db, "apply_custom_tag", lambda *a, **k: False)
    assert custom_tags.score_media(new) == 0


def test_applied_key_treats_negative_zero_as_zero(scratch_db):
    tag_id = db.create_custom_tag("koozie", "koozie")
    tag = dict(db.get_custom_tag(tag_id))
    tag["text_mean"] = -0.0
    positive = dict(tag, text_mean=0.0)
    assert custom_tags._key(tag, "m", []) == custom_tags._key(positive, "m", [])
