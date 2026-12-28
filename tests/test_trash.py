"""Deleting the file of a photo, and getting it back. Whatever happens on the
way, there is one file and one row for it, and nothing else is touched."""
import errno
import os
import shutil
import sqlite3
import subprocess
import threading
from contextlib import contextmanager

import pytest

from backend import erase, relocate, survey, trash
from database import db, folders, photos, stack_store, viewer
from test_photos_are_never_changed import read_only
from utils import previews
from utils.fingerprint import describe

DAY = 24 * 60 * 60


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 1_800_000_000.0

        @classmethod
        def days(cls, number):
            """SortaPix runs for some days, and looks at the trash on each."""
            for _ in range(number):
                cls.now += DAY
                trash.count_days()

    monkeypatch.setattr(trash, "_now", lambda: Clock.now)
    return Clock


@pytest.fixture
def folder(photo_library):
    [one] = folders.listed()
    return one


def files(photo_library):
    """{address in the folder: content} of every file, those in the trash too."""
    return {path.relative_to(photo_library.folder).as_posix(): path.read_bytes()
            for path in photo_library.folder.rglob("*") if path.is_file()}


def deleted():
    return {photo.id for photo, _days in trash.listed(100)[0]}


def interrupt(monkeypatch, action, media_id, step="_settle"):
    """SortaPix ends in the middle of deleting or restoring."""
    def interrupted(*_args):
        raise Stopped

    with monkeypatch.context() as patch:
        patch.setattr(trash, step, interrupted)
        with pytest.raises(Stopped):
            getattr(trash, action)(media_id)


@contextmanager
def another_drive(photo_library):
    """Meanwhile another drive has the address of the folder."""
    aside = photo_library.folder.rename(photo_library.root / "aside")
    photo_library.write("holiday.jpg")
    yield
    shutil.rmtree(photo_library.folder)
    aside.rename(photo_library.folder)


def link_to(place, target):
    """A folder that leads somewhere else."""
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(place), str(target)], check=True, capture_output=True)
    else:
        place.symlink_to(target, target_is_directory=True)


# Delete and restore

def test_deleting_and_restoring_leave_everything_as_it_was(photo_library, folder):
    media_id, other = photo_library.add("trip/a.jpg"), photo_library.add("trip/b.jpg")
    db.set_object_tag(media_id, "our farm", "add")
    db.create_album("Trip")
    db.add_media_to_album("Trip", media_id)
    stack_store.stack_together([media_id, other])
    photos.rename(photos.find(media_id), "Our farm")
    with viewer.seeing(5):
        photos.hide([media_id])
    row, about, before = photo_library.row(media_id), db.get_metadata(media_id), files(photo_library)
    date = os.stat(row["Path"]).st_mtime_ns

    with viewer.seeing(6):
        trash.delete(media_id)
        assert photos.find(media_id) is None and not photos.is_shown(media_id) and media_id in photos.not_shown()
        assert files(photo_library) == {f".sortapix-trash/{media_id}/trip/a.jpg": before["trip/a.jpg"],
                                        "trip/b.jpg": before["trip/b.jpg"]}
        [(photo, days)], count = trash.listed(100)
        assert (photo.id, photo.name, days, count) == (media_id, "Our farm.jpg", 30, 1)
        assert trash.restore(media_id) == row["Path"]
        assert deleted() == set()

    assert files(photo_library) == before and os.stat(row["Path"]).st_mtime_ns == date
    assert not (photo_library.folder / ".sortapix-trash").exists()
    assert photo_library.row(media_id) == row and db.get_metadata(media_id) == about
    assert db.album_picture_ids(db.get_albums()[0]["id"]) == []  # still hidden for someone
    with viewer.seeing(5):
        assert not photos.is_shown(media_id)
    with viewer.seeing(6):
        assert photos.is_shown(media_id)


def test_a_scan_neither_misses_nor_finds_it(photo_library, folder):
    media_id, kept = photo_library.add("a.jpg"), photo_library.add("b.jpg")
    trash.delete(media_id)
    found = survey.survey(folder)
    assert (found.new, found.changed, found.moved, found.missing, found.state) == ([], [], 0, 0, folders.READY)
    assert deleted() == {media_id} and photos.missing(10) == ([], 0)
    trash.delete(kept)
    assert survey.survey(folder).state == folders.READY, "a folder whose photos were all deleted is no lost drive"
    assert survey.walk(str(photo_library.folder / ".sortapix-trash"), folders.rules()) == ([], [])


