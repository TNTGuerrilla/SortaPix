"""python main_web.py --erase: what is stored about removed photos goes, and
the photos themselves stay."""
import os
import shutil
import socket
import sqlite3
from pathlib import Path

import numpy as np
import pytest

import launcher
from backend import erase
from database import db, folders, stack_store
from utils import face_sources, previews
from utils.image import save_identity, save_identity_reference

CROP = np.full((40, 40, 3), 90, np.uint8)
VECTOR = np.ones(4, np.float32)
SECRET = "xylophone4711"


@pytest.fixture(autouse=True)
def not_running(monkeypatch, tmp_path):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        monkeypatch.setattr(launcher, "PORT", free.getsockname()[1])
    monkeypatch.setattr(launcher, "ROOT", tmp_path / "program")


@pytest.fixture
def answer(monkeypatch):
    def give(text):
        monkeypatch.setattr("builtins.input", lambda question="": text)
    return give


def store(library, name, person, *text):
    path = library.write(name)
    media_id = db.insert_metadata(path, {
        "objects": {"tractor": 0.9}, "text": list(text),
        "faces": [{"label": person, "box": [1, 1, 9, 9], "confidence": 0.9}],
        "embeddings": {"model": "m", "frames": [(0.0, np.ones(2, np.float32))]}})
    content = library.row(media_id)["Fingerprint"]
    previews.make(str(path), content, False)
    return media_id, content


@pytest.fixture
def library(photo_library):
    """Photos that stay, and one each in a removed and an unticked folder, and
    one whose file is gone."""
    second = photo_library.root / "second"
    second.mkdir()
    folder_id = folders.add(second)["id"]
    photo_library.kept = store(photo_library, "a.jpg", "Anna", "hello")
    photo_library.unticked = store(photo_library, "private/b.jpg", "Ben", SECRET)
    photo_library.missing = store(photo_library, "c.jpg", "Cleo")
    os.remove(photo_library.folder / "c.jpg")
    shutil.copy2(photo_library.write("d.jpg"), second / "d.jpg")
    os.remove(photo_library.folder / "d.jpg")
    media_id = db.insert_metadata(second / "d.jpg", {"faces": [{"label": "Anna", "box": [1, 1, 9, 9], "confidence": 0.9}]})
    photo_library.removed = media_id, photo_library.row(media_id)["Fingerprint"]
    folders.choose(photo_library.folder / "private", False)
    folders.remove(folder_id)
    conn = db._connect()
    conn.execute("UPDATE Media SET Missing_Since = 1 WHERE ID = ?", (photo_library.missing[0],))
    conn.commit()
    conn.close()
    return photo_library


def everything(library):
    conn = sqlite3.connect(db.DB_PATH)
    stored = list(conn.iterdump())
    conn.close()
    return stored, {path: path.read_bytes() for path in library.root.rglob("*") if path.is_file()}


def test_it_says_what_would_go_and_waits_for_the_word(library, answer, capsys):
    before = everything(library)
    for text in ("", "yes", "erase it", "n"):
        answer(text)
        erase.run_from_terminal()
        out = capsys.readouterr().out
        assert "Nothing was erased." in out
        assert everything(library) == before
    lines = [line.strip() for line in out.splitlines()]
    assert f"1 in {library.folder / 'private'} (unticked)" in lines
    assert f"1 in {library.root / 'second'} (removed)" in lines
    assert "1 whose files are missing" in lines


