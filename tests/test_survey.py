"""Comparing a folder with the library, before anything is analyzed."""
import os
import shutil
import stat
import subprocess
import types

import numpy as np
import pytest

from backend import survey as surveying
from backend.survey import survey
from database import db, folders, photos


@pytest.fixture
def folder(photo_library):
    [listed] = folders.listed()
    return listed


def known(library, name, **metadata):
    """A photo that has been analyzed. Returns its number."""
    path = library.folder / name
    if not path.exists():
        library.write(name)
    return db.insert_metadata(path, {"objects": {"tractor": 0.9}, **metadata})


def names(paths, library):
    return sorted(os.path.relpath(path, library.folder).replace(os.sep, "/") for path in paths)


def hide(media_id):
    conn = db._connect()
    conn.execute("INSERT INTO HiddenMedia (Media_ID_FKey) VALUES (?)", (media_id,))
    conn.commit()
    conn.close()


def touch(path, seconds=5):
    facts = path.stat()
    os.utime(path, ns=(facts.st_atime_ns, facts.st_mtime_ns + seconds * 10 ** 9))


def in_database(library, media_id):
    row = library.row(media_id)
    return os.path.relpath(row["Path"], library.folder).replace(os.sep, "/"), row["Missing_Since"] is not None


# One file

def test_new_photos_and_videos_are_found_in_every_subfolder(photo_library, folder, untouched):
    for name in ("b.jpg", "trip/a.JPG", "trip/day 2/東京.jpg"):
        photo_library.write(name)
    (photo_library.folder / "clip.mp4").write_bytes(b"video")
    (photo_library.folder / "notes.txt").write_text("no photo")
    with untouched(photo_library.folder):
        found = survey(folder)
    assert names(found.new, photo_library) == ["b.jpg", "clip.mp4", "trip/a.JPG", "trip/day 2/東京.jpg"]
    assert (found.changed, found.moved, found.back, found.missing, found.state) == ([], 0, 0, 0, "ready")


def test_a_known_file_is_not_opened(photo_library, folder, monkeypatch, untouched):
    known(photo_library, "a.jpg")
    photo_library.write("another size.jpg").write_bytes(b"x")
    with untouched(photo_library.folder), monkeypatch.context() as patch:
        patch.setattr("builtins.open", lambda *args, **kwargs: pytest.fail(f"opened {args[0]}"))
        patch.setattr(surveying, "fingerprint", lambda path: pytest.fail(f"read {path}"))
        found = survey(folder)
    assert names(found.new, photo_library) == ["another size.jpg"]


def test_a_new_file_is_not_opened_when_photos_of_its_size_are_in_their_places(photo_library, folder, tmp_path,
                                                                             monkeypatch):
    """Some cameras round the size of their files, so that many are the same."""
    known(photo_library, "a.jpg")
    other = tmp_path / "other"
    other.mkdir()
    folders.add(other)
    (other / "b.jpg").write_bytes((photo_library.folder / "a.jpg").read_bytes()[::-1])
    db.insert_metadata(other / "b.jpg", {})
    (photo_library.folder / "new.jpg").write_bytes((other / "b.jpg").read_bytes()[1:] + b"x")
    monkeypatch.setattr(surveying, "fingerprint", lambda path: pytest.fail(f"read {path}"))
    assert names(survey(folder).new, photo_library) == ["new.jpg"]


def test_a_new_date_alone_is_only_stored(photo_library, folder):
    media_id = known(photo_library, "a.jpg")
    touch(photo_library.folder / "a.jpg")
    assert survey(folder).changed == []
    row = photo_library.row(media_id)
    assert row["File_Date"] == (photo_library.folder / "a.jpg").stat().st_mtime_ns and row["Changed"] == 0