def test_a_copy_that_turns_up_is_a_new_photo(photo_library, folder):
    media_id = photo_library.add("a.jpg")
    copy = photo_library.folder / "copy.jpg"
    shutil.copy2(photo_library.folder / "a.jpg", copy)
    trash.delete(media_id)
    found = survey.survey(folder)
    assert (found.new, found.moved) == ([str(copy)], 0) and deleted() == {media_id}


def test_deleting_during_a_scan(photo_library, folder, monkeypatch):
    """The scan has read the library, but not yet the folder."""
    ids = [photo_library.add("a.jpg"), photo_library.add("b.jpg")]
    # Of one, there is a copy that the scan could take for the photo itself.
    shutil.copy2(photo_library.folder / "a.jpg", photo_library.folder / "copy.jpg")
    real = survey.walk

    def walk(*args):
        for media_id in ids:
            trash.delete(media_id)
        return real(*args)

    monkeypatch.setattr(survey, "walk", walk)
    survey.survey(folder)
    for row in map(photo_library.row, ids):
        assert row["Missing_Since"] is None and folders.trash_parts(row["Path"]) and os.path.exists(row["Path"])


def test_restoring_overwrites_nothing(photo_library, folder):
    media_id = photo_library.add("a.jpg")
    content = files(photo_library)["a.jpg"]
    trash.delete(media_id)
    photo_library.write("a.jpg", color=(1, 2, 3))
    # The library knows this one, but its file is gone for now.
    photo_library.add("a (2).jpg")
    (photo_library.folder / "a (2).jpg").unlink()
    newer = files(photo_library)["a.jpg"]
    assert trash.restore(media_id) == str(photo_library.folder / "a (3).jpg")
    assert files(photo_library) == {"a.jpg": newer, "a (3).jpg": content}
    assert photos.find(media_id).path == str(photo_library.folder / "a (3).jpg")


def test_a_removed_subfolder_is_made_again(photo_library, folder):
    media_id = photo_library.add("trip/day 1/a.jpg")
    trash.delete(media_id)
    shutil.rmtree(photo_library.folder / "trip")
    trash.restore(media_id)
    assert set(files(photo_library)) == {"trip/day 1/a.jpg"} and photos.is_shown(media_id)


def test_a_box_that_is_taken_is_left_alone(photo_library, folder):
    """As after starting over with an empty library, which counts from 1."""
    media_id = photo_library.add("a.jpg")
    old = photo_library.folder / ".sortapix-trash" / str(media_id) / "a.jpg"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"from before")
    trash.delete(media_id)
    assert old.read_bytes() == b"from before" and len(files(photo_library)) == 2
    trash.restore(media_id)
    assert old.read_bytes() == b"from before" and set(files(photo_library)) == {
        f".sortapix-trash/{media_id}/a.jpg", "a.jpg"}


def test_nothing_counts_or_lists_it(photo_library, folder):
    media_id = photo_library.add("trip/a.jpg")
    trash.delete(media_id)
    assert folders.counts([folder.path]) == {folder.path: (0, 0, 0)}
    assert folders.known_subfolders(folder.path) == []
    assert erase._find() == ({}, [])
    conn = db._connect()
    sql, values = folders.reachable()
    assert conn.execute(f"SELECT COUNT(*) FROM Media WHERE {sql}", values).fetchone() == (0,)
    conn.close()


def test_it_can_be_restored_after_its_folder_became_part_of_another(photo_library, folder):
    media_id = photo_library.add("a.jpg")
    trash.delete(media_id)
    folders.add(photo_library.root)
    assert trash.restore(media_id) == str(photo_library.folder / "a.jpg") and photos.is_shown(media_id)


def test_what_someone_hid_for_themselves_is_not_named_without_a_viewer(photo_library, folder):
    media_id = photo_library.add("a.jpg")
    with viewer.seeing(5):
        photos.hide([media_id])
    with viewer.seeing(6):
        trash.delete(media_id)
        assert deleted() == {media_id} and trash.find(media_id).id == media_id
    assert trash.listed(100) == ([], 0) and trash.find(media_id) is None


# Refusals