def test_the_word_erases_it_and_leaves_the_files(library, answer, capsys, untouched):
    answer(" Erase ")
    with untouched(library.folder), untouched(library.root / "second"):
        erase.run_from_terminal()
    assert "3 photos" in capsys.readouterr().out
    conn = sqlite3.connect(db.DB_PATH)
    assert conn.execute("SELECT ID FROM Media").fetchall() == [(library.kept[0],)]
    assert conn.execute("SELECT Description FROM Person").fetchall() == [("Anna",)]
    for table in ("MediaXREFPerson", "MediaEmbedding", "MediaXREFObject", "MediaXREFText"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (1,), table
    conn.close()
    assert SECRET.encode() not in open(db.DB_PATH, "rb").read(), "read text is still in the file"
    assert os.path.exists(previews.location(library.kept[1], False))
    for _media_id, content in (library.unticked, library.missing, library.removed):
        assert not os.path.exists(previews.location(content, False))


def test_folders_afterwards(library, answer):
    answer("erase")
    erase.run_from_terminal()
    assert folders.known() == [str(library.folder)]
    assert not folders.rules().included(library.folder / "private"), "it must not come back with the next scan"
    second = folders.add(library.root / "second")
    assert not second["ticked"] and folders.rules().included(library.root / "second" / "d.jpg")


def test_faces_from_erased_photos_go(library, answer):
    people = library.root / "people"
    kept, gone = library.kept[1], library.unticked[1]
    save_identity("Anna", CROP, VECTOR, source=kept)
    save_identity_reference("Anna", CROP, VECTOR, source=gone)
    save_identity_reference("Anna", CROP, VECTOR, source=kept)
    save_identity("Ben", CROP, VECTOR, source=gone)
    save_identity("Old", CROP, VECTOR)
    save_identity("Picture", CROP, VECTOR, source=kept)
    face_sources.write(people / "Picture.jpg", picture=gone)
    save_identity("Learned", CROP, VECTOR, source=kept)
    face_sources.write(people / "Learned.jpg", embedding=gone)
    answer("erase")
    erase.run_from_terminal()
    assert sorted(path.relative_to(people).as_posix() for path in people.rglob("*") if path.is_file()) == [
        "Anna.jpg", "Anna.npy", "Anna.source", "Anna/refs/001.jpg", "Anna/refs/001.npy", "Anna/refs/001.source",
        "Old.jpg", "Old.npy"]


def test_what_a_copy_still_needs_is_kept(library, answer):
    """The same photo is also in a ticked folder."""
    shutil.copy2(library.folder / "private" / "b.jpg", library.folder / "copy.jpg")
    db.insert_metadata(library.folder / "copy.jpg", {})
    crop = save_identity("Ben", CROP, VECTOR, source=library.unticked[1])
    answer("erase")
    erase.run_from_terminal()
    assert os.path.exists(crop) and os.path.exists(previews.location(library.unticked[1], False))


def test_pictures_of_albums_with_erased_photos_go(library, answer):
    folder = library.root / "previews" / "albums"
    previews.collage([previews.location(content, False) for _id, content in (library.kept, library.unticked)])
    covers = [folder / f"7-{media_id}.jpg" for media_id in (library.kept[0], library.unticked[0])]
    for cover in covers:
        cover.write_bytes(b"cover")
    answer("erase")
    erase.run_from_terminal()
    assert list(folder.iterdir()) == [covers[0]]


def test_a_copy_of_the_library_from_an_update_goes_too(library, answer):
    backup = launcher.ROOT / launcher.UPDATES / "backup" / "metadata.db"
    backup.parent.mkdir(parents=True)
    backup.write_bytes(b"the library before the update")
    answer("erase")
    erase.run_from_terminal()
    assert not backup.exists()


def test_the_rest_of_a_stack_stays_a_stack(photo_library, answer):
    ids = [photo_library.add(name) for name in ("a.jpg", "b.jpg", "out/c.jpg")]
    stack_store.stack_together(ids)
    folders.choose(photo_library.folder / "out", False)
    answer("erase")
    erase.run_from_terminal()
    assert [member["id"] for member in stack_store.stack_members(ids[0])] == ids[:2]


def test_nothing_to_erase(photo_library, capsys, monkeypatch):
    photo_library.add("a.jpg")
    monkeypatch.setattr("builtins.input", lambda *args: pytest.fail("asked"))
    erase.run_from_terminal()
    assert "There is nothing to erase." in capsys.readouterr().out


def test_a_closed_terminal_erases_nothing(library, monkeypatch, capsys):
    def end(question=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", end)
    erase.run_from_terminal()
    assert "Nothing was erased." in capsys.readouterr().out


def test_sortapix_has_to_be_stopped(library, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda *args: pytest.fail("asked"))
    with socket.socket() as server:
        server.bind(("127.0.0.1", launcher.PORT))
        server.listen()
        erase.run_from_terminal()
    assert capsys.readouterr().out.strip() == "Stop SortaPix first, then run this again."


def test_the_command(monkeypatch):
    done = []
    monkeypatch.setattr(erase, "run_from_terminal", lambda: done.append(1))
    monkeypatch.setattr(launcher, "ROOT", Path.cwd())
    assert launcher.main(["--erase"]) == 0 and done == [1]