def test_a_changed_file_is_analyzed_again(photo_library, folder):
    media_id = known(photo_library, "a.jpg")
    path = photo_library.write("a.jpg", color=(0, 0, 255))
    touch(path)
    for _ in range(2):  # until that has succeeded
        assert survey(folder).changed == [str(path)]
        assert photo_library.row(media_id)["Changed"] == 1
        assert not db.has_been_processed(path)
    db.insert_metadata(path, {"objects": {}})
    assert db.has_been_processed(path)
    found = survey(folder)
    assert (found.new, found.changed) == ([], [])


def test_a_changed_photo_keeps_what_was_corrected(photo_library, folder):
    vector = np.array([1, 0], np.float32)
    path = photo_library.write("a.jpg")
    face = {"label": "Person 1", "box": [1, 1, 20, 20], "confidence": 0.9}
    media_id = known(photo_library, "a.jpg", faces=[face], perceptual_hash=5,
                     embeddings={"model": "m", "frames": [(0.0, vector)]})
    db.correct_face_tag(media_id, "Person 1", "Anna", face["box"])
    db.set_object_tag(media_id, "our farm", "add")
    photo_library.write("a.jpg", color=(0, 0, 255))
    touch(path)
    survey(folder)

    db.insert_metadata(path, {"objects": {"car": 0.9}})

    about = db.get_metadata(media_id)
    assert {"our farm", "car"} == set(about["objects"])
    assert [face["label"] for face in about["faces"]] == ["Anna"]
    assert db.load_media_embeddings(media_id, "m")[2] is None
    assert photo_library.row(media_id)["Perceptual_Hash"] is None


def test_the_preview_of_the_old_content_goes(photo_library, folder):
    from analyzer import categorize
    from utils import previews

    media_id, copy = known(photo_library, "a.jpg"), photo_library.folder / "copy.jpg"
    path = photo_library.folder / "a.jpg"
    old = photo_library.row(media_id)["Fingerprint"]
    previews.make(str(path), old, False)
    shutil.copy2(path, copy)
    copied = db.insert_metadata(copy, {})
    look = categorize.Look({"objects": {}}, lambda rejected_faces, source: [])
    for changed, kept in ((path, True), (copy, False)):  # the copy still needs it at first
        photo_library.write(changed.name, color=(0, 0, 255))
        touch(changed)
        survey(folder)
        categorize.save_look(str(changed), look)
        assert os.path.exists(previews.location(old, False)) is kept
    assert copied != media_id


# Files that moved

def test_a_moved_photo_keeps_number_tags_faces_and_hiding(photo_library, folder, untouched):
    media_id = known(photo_library, "a.jpg", faces=[{"label": "Anna", "box": [1, 1, 9, 9], "confidence": 0.9}])
    before = db.get_metadata(media_id)
    hide(media_id)
    (photo_library.folder / "trip").mkdir()
    os.rename(photo_library.folder / "a.jpg", photo_library.folder / "trip" / "b.jpg")
    with untouched(photo_library.folder):
        found = survey(folder)
    assert (found.new, found.moved, found.missing) == ([], 1, 0)
    assert in_database(photo_library, media_id) == ("trip/b.jpg", False)
    assert db.get_metadata(media_id) == before and media_id in photos.not_shown()


def test_a_photo_moved_from_another_listed_folder_is_recognized(photo_library, tmp_path):
    (tmp_path / "second").mkdir()
    second = folders.get(folders.add(tmp_path / "second")["id"])
    media_id = known(photo_library, "a.jpg")
    os.rename(photo_library.folder / "a.jpg", tmp_path / "second" / "a.jpg")
    assert survey(second).moved == 1
    assert photo_library.row(media_id)["Path"] == str(tmp_path / "second" / "a.jpg")


def test_a_photo_moved_out_of_an_unticked_folder_is_shown(photo_library, folder):
    media_id = known(photo_library, "out/a.jpg")
    folders.choose(photo_library.folder / "out", False)
    os.rename(photo_library.folder / "out" / "a.jpg", photo_library.folder / "a.jpg")
    assert survey(folder).moved == 1
    assert media_id not in photos.not_shown()