@pytest.fixture
def refused(photo_library):
    """Fails unless deleting is refused, and the folder and library stay as they are."""
    def refused(media_id, reason):
        before, row = files(photo_library), photo_library.row(media_id)
        places = set(photo_library.folder.rglob("*"))
        with pytest.raises(trash.Problem, match=reason):
            trash.delete(media_id)
        assert files(photo_library) == before and set(photo_library.folder.rglob("*")) == places
        assert photo_library.row(media_id) == row and trash.listed(100) == ([], 0)
    return refused


def test_a_read_only_folder(photo_library, folder, refused):
    media_id = photo_library.add("a.jpg")
    with read_only(photo_library.folder):
        refused(media_id, "may not change")
    assert photos.is_shown(media_id)


@pytest.mark.parametrize("error, reason", [
    (OSError(errno.EXDEV, "other drive"), "another drive"),
    (PermissionError(errno.EACCES, "no"), "may not change"),
    (OSError(errno.EROFS, "read only"), "may not change"),
    (OSError(errno.EIO, "broken"), "could not be moved")])
def test_a_file_that_cannot_be_moved(photo_library, folder, refused, monkeypatch, error, reason):
    media_id = photo_library.add("trip/a.jpg")

    def fail(*_args):
        raise error

    monkeypatch.setattr(trash, "_move", fail)
    refused(media_id, reason)
    assert photos.is_shown(media_id)


@pytest.mark.skipif(os.name != "nt", reason="only Windows keeps others from moving an open file")
def test_a_file_in_use(photo_library, folder, refused):
    media_id = photo_library.add("a.jpg")
    with open(photo_library.folder / "a.jpg", "rb"):
        refused(media_id, "in use")
    trash.delete(media_id)


def test_a_folder_that_is_not_connected(photo_library, folder, refused):
    media_id = photo_library.add("a.jpg")
    folders.set_state(folder.id, folders.AWAY)
    refused(media_id, "not connected")
    folders.set_state(folder.id, folders.READY)
    aside = photo_library.folder.rename(photo_library.root / "aside")
    with pytest.raises(trash.Problem, match="not connected"):
        trash.delete(media_id)
    aside.rename(photo_library.folder)
    folders.set_state(folder.id, folders.READY)
    assert photos.is_shown(media_id)


def test_a_file_that_is_not_what_the_library_knows(photo_library, folder, refused):
    changed, gone, touched = (photo_library.add(f"{name}.jpg") for name in "abc")
    photo_library.write("a.jpg", color=(9, 9, 9))
    refused(changed, "changed")
    (photo_library.folder / "b.jpg").unlink()
    refused(gone, "not found")
    os.utime(photo_library.folder / "c.jpg", ns=(1, 1))  # the same content
    trash.delete(touched)
    with pytest.raises(trash.Problem, match="not in the library"):
        trash.delete(touched)


def test_an_edit_that_keeps_size_and_date(photo_library, folder, refused):
    media_id = photo_library.add("a.jpg")
    path = photo_library.folder / "a.jpg"
    before, content = path.stat(), bytearray(path.read_bytes())
    content[-30] ^= 1
    path.write_bytes(content)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    refused(media_id, "changed")


@pytest.mark.parametrize("step", ["makedirs", "_note"])
def test_nothing_is_left_behind_by_one_that_fails(photo_library, folder, monkeypatch, step):
    media_id = photo_library.add("trip/a.jpg")
    real = os.makedirs

    def makedirs(path, *args, **kwargs):
        if str(path).endswith("trip"):
            raise FileNotFoundError(errno.ENOENT, "too long")
        return real(path, *args, **kwargs)

    def note(*_args):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(*((trash.os, "makedirs", makedirs) if step == "makedirs" else (trash, "_note", note)))
    with pytest.raises((trash.Problem, sqlite3.OperationalError)):
        trash.delete(media_id)
    assert not (photo_library.folder / ".sortapix-trash").exists() and photos.is_shown(media_id)


def test_a_place_behind_a_link(photo_library, folder, refused, untouched):
    outside = photo_library.root / "outside"
    outside.mkdir()
    media_id = photo_library.add("trip/a.jpg")
    shutil.move(photo_library.folder / "trip", outside / "trip")
    link_to(photo_library.folder / "trip", outside / "trip")
    with untouched(outside):
        refused(media_id, "link")


