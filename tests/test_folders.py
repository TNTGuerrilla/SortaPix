"""Which folders belong to the library, and which photos that shows."""
import os
import sqlite3
from pathlib import Path

import pytest

from database import db, folders, photos


@pytest.fixture
def place(tmp_path):
    """A folder to list, which does not have to exist for the rules."""
    return tmp_path / "Pictures"


def store(path, **columns):
    """A row for a photo at this path. The rules never look at the file."""
    values = {"Path": str(path), "Modified": 0, "Size": 1, **columns}
    conn = db._connect()
    try:
        media_id = conn.execute(f"INSERT INTO Media ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                                list(values.values())).lastrowid
        conn.commit()
    finally:
        conn.close()
    return media_id


def shown(*ids):
    conn = db._connect()
    try:
        return [not conn.execute("SELECT Excluded FROM Media WHERE ID = ?", (i,)).fetchone()[0] for i in ids]
    finally:
        conn.close()


def listed():
    return [folder.path for folder in folders.listed()]


def test_a_subfolder_follows_the_folder_above_until_it_has_its_own_choice(place):
    folders.add(place)
    folders.choose(place / "Family", False)
    folders.choose(place / "Family/Birthdays", True)
    rules = folders.rules()
    assert [rules.included(place / name) for name in
            ("a.jpg", "Family/b.jpg", "Family/New/c.jpg", "Family/Birthdays/d.jpg")] == [True, False, False, True]
    assert rules.any_included_under(place / "Family") and not rules.any_included_under(place / "Family/New")
    assert not rules.included(place.parent / "elsewhere.jpg")


def test_unticking_excludes_and_ticking_brings_back(photo_library):
    photo = photo_library.add("Family/a.jpg")
    db.set_object_tag(photo, "cake", "add")
    for included in (False, True):
        folders.choose(photo_library.folder / "Family", included)
        assert shown(photo) == [included]
        assert "cake" in db.get_metadata(photo)["objects"]


def test_a_choice_replaces_the_choices_below_it(place):
    folders.add(place)
    folders.choose(place / "Family/Birthdays", False)
    photo = store(place / "Family/Birthdays/a.jpg", Excluded=1)
    folders.choose(place / "Family", False)
    folders.choose(place / "Family", True)
    assert folders.rules().included(place / "Family/Birthdays/a.jpg") and shown(photo) == [True]


def test_only_some_subfolders_of_a_folder(place):
    folders.add(place)
    folders.choose(place, False)
    folders.choose(place / "Family", True)
    ids = [store(place / "a.jpg"), store(place / "Family/b.jpg")]
    folders.choose(place / "Family/Screenshots", False)
    folders.choose(place, False)
    folders.choose(place / "Family", True)
    assert shown(*ids) == [False, True]


def test_similar_names_do_not_mix(tmp_path):
    camera, camera2 = store(tmp_path / "Camera/a.jpg"), store(tmp_path / "Cam 2/a.jpg")
    folders.add(tmp_path / "Camera"), folders.add(tmp_path / "Cam 2")
    cam = folders.add(tmp_path / "Cam")
    inside = store(tmp_path / "Cam/a.jpg")
    folders.remove(cam["id"])
    assert shown(camera, camera2, inside) == [True, True, False]
    assert folders.folder_for(tmp_path / "Camera/a.jpg").path == str(tmp_path / "Camera")
    assert folders.counts([tmp_path / "Camera", tmp_path / "Cam"]) == {
        str(tmp_path / "Camera"): 1, str(tmp_path / "Cam"): 0}


@pytest.mark.parametrize("name", ["100% _real_", "it's [new]", "東京", "a^b"])
def test_any_folder_name_works(tmp_path, name):
    kept, removed = store(tmp_path / f"{name}!" / "a.jpg"), store(tmp_path / name / "a.jpg")
    folders.add(tmp_path / f"{name}!")
    folders.remove(folders.add(tmp_path / name)["id"])
    assert shown(kept, removed) == [True, False]


@pytest.mark.skipif(os.name != "nt", reason="names differ by case elsewhere")
def test_capitals_do_not_matter_on_windows(place):
    photo = store(place / "Family/a.jpg")
    first = folders.add(place)
    assert folders.add(str(place).upper()) == {"id": first["id"], "path": str(place), "ticked": True}
    folders.choose(str(place / "FAMILY"), False)
    assert shown(photo) == [False] and not folders.rules().included(place / "family/b.jpg")
    assert db.media_id_for_path(str(place / "family/A.JPG")) == photo


def test_a_folder_inside_a_listed_one_is_ticked_not_added(place):
    photo = store(place / "Family/a.jpg")
    root = folders.add(place)
    assert root == {"id": root["id"], "path": str(place), "ticked": False}
    folders.choose(place / "Family", False)
    assert folders.add(place / "Family") == {"id": root["id"], "path": str(place / "Family"), "ticked": True}
    assert listed() == [str(place)] and shown(photo) == [True]


def test_adding_a_folder_that_is_already_in_keeps_the_choices_below_it(place):
    folders.add(place)
    folders.choose(place / "Family/Screenshots", False)
    for again in (place, place / "Family"):
        folders.add(again)
        assert not folders.rules().included(place / "Family/Screenshots/a.jpg")


def test_a_folder_around_a_listed_one_takes_it_over(place):
    inner = folders.add(place / "Family")
    folders.choose(place / "Family/Screenshots", False)
    conn = db._connect()
    conn.execute("UPDATE Folder SET Uploads = 1 WHERE ID = ?", (inner["id"],))
    conn.commit()
    conn.close()
    ids = [store(place / "Family/a.jpg"), store(place / "Family/Screenshots/b.jpg")]
    outer = folders.add(place)
    assert outer["ticked"] is False and listed() == [str(place)]
    assert folders.get(outer["id"]).uploads and folders.get(inner["id"]) is None
    assert shown(*ids) == [True, False]
    assert folders.rules().included(place / "new.jpg")


def test_removing_hides_and_adding_again_brings_everything_back(photo_library):
    root = photo_library.folder
    ids = [photo_library.add("a.jpg"), photo_library.add("Screenshots/b.jpg")]
    folders.choose(root / "Screenshots", False)
    [folder] = folders.listed()
    folders.remove(folder.id)
    assert listed() == [] and shown(*ids) == [False, False]
    assert folders.folder_for(root / "a.jpg") is None and folders.get(folder.id) is None
    assert folders.add(root) == {"id": folder.id, "path": str(root), "ticked": False}
    assert shown(*ids) == [True, False]


def test_part_of_a_removed_folder_can_be_listed_alone(place):
    ids = [store(place / "a.jpg"), store(place / "Family/b.jpg"), store(place / "Family/Old/c.jpg")]
    root = folders.add(place)
    folders.choose(place / "Family", False)
    folders.remove(root["id"])
    folders.add(place / "Family")
    assert listed() == [str(place / "Family")] and shown(*ids) == [False, True, True]
    folders.add(place)  # and the whole folder can still come back around it
    assert listed() == [str(place)] and shown(*ids) == [True, True, True]


def test_a_removed_folder_stays_out_when_the_folder_around_it_is_added(place):
    ids = [store(place / "a.jpg"), store(place / "Private/b.jpg"), store(place / "Private/Trip/c.jpg")]
    folders.remove(folders.add(place / "Private")["id"])
    folders.add(place)
    assert shown(*ids) == [True, False, False]
    folders.choose(place / "Private", True)  # its checkbox brings it back
    assert shown(*ids) == [True, True, True]


def test_a_listed_part_of_a_removed_folder_is_kept_by_the_folder_around_both(place):
    ids = [store(place / name) for name in ("a.jpg", "Private/b.jpg", "Private/Trip/c.jpg", "Private/Trip/Bad/d.jpg")]
    folders.remove(folders.add(place / "Private")["id"])
    folders.add(place / "Private/Trip")
    folders.choose(place / "Private/Trip/Bad", False)
    folders.add(place)
    assert listed() == [str(place)] and shown(*ids) == [True, False, True, False]


def test_only_folders_in_the_library_have_choices(place):
    folders.add(place)
    for path in (place.parent, place.parent / "Other"):
        with pytest.raises(ValueError):
            folders.choose(path, True)


def test_two_folders_with_the_same_file_name_stay_apart(photo_library, tmp_path):
    first = photo_library.add("beach.jpg")
    other = tmp_path / "other"
    other.mkdir()
    folders.add(other)
    (other / "beach.jpg").write_bytes(photo_library.write("another.jpg").read_bytes())
    second = db.insert_metadata(str(other / "beach.jpg"), {"objects": {"dog": 0.9}})
    db.set_object_tag(first, "cat", "add")
    assert second not in (None, first)
    assert [db.get_metadata(i)["objects"] for i in (first, second)] == [["cat"], ["dog"]]
    assert photos.find(first).path == str(photo_library.folder / "beach.jpg")
    assert photos.find(second).path == str(other / "beach.jpg")
    assert photos.find(first).fingerprint != photos.find(second).fingerprint


def test_an_older_library_is_set_aside_not_deleted(tmp_path, monkeypatch):
    old = tmp_path / "library" / "metadata.db"
    old.parent.mkdir()
    monkeypatch.setattr(db, "DB_PATH", str(old))
    for expected in ("metadata-before-folders.db", "metadata-before-folders-2.db"):
        old.unlink(missing_ok=True)
        conn = sqlite3.connect(old)
        conn.executescript("CREATE TABLE Media (ID INTEGER PRIMARY KEY, Path TEXT); INSERT INTO Media VALUES (7, 'a.jpg')")
        conn.close()
        db.init_db()
        conn = sqlite3.connect(old.parent / expected)
        assert conn.execute("SELECT * FROM Media").fetchall() == [(7, "a.jpg")]
        conn.close()
        assert db.media_missing_embeddings("m", 10) == []
        assert photos.find(7) is None
    db.init_db()  # a library of this version stays where it is
    assert len(list(old.parent.iterdir())) == 3


def test_a_photo_outside_every_folder_is_not_stored(photo_library, tmp_path):
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(photo_library.write("a.jpg").read_bytes())
    assert db.insert_metadata(str(outside), {}) is None
    assert db.media_id_for_path(str(outside)) is None


def test_a_photo_stored_after_its_folder_was_unticked_is_not_shown(photo_library):
    """Its analysis can still be running when the folder is unticked."""
    path = photo_library.write("Family/a.jpg")
    folders.choose(photo_library.folder / "Family", False)
    assert shown(db.insert_metadata(str(path), {})) == [False]


def test_what_is_known_about_the_file_is_stored(photo_library):
    path = photo_library.write("a.jpg")
    given = {"size": 5, "date": 6, "fingerprint": bytes(32)}
    row = photo_library.row(db.insert_metadata(str(path), {"file": given}))
    assert (row["Size"], row["File_Date"], row["Fingerprint"]) == (5, 6, bytes(32))
    row = photo_library.row(db.insert_metadata(str(path), {}))  # looked up when it is not given
    assert (row["Size"], row["File_Date"]) == (path.stat().st_size, path.stat().st_mtime_ns)


def test_photos_of_folders_that_cannot_be_reached_are_left_for_later(photo_library, tmp_path):
    here = photo_library.add("a.jpg")
    unticked, missing = photo_library.add("Family/b.jpg"), photo_library.add("c.jpg", Missing_Since=1.0)
    folders.choose(photo_library.folder / "Family", False)
    away = folders.add(tmp_path / "away")
    store(tmp_path / "away" / "d.jpg")
    folders.set_state(away["id"], "away")
    from database import stack_store
    assert [row[0] for row in db.media_missing_embeddings("m", 10)] == [here]
    assert [row[0] for row in stack_store.photos_missing_hash(10)] == [here]
    assert unticked != missing
    folders.set_state(away["id"], "ready")
    assert len(db.media_missing_embeddings("m", 10)) == 2


def test_without_folders_nothing_can_be_reached():
    sql, values = folders.reachable()
    conn = db._connect()
    try:
        assert conn.execute(f"SELECT COUNT(*) FROM Media WHERE {sql}", values).fetchone() == (0,)
    finally:
        conn.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows addresses")
@pytest.mark.parametrize("typed, stored", [
    (r'"d:\Photos\"', "D:\\Photos"), ("  D:/Photos/2024/ ", "D:\\Photos\\2024"), ("d:", "D:\\"), ("D:\\", "D:\\"),
    (r"\\NAS\Photos" + "\\", r"\\NAS\Photos"), ("//NAS/Photos/a", r"\\NAS\Photos\a"), (r"D:\a\..\b", r"D:\b")])
def test_windows_addresses_are_cleaned_up(typed, stored):
    assert folders.clean(typed) == stored


@pytest.mark.skipif(os.name == "nt", reason="Linux addresses")
@pytest.mark.parametrize("typed, stored", [("'/mnt/photos/'", "/mnt/photos"), ("/", "/"), ("//mnt//a", "/mnt/a")])
def test_linux_addresses_are_cleaned_up(typed, stored):
    assert folders.clean(typed) == stored


def test_the_home_folder_can_be_typed_short():
    assert folders.clean("~/Pictures") == str(Path.home() / "Pictures")


@pytest.mark.parametrize("address", ["", "  ", "Photos", "./Photos", "..", "a\0b", None, 5] + (
    ["D:Photos", r"\Photos", "/mnt/photos", r"\\NAS", r"\\?\D:\Photos", r"\\.\D:"] if os.name == "nt" else []))
def test_an_incomplete_address_is_refused(address):
    with pytest.raises(ValueError):
        folders.clean(address)


@pytest.mark.skipif(os.name != "nt", reason="drives")
def test_a_whole_drive_can_be_listed():
    photo = store("Q:\\a.jpg"), store("Q:\\Trip\\b.jpg")
    folder = folders.add("q:")
    assert folder["path"] == "Q:\\" and folders.folder_for("q:/Trip/b.jpg").id == folder["id"]
    folders.choose("Q:\\Trip", False)
    assert shown(*photo) == [True, False]


def test_reading_a_folders_photos_uses_the_index(place):
    sql, values = folders.under(place)
    conn = db._connect()
    try:
        plan = conn.execute(f"EXPLAIN QUERY PLAN SELECT ID FROM Media WHERE {sql}", values).fetchall()
    finally:
        conn.close()
    assert "SEARCH" in str(plan) and "SCAN" not in str(plan)