def test_a_missing_photo_that_appears_elsewhere_later_is_recognized(photo_library, folder, tmp_path):
    known(photo_library, "stays.jpg")
    media_id = known(photo_library, "a.jpg")
    shutil.move(photo_library.folder / "a.jpg", tmp_path / "a.jpg")
    assert survey(folder).missing == 1
    shutil.move(tmp_path / "a.jpg", photo_library.folder / "b.jpg")
    assert survey(folder).moved == 1
    assert in_database(photo_library, media_id) == ("b.jpg", False)


def test_a_renamed_subfolder_with_identical_copies_keeps_each_photo(photo_library, folder):
    first = known(photo_library, "old/a.jpg")
    shutil.copy2(photo_library.folder / "old" / "a.jpg", photo_library.folder / "old" / "b.jpg")
    second = known(photo_library, "old/b.jpg")
    os.rename(photo_library.folder / "old", photo_library.folder / "new")
    found = survey(folder)
    assert (found.new, found.moved, found.missing) == ([], 2, 0)
    assert in_database(photo_library, first)[0] == "new/a.jpg"
    assert in_database(photo_library, second)[0] == "new/b.jpg"


def test_a_photo_is_not_guessed_among_several_lost_copies(photo_library, folder):
    known(photo_library, "a.jpg")
    shutil.copy2(photo_library.folder / "a.jpg", photo_library.folder / "b.jpg")
    known(photo_library, "b.jpg")
    os.rename(photo_library.folder / "a.jpg", photo_library.folder / "c.jpg")
    os.remove(photo_library.folder / "b.jpg")
    found = survey(folder)
    assert (names(found.new, photo_library), found.moved, found.missing) == (["c.jpg"], 0, 2)


def test_renumbered_photos_keep_their_own_tags(photo_library, folder):
    """2 was renamed to 3, then 1 to 2, and 5 and 6 changed places."""
    ids = {name: known(photo_library, f"{name}.jpg") for name in "1256"}
    for old, new in (("2", "3"), ("1", "2"), ("5", "x"), ("6", "5"), ("x", "6")):
        os.rename(photo_library.folder / f"{old}.jpg", photo_library.folder / f"{new}.jpg")
    for name in "256":
        touch(photo_library.folder / f"{name}.jpg")
    found = survey(folder)
    assert (found.new, found.changed, found.moved, found.missing) == ([], [], 4, 0)
    assert {name: in_database(photo_library, media_id)[0] for name, media_id in ids.items()} == {
        "1": "2.jpg", "2": "3.jpg", "5": "6.jpg", "6": "5.jpg"}


def test_a_photo_written_over_another_is_a_change(photo_library, folder):
    """The other one is gone for good, so its row has nowhere to go."""
    first, second = known(photo_library, "1.jpg"), known(photo_library, "2.jpg")
    hide(first)
    os.replace(photo_library.folder / "1.jpg", photo_library.folder / "2.jpg")
    touch(photo_library.folder / "2.jpg")
    found = survey(folder)
    assert (names(found.changed, photo_library), found.moved, found.missing) == (["2.jpg"], 0, 1)
    db.insert_metadata(photo_library.folder / "2.jpg", {})
    assert {first, second} <= photos.not_shown(), "the hidden photo came back under another name"


# Copies

def test_a_copy_of_a_hidden_photo_is_hidden_too(photo_library, folder):
    media_id = known(photo_library, "a.jpg")
    hide(media_id)
    shutil.copy2(photo_library.folder / "a.jpg", photo_library.folder / "copy.jpg")
    assert names(survey(folder).new, photo_library) == ["copy.jpg"]
    copy = known(photo_library, "copy.jpg")
    assert copy != media_id and copy in photos.not_shown()


def test_a_copy_of_a_photo_in_an_unticked_folder_is_shown(photo_library, folder):
    known(photo_library, "out/a.jpg")
    folders.choose(photo_library.folder / "out", False)
    shutil.copy2(photo_library.folder / "out" / "a.jpg", photo_library.folder / "a.jpg")
    assert names(survey(folder).new, photo_library) == ["a.jpg"]
    assert known(photo_library, "a.jpg") not in photos.not_shown()