def test_a_trash_folder_that_leads_out_is_not_used(photo_library, folder, untouched):
    outside = photo_library.root / "outside"
    outside.mkdir()
    media_id = photo_library.add("a.jpg")
    link_to(photo_library.folder / ".sortapix-trash", outside)
    with untouched(outside), pytest.raises(trash.Problem, match="link"):
        trash.delete(media_id)
    assert (photo_library.folder / "a.jpg").exists() and photos.is_shown(media_id)


def test_restoring_is_refused_while_the_folder_is_off_the_list(photo_library, folder):
    media_id = photo_library.add("a.jpg")
    trash.delete(media_id)
    before = files(photo_library)
    folders.remove(folder.id)
    with pytest.raises(trash.Problem, match="not on the list"):
        trash.restore(media_id)
    assert files(photo_library) == before
    folders.add(photo_library.folder)
    trash.restore(media_id)
    assert photos.is_shown(media_id)
    with pytest.raises(trash.Problem, match="not in the trash"):
        trash.restore(media_id)


def test_restoring_what_was_taken_out_of_the_trash_by_hand(photo_library, folder):
    media_id = photo_library.add("a.jpg")
    trash.delete(media_id)
    shutil.rmtree(photo_library.folder / ".sortapix-trash")
    with pytest.raises(trash.Problem, match="no longer"):
        trash.restore(media_id)


def test_one_at_a_time(photo_library, folder):
    ids = [photo_library.add(f"{number}/a.jpg") for number in range(12)]
    for action in (trash.delete, trash.restore):
        threads = [threading.Thread(target=action, args=(media_id,)) for media_id in ids]
        [thread.start() for thread in threads]
        [thread.join() for thread in threads]
    assert len(files(photo_library)) == 12 and all(map(photos.is_shown, ids))


# Interruptions

class Stopped(BaseException):
    """The program ended here."""


@pytest.mark.parametrize("step", ["_note", "_move", "_settle"])
@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("action", ["delete", "restore"])
def test_after_an_interruption_there_is_one_file_and_one_row(photo_library, folder, monkeypatch, action, when, step):
    media_id = photo_library.add("trip/a.jpg")
    content = files(photo_library)["trip/a.jpg"]
    if action == "restore":
        trash.delete(media_id)
    real = getattr(trash, step)

    def interrupted(*args):
        if when == "after":
            real(*args)
        raise Stopped

    with monkeypatch.context() as patch:
        patch.setattr(trash, step, interrupted)
        with pytest.raises(Stopped):
            getattr(trash, action)(media_id)
    survey.survey(folder)  # whatever a scan makes of it before that
    trash.finish_interrupted()

    assert list(files(photo_library).values()) == [content]
    path = photo_library.row(media_id)["Path"]
    assert os.path.exists(path) and photo_library.row(media_id)["Missing_Since"] is None
    assert (folders.trash_parts(path) is not None) == (media_id in deleted()) != photos.is_shown(media_id)
    # And it goes on from there.
    if media_id in deleted():
        trash.restore(media_id)
    trash.delete(media_id)
    trash.restore(media_id)
    assert set(files(photo_library)) == {"trip/a.jpg"} and photos.is_shown(media_id)


def test_an_interruption_is_sorted_out_once_the_folder_is_back(photo_library, folder, monkeypatch):
    media_id = photo_library.add("a.jpg")

    def interrupted(*_args):
        raise Stopped

    with monkeypatch.context() as patch:
        patch.setattr(trash, "_settle", interrupted)
        with pytest.raises(Stopped):
            trash.delete(media_id)
    aside = photo_library.folder.rename(photo_library.root / "aside")
    trash.finish_interrupted()
    assert not photos.is_shown(media_id)
    aside.rename(photo_library.folder)
    trash.finish_interrupted()
    assert deleted() == {media_id}
    trash.restore(media_id)
    assert photos.is_shown(media_id)


def test_a_file_in_the_old_place_after_an_interruption_is_another_one(photo_library, folder, monkeypatch):
    media_id = photo_library.add("a.jpg")

    def interrupted(*_args):
        raise Stopped

    with monkeypatch.context() as patch:
        patch.setattr(trash, "_settle", interrupted)
        with pytest.raises(Stopped):
            trash.delete(media_id)
    photo_library.write("a.jpg", color=(1, 1, 1))
    trash.finish_interrupted()
    assert deleted() == {media_id} and len(files(photo_library)) == 2