def test_a_photo_in_a_folder_that_is_not_connected_has_not_moved(photo_library, tmp_path):
    """Its file may well still be there, and this one a copy."""
    (tmp_path / "second").mkdir()
    second = folders.get(folders.add(tmp_path / "second")["id"])
    media_id = known(photo_library, "a.jpg")
    shutil.copy2(photo_library.folder / "a.jpg", tmp_path / "second" / "a.jpg")
    os.rename(photo_library.folder, tmp_path / "unplugged")
    assert survey(second).new == [str(tmp_path / "second" / "a.jpg")]
    assert photo_library.row(media_id)["Path"] == str(photo_library.folder / "a.jpg")


# Missing files

def test_a_missing_photo_leaves_the_pages_and_comes_back(photo_library, folder, tmp_path):
    media_id = known(photo_library, "a.jpg")
    known(photo_library, "b.jpg")
    shutil.move(photo_library.folder / "a.jpg", tmp_path / "a.jpg")
    assert survey(folder).missing == 1
    assert media_id in photos.not_shown()
    since = photo_library.row(media_id)["Missing_Since"]
    assert survey(folder).missing == 0 and photo_library.row(media_id)["Missing_Since"] == since
    shutil.move(tmp_path / "a.jpg", photo_library.folder / "a.jpg")
    found = survey(folder)
    assert (found.back, found.new, found.changed) == (1, [], [])
    assert media_id not in photos.not_shown()


def test_a_folder_that_cannot_be_opened_changes_nothing(photo_library, folder, tmp_path):
    media_id = known(photo_library, "a.jpg")
    os.rename(photo_library.folder, tmp_path / "unplugged")
    found = survey(folder)
    assert (found.state, found.missing) == ("away", 0)
    assert folders.listed()[0].state == "away" and media_id not in photos.not_shown()
    os.rename(tmp_path / "unplugged", photo_library.folder)
    assert survey(folder).state == folders.listed()[0].state == "ready"


def test_a_suddenly_empty_folder_changes_nothing(photo_library, folder):
    """A drive that is not mounted looks like this on Linux."""
    media_id = known(photo_library, "a.jpg")
    os.remove(photo_library.folder / "a.jpg")
    found = survey(folder)
    assert (found.state, found.missing) == ("empty", 0)
    assert folders.listed()[0].state == "empty" and media_id not in photos.not_shown()


def test_a_folder_that_never_had_photos_is_ready(photo_library, folder):
    assert survey(folder).state == "ready"
    assert folders.listed()[0].last_scan is not None


@pytest.fixture
def failing(monkeypatch):
    """Lets folders fail to open: failing(lambda path, count: ...)."""
    real, count = os.scandir, [0]

    def install(fails):
        def scandir(path):
            count[0] += 1
            if fails(os.fspath(path), count[0]):
                raise OSError("the network name is no longer available")
            return real(path)
        monkeypatch.setattr(surveying.os, "scandir", scandir)
    return install


def test_a_connection_lost_during_the_walk_marks_nothing_missing(photo_library, folder, failing):
    ids = [known(photo_library, f"{name}/a.jpg") for name in "abc"]
    os.remove(photo_library.folder / "a" / "a.jpg")
    failing(lambda path, count: count > 2)
    found = survey(folder)
    assert (found.state, found.missing) == ("away", 0)
    assert not photos.not_shown() & set(ids)


def test_a_subfolder_that_cannot_be_read_keeps_its_photos(photo_library, folder, failing):
    locked, gone = known(photo_library, "locked/deeper/a.jpg"), known(photo_library, "b.jpg")
    known(photo_library, "c.jpg")
    os.remove(photo_library.folder / "b.jpg")
    failing(lambda path, count: path.endswith("locked"))
    found = survey(folder)
    assert (found.state, found.missing) == ("ready", 1)
    assert photos.not_shown() == {gone} and locked