def test_an_analysis_that_was_under_way_does_not_bring_it_back(photo_library, folder):
    media_id = photo_library.add("a.jpg")
    path = photos.find(media_id).path
    known = {"file": {"size": 1, "date": 1, "fingerprint": b"x"}}
    trash.delete(media_id)
    assert db.insert_metadata(path, known) is None
    # Another file may take its place.
    photo_library.write("a.jpg", color=(1, 1, 1))
    assert db.insert_metadata(path, {}) not in (None, media_id)


def test_an_undo_during_a_scan_does_not_make_it_missing(photo_library, folder, monkeypatch):
    media_id = photo_library.add("a.jpg")
    photo_library.add("b.jpg")
    real = survey.walk

    def walk(*args):
        trash.delete(media_id)
        found = real(*args)
        trash.restore(media_id)
        return found

    monkeypatch.setattr(survey, "walk", walk)
    survey.survey(folder)
    assert photos.is_shown(media_id)


@pytest.mark.parametrize("action", ["delete", "restore"])
def test_another_drive_at_that_address_settles_nothing(photo_library, folder, monkeypatch, action):
    media_id = photo_library.add("trip/a.jpg")
    if action == "restore":
        trash.delete(media_id)
    interrupt(monkeypatch, action, media_id)
    with another_drive(photo_library):
        trash.finish_interrupted()
        photo_library.write("trip/a.jpg", color=(1, 1, 1))
        trash.finish_interrupted()
    trash.finish_interrupted()
    assert (media_id in deleted(), photos.is_shown(media_id)) == (action == "delete", action == "restore")


def test_a_drive_that_fails_settles_nothing(photo_library, folder, monkeypatch):
    first, second = photo_library.add("a.jpg"), photo_library.add("b.jpg")
    interrupt(monkeypatch, "delete", first)
    interrupt(monkeypatch, "delete", second)
    real = os.lstat

    def lstat(path, *args, **kwargs):
        if str(path).endswith("a.jpg"):
            raise OSError(errno.EIO, "the network is gone")
        return real(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(trash.os, "lstat", lstat)
        trash.finish_interrupted()
        assert deleted() == {second}
    trash.finish_interrupted()
    assert deleted() == {first, second}


def test_a_library_that_is_busy_for_a_moment(photo_library, folder, monkeypatch):
    media_id = photo_library.add("a.jpg")
    real, tries = db._connect, []

    def connect():
        if (photo_library.folder / "a.jpg").exists() or len(tries) == 2:
            return real()
        tries.append(1)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(trash.db, "_connect", connect)
    trash.delete(media_id)
    assert deleted() == {media_id} and len(tries) == 2


def test_two_folders_that_lead_to_one_file(photo_library, folder):
    """Such as a drive letter and the network address behind it. What looks like
    a copy to tidy up is the only file."""
    media_id = photo_library.add("trip/only.jpg")
    before = files(photo_library)
    alias = photo_library.root / "alias"
    link_to(alias, photo_library.folder)
    folders.add(alias)
    second = db.insert_metadata(alias / "trip" / "only.jpg", {"file": describe(alias / "trip" / "only.jpg")})
    with pytest.raises(trash.Problem, match="twice"):
        trash.delete(second)
    assert files(photo_library) == before and photos.is_shown(media_id) and photos.is_shown(second)
    assert not (photo_library.folder / ".sortapix-trash").exists() and deleted() == set()


def test_when_it_cannot_be_put_back_it_stays_in_the_trash(photo_library, folder, monkeypatch):
    photo_library.add("only.jpg")
    before = files(photo_library)
    alias = photo_library.root / "alias"
    link_to(alias, photo_library.folder)
    folders.add(alias)
    second = db.insert_metadata(alias / "only.jpg", {"file": describe(alias / "only.jpg")})
    real = trash._move

    def move(source, target):
        if folders.trash_parts(source):
            raise PermissionError(errno.EACCES, "no")
        real(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(trash, "_move", move)
        with pytest.raises(trash.Problem, match="did not finish"):
            trash.delete(second)
    trash.finish_interrupted()
    assert deleted() == {second}
    trash.restore(second)
    assert files(photo_library) == before


def test_one_of_two_copies(photo_library, folder):
    media_id = photo_library.add("a.jpg")
    os.link(photo_library.folder / "a.jpg", photo_library.folder / "b.jpg")
    copy = photo_library.add("b.jpg")
    trash.delete(copy)
    assert photos.is_shown(media_id) and deleted() == {copy}


def test_restoring_when_only_its_subfolder_is_listed_now(photo_library, folder, clock):
    first, second = photo_library.add("trip/a.jpg"), photo_library.add("trip/b.jpg")
    trash.delete(first)
    trash.delete(second)
    folders.remove(folder.id)
    folders.add(photo_library.folder / "trip")
    trash.restore(first)
    assert photos.is_shown(first) and set(files(photo_library)) == {"trip/a.jpg", f".sortapix-trash/{second}/trip/b.jpg"}
    clock.days(31)
    trash.empty_old()
    assert set(files(photo_library)) == {"trip/a.jpg"} and photo_library.row(second) is None


# After 30 days

def test_a_wrong_clock_erases_nothing(photo_library, folder, clock):
    """A Raspberry Pi has none of its own, and starts in the past."""
    first, second = photo_library.add("a.jpg"), photo_library.add("b.jpg")
    right = clock.now
    clock.now = right - 60 * DAY
    trash.delete(first)
    clock.now = right
    trash.tidy()
    trash.delete(second)
    clock.now = right + 365 * DAY
    trash.tidy()
    clock.now = right + 60
    trash.tidy()
    assert deleted() == {first, second} and len(files(photo_library)) == 2
    assert all(days >= 28 for _photo, days in trash.listed(100)[0])
    # And it is not kept for a year because of that.
    clock.days(30)
    trash.empty_old()
    assert files(photo_library) == {}


def test_looking_often_makes_no_day_longer(photo_library, folder, clock):
    trash.delete(photo_library.add("a.jpg"))
    for _ in range(30 * 4 + 1):
        clock.now += 6 * 60 * 60 + 5
        trash.count_days()
    assert trash.listed(100)[0][0][1] == 0


def test_another_drive_on_that_day(photo_library, folder, clock):
    media_id = photo_library.add("trip/a.jpg")
    trash.delete(media_id)
    clock.days(31)
    with another_drive(photo_library):
        trash.empty_old()
        assert photo_library.row(media_id) is not None
    trash.empty_old()
    assert files(photo_library) == {} and photo_library.row(media_id) is None


def test_a_drive_that_fails_on_that_day(photo_library, folder, clock, monkeypatch):
    media_id = photo_library.add("a.jpg")
    photo_library.add("b.jpg")
    trash.delete(media_id)
    clock.days(31)
    real = os.lstat

    def lstat(path, *args, **kwargs):
        if str(path).endswith("a.jpg"):
            raise OSError(errno.EIO, "the network is gone")
        return real(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(trash.os, "lstat", lstat)
        trash.empty_old()
    assert photo_library.row(media_id) is not None and len(files(photo_library)) == 2


@pytest.mark.parametrize("what", ["the file", "the trash folder"])
def test_one_that_was_erased_by_hand_is_forgotten(photo_library, folder, clock, what):
    media_id = photo_library.add("a.jpg")
    photo_library.add("b.jpg")
    trash.delete(media_id)
    if what == "the file":
        os.unlink(photo_library.row(media_id)["Path"])
    else:
        shutil.rmtree(photo_library.folder / ".sortapix-trash")
    clock.days(31)
    trash.empty_old()
    assert photo_library.row(media_id) is None and set(files(photo_library)) == {"b.jpg"}


def test_after_30_days_the_file_and_what_was_known_are_erased(photo_library, folder, clock):
    from utils import face_sources

    media_id, other = photo_library.add("trip/a.jpg"), photo_library.add("trip/b.jpg")
    content = photos.find(media_id).fingerprint
    db.add_manual_face(media_id, "Anna", [1, 1, 20, 20])
    crop = photo_library.root / "people" / "Anna.jpg"
    crop.write_bytes(b"crop")
    face_sources.write(str(crop), picture=content)
    previews.make(photos.find(media_id).path, content, False)
    trash.delete(media_id)

    clock.days(29)
    clock.now += DAY - 60
    trash.tidy()
    [(_photo, days)], _count = trash.listed(100)
    assert days == 1 and crop.exists()

    clock.now += 120
    trash.tidy()
    assert set(files(photo_library)) == {"trip/b.jpg"} and not (photo_library.folder / ".sortapix-trash").exists()
    assert photo_library.row(media_id) is None and photo_library.row(other) is not None
    assert not crop.exists() and not os.path.exists(previews.location(content, False))
    assert deleted() == set() and "Anna" not in db.shown_people()


def test_the_running_app_forgets_the_face_too(photo_library, folder, clock, monkeypatch):
    import numpy as np

    from analyzer import faces, identities
    from utils import face_sources
    from utils.image import embedding_path_for, write_embedding

    known = identities.IdentityRegistry()
    monkeypatch.setattr(identities, "registry", known)
    media_id = photo_library.add("a.jpg")
    for name, source in (("Anna", photos.find(media_id).fingerprint), ("Ben", b"another photo")):
        crop = photo_library.root / "people" / f"{name}.jpg"
        crop.write_bytes(b"crop")
        vector = np.ones(faces.EMBEDDING_DIM, np.float32)
        write_embedding(embedding_path_for(str(crop)), vector)
        face_sources.write(str(crop), picture=source, embedding=source)
        known.add(name, vector)
    trash.delete(media_id)
    clock.days(31)
    trash.empty_old()
    assert set(known.labels()) == {"Ben"}


def test_a_copy_that_stays_keeps_its_preview(photo_library, folder, clock):
    media_id = photo_library.add("a.jpg")
    shutil.copy2(photo_library.folder / "a.jpg", photo_library.folder / "b.jpg")
    copy = photo_library.add("b.jpg")
    kept = previews.make(photos.find(copy).path, photos.find(copy).fingerprint, False)
    trash.delete(media_id)
    clock.days(31)
    trash.empty_old()
    assert photo_library.row(media_id) is None and os.path.exists(kept) and photos.is_shown(copy)


@pytest.mark.parametrize("why", ["away", "gone", "unticked", "removed"])
def test_nothing_is_erased_in_a_folder_that_is_not_in_use(photo_library, folder, clock, why):
    media_id = photo_library.add("trip/a.jpg")
    trash.delete(media_id)
    place = photo_library.folder
    if why == "away":
        folders.set_state(folder.id, folders.AWAY)
    elif why == "gone":
        place = photo_library.folder.rename(photo_library.root / "aside")
    elif why == "unticked":
        folders.choose(photo_library.folder / "trip", False)
    else:
        folders.remove(folder.id)
    clock.days(100)
    trash.empty_old()
    assert (place / ".sortapix-trash" / str(media_id) / "trip" / "a.jpg").exists()
    assert photo_library.row(media_id) is not None
    if why in ("unticked", "removed"):
        assert deleted() == set(), "it is out of view like the others there"


def test_only_what_is_in_its_box_is_ever_erased(photo_library, folder, clock, untouched):
    ids = [photo_library.add(f"{name}.jpg") for name in "abc"]
    outside = photo_library.root / "outside"
    outside.mkdir()
    (outside / "c.jpg").write_bytes(b"not ours")
    for media_id in ids:
        trash.delete(media_id)
    (photo_library.folder / "a.jpg").write_bytes(b"a new one")
    box = photo_library.folder / ".sortapix-trash"
    (box / "note.txt").write_text("by hand")
    # Addresses that lead elsewhere: a normal photo, up and out, and a link.
    conn = db._connect()
    conn.execute("UPDATE Media SET Path = ? WHERE ID = ?", (str(photo_library.folder / "a.jpg"), ids[0]))
    conn.execute("UPDATE Media SET Path = ? WHERE ID = ?",
                 (os.path.join(str(box), str(ids[1]), "..", "note.txt"), ids[1]))
    conn.commit()
    conn.close()
    shutil.rmtree(box / str(ids[2]))
    link_to(box / str(ids[2]), outside)
    clock.days(31)
    with untouched(outside), untouched(photo_library.folder):
        trash.empty_old()
    assert all(photo_library.row(media_id) is not None for media_id in ids)


def test_another_file_in_its_box_is_neither_erased_nor_restored(photo_library, folder, clock):
    """As when two libraries used one folder, and both counted from 1."""
    media_id = photo_library.add("a.jpg")
    trash.delete(media_id)
    boxed = photo_library.folder / ".sortapix-trash" / str(media_id) / "a.jpg"
    boxed.write_bytes(b"someone else's")
    with pytest.raises(trash.Problem, match="another file"):
        trash.restore(media_id)
    assert deleted() == {media_id}
    clock.days(31)
    trash.empty_old()
    assert boxed.read_bytes() == b"someone else's" and photo_library.row(media_id) is None


def test_nothing_stays_readable_in_the_file_of_the_library(photo_library, folder, clock):
    media_id = photo_library.add("a-very-private-place/a.jpg")
    [photo_library.add(f"{number}.jpg") for number in range(30)]
    photos.rename(photos.find(media_id), "a-very-private-name")
    db.insert_metadata(photos.find(media_id).path, {"text": ["averyprivateword"]})
    db.add_manual_face(media_id, "Averyprivateperson", [1, 1, 20, 20])

    def stored():
        with open(db.DB_PATH, "rb") as file:
            content = file.read()
        return [word for word in (b"a-very-private-place", b"a-very-private-name", b"averyprivateword",
                                  b"Averyprivateperson") if word in content]

    assert len(stored()) == 4
    trash.delete(media_id)
    clock.days(31)
    trash.empty_old()
    assert stored() == []


@pytest.mark.parametrize("why", ["unticked", "removed"])
def test_erase_also_forgets_what_was_deleted_in_a_folder_that_is_left_out(photo_library, folder, why):
    """Or it would be kept for good, as nothing is erased there after 30 days."""
    media_id, kept = photo_library.add("trip/a.jpg"), photo_library.add("trip/b.jpg")
    trash.delete(media_id)
    trash.delete(kept)
    if why == "unticked":
        folders.choose(photo_library.folder / "trip", False)
    else:
        folders.remove(folder.id)
    before = files(photo_library)
    chosen, lines = erase._find()
    assert set(chosen) == {media_id, kept}
    assert any("2 deleted ones" in line and "stay" in line and ".sortapix-trash" in line for line in lines), lines
    erase.erase(chosen)
    assert photo_library.row(media_id) is None and files(photo_library) == before


def test_one_that_cannot_be_erased_does_not_stop_the_others(photo_library, folder, clock, monkeypatch):
    first, second = photo_library.add("a.jpg"), photo_library.add("b.jpg")
    for media_id in (first, second):
        trash.delete(media_id)
    real = trash._erase_file

    def erase_file(path):
        if path.endswith("a.jpg"):
            raise PermissionError(errno.EACCES, "no")
        real(path)

    monkeypatch.setattr(trash, "_erase_file", erase_file)
    clock.days(31)
    trash.empty_old()
    assert photo_library.row(first) is not None and photo_library.row(second) is None
    monkeypatch.undo()


def test_a_write_protected_file_is_erased_as_well(photo_library, folder, clock):
    media_id = photo_library.add("a.jpg")
    os.chmod(photo_library.folder / "a.jpg", 0o444)
    trash.delete(media_id)
    clock.days(31)
    trash.empty_old()
    assert files(photo_library) == {} and photo_library.row(media_id) is None


# With other things that move files

def test_the_trash_moves_along_with_its_folder(photo_library, folder):
    media_id, kept = photo_library.add("trip/a.jpg"), photo_library.add("trip/b.jpg")
    trash.delete(media_id)
    new = photo_library.folder.rename(photo_library.root / "new place")
    relocate.start(folder.id, str(new))
    while relocate.progress(folder.id)["working"]:
        pass
    assert relocate.progress(folder.id)["not_found"] == 0 and relocate.progress(folder.id)["error"] is None
    relocate.move(folder.id)
    assert deleted() == {media_id}
    assert trash.restore(media_id) == str(new / "trip" / "a.jpg") and photos.is_shown(media_id)


@pytest.mark.parametrize("links", [True, False])
def test_a_file_never_replaces_another(photo_library, monkeypatch, links):
    if not links and os.name != "nt":
        def no_links(*_args, **_kwargs):
            raise PermissionError(errno.EPERM, "not on this drive")
        monkeypatch.setattr(os, "link", no_links)
    first, second = photo_library.write("a.jpg"), photo_library.write("b.jpg")
    before = files(photo_library)
    with pytest.raises(FileExistsError):
        trash._move(str(first), str(second))
    assert files(photo_library) == before
    trash._move(str(first), str(photo_library.folder / "c.jpg"))
    assert files(photo_library) == {"b.jpg": before["b.jpg"], "c.jpg": before["a.jpg"]}