def test_a_folder_of_which_nothing_can_be_read_is_not_called_empty(photo_library, folder, failing):
    known(photo_library, "locked/a.jpg")
    failing(lambda path, count: path.endswith("locked"))
    assert survey(folder).state == "ready"


# What is left out

HELPERS = [".hidden", "@eaDir", "#recycle", "$RECYCLE.BIN", "System Volume Information", "lost+found"]


def test_helper_folders_and_sortapix_itself_are_skipped(photo_library, folder, monkeypatch):
    app = photo_library.folder / "SortaPix"
    monkeypatch.setattr(surveying, "PROGRAM", str(app))
    own = [f"SortaPix/{name}" for name in ("data", "static", ".venv", ".venv-update")]
    for name in (*HELPERS, *own):
        photo_library.write(f"{name}/deeper/a.jpg")
    photo_library.write("._a.jpg")
    photo_library.write("data/a.jpg")
    photo_library.write("SortaPix/media/a.jpg")
    assert names(survey(folder).new, photo_library) == ["SortaPix/media/a.jpg", "data/a.jpg"]


def test_sortapix_keeps_out_of_its_own_folders_wherever_they_are(photo_library, folder, monkeypatch):
    for setting in ("THUMBNAIL_DIR", "PEOPLE_DIR"):
        monkeypatch.setattr(f"config.{setting}", str(photo_library.folder / setting))
        photo_library.write(f"{setting}/a.jpg")
    assert survey(folder).new == []


@pytest.mark.parametrize("setting", ["./thumbs", "thumbs/", "data/../thumbs"])
def test_its_own_folders_are_known_however_the_settings_spell_them(photo_library, folder, monkeypatch, setting):
    monkeypatch.setattr(surveying, "PROGRAM", str(photo_library.folder))
    monkeypatch.setattr("config.THUMBNAIL_DIR", setting)
    photo_library.write("thumbs/deeper/a.jpg")
    assert survey(folder).new == []
    assert survey(folder, photo_library.folder / "thumbs" / "deeper").new == []


def test_links_are_not_followed(photo_library, folder, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.copy2(photo_library.write("a.jpg"), outside / "b.jpg")
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(photo_library.folder / "link"), str(outside)],
                       check=True, capture_output=True)
    else:
        os.symlink(outside, photo_library.folder / "link")
    assert names(survey(folder).new, photo_library) == ["a.jpg"]


def test_nobody_gets_out_of_a_folder_through_a_link(photo_library, folder, tmp_path):
    """A place behind a link looks as if it were in the folder."""
    outside = tmp_path / "outside"
    (outside / "deeper").mkdir(parents=True)
    shutil.copy2(photo_library.write("a.jpg"), outside / "deeper" / "b.jpg")
    link = photo_library.folder / "link"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside)
    for place in (link, link / "deeper"):
        assert survey(folder, place).new == []
        assert surveying.subfolders(str(place), folder.path) == []
    assert surveying.subfolders(folder.path, folder.path) == []


def test_a_listed_folder_may_be_a_link_itself(photo_library, tmp_path):
    outside = tmp_path / "outside"
    (outside / "deeper").mkdir(parents=True)
    shutil.copy2(photo_library.write("a.jpg"), outside / "deeper" / "b.jpg")
    link = tmp_path / "link"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside)
    linked = folders.get(folders.add(link)["id"])
    assert survey(linked).new == [str(link / "deeper" / "b.jpg")]
    assert survey(linked, link / "deeper").new == [str(link / "deeper" / "b.jpg")]


def test_unticked_folders_are_not_opened(photo_library, folder, failing):
    for name in ("in", "out", "part/in", "part/out"):
        photo_library.write(f"{name}/a.jpg")
    photo_library.write("part/a.jpg")
    for name, included in (("out", False), ("part", False), ("part/in", True)):
        folders.choose(photo_library.folder / name, included)
    opened = []
    failing(lambda path, count: opened.append(path))
    assert names(survey(folder).new, photo_library) == ["in/a.jpg", "part/in/a.jpg"]
    assert not any(path.endswith("out") for path in opened)


def cloud(monkeypatch, *cloud_names):
    """Makes files look as if they were only in the cloud."""
    real = os.scandir

    class Entry:
        def __init__(self, entry):
            self.name, self.path, self.is_dir, self.is_symlink = entry.name, entry.path, entry.is_dir, entry.is_symlink
            self._entry = entry

        def stat(self, **options):
            facts = self._entry.stat(**options)
            if self.name not in cloud_names:
                return facts
            return types.SimpleNamespace(st_size=facts.st_size, st_mtime_ns=facts.st_mtime_ns + 1, st_mode=facts.st_mode,
                                         st_file_attributes=0x400000 | stat.FILE_ATTRIBUTE_REPARSE_POINT,
                                         st_reparse_tag=0x9000001A)

    class Listing:
        def __init__(self, path):
            self._listing = real(path)

        def __enter__(self):
            return map(Entry, self._listing)

        def __exit__(self, *error):
            self._listing.close()

    monkeypatch.setattr(surveying.os, "scandir", Listing)


def test_photos_only_in_the_cloud_are_not_opened_or_missing(photo_library, folder, monkeypatch):
    media_id = known(photo_library, "known.jpg")
    photo_library.write("new.jpg")
    cloud(monkeypatch, "known.jpg", "new.jpg")
    monkeypatch.setattr(surveying, "fingerprint", lambda path: pytest.fail("downloaded"))
    found = survey(folder)
    assert (found.online_only, found.new, found.changed, found.missing, found.state) == (1, [], [], 0, "ready")
    assert media_id not in photos.not_shown()


def test_the_folder_knows_how_many_photos_are_only_in_the_cloud(photo_library, folder, monkeypatch):
    photo_library.write("a/new.jpg")
    photo_library.write("b/new.jpg")
    with monkeypatch.context() as patch:
        cloud(patch, "new.jpg")
        survey(folder, photo_library.folder / "a")
        assert folders.listed()[0].only_online == 0, "only a scan of everything can tell"
        survey(folder)
        assert folders.listed()[0].only_online == 2
    survey(folder)
    assert folders.listed()[0].only_online == 0


def test_a_cloud_folder_is_opened(photo_library, folder, monkeypatch):
    photo_library.write("OneDrive album/a.jpg")
    cloud(monkeypatch, "OneDrive album")
    assert names(survey(folder).new, photo_library) == ["OneDrive album/a.jpg"]


# One subfolder

def test_one_subfolder_can_be_surveyed_alone(photo_library, folder):
    gone = [known(photo_library, "a/1.jpg"), known(photo_library, "b/1.jpg")]
    known(photo_library, "a/2.jpg")
    for name in "ab":
        os.remove(photo_library.folder / name / "1.jpg")
        photo_library.write(f"{name}/new.jpg")
    found = survey(folder, photo_library.folder / "a")
    assert (names(found.new, photo_library), found.missing) == (["a/new.jpg"], 1)
    assert photos.not_shown() == {gone[0]}


def test_a_subfolder_with_no_photo_left_is_not_a_lost_drive(photo_library, folder):
    media_id = known(photo_library, "a/1.jpg")
    known(photo_library, "b/1.jpg")
    os.remove(photo_library.folder / "a" / "1.jpg")
    found = survey(folder, photo_library.folder / "a")
    assert (found.state, found.missing) == ("ready", 1) and media_id in photos.not_shown()


def test_photos_stored_while_a_folder_is_walked_are_left_alone(photo_library, folder, monkeypatch):
    """An upload can arrive meanwhile."""
    known(photo_library, "a.jpg")
    real = surveying.walk
    stored = []

    def walk(*args):
        found = real(*args)
        stored.append(known(photo_library, "upload.jpg"))
        return found

    monkeypatch.setattr(surveying, "walk", walk)
    assert survey(folder).missing == 0
    assert not photos.not_shown() & set(stored)
