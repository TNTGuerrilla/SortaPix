"""Photos are added while the folders are still being looked through."""
import asyncio
import os
import threading
import types

import pytest

import backend.scanner as scanner
from analyzer.registry import models
from backend import survey as surveying
from database import db, folders, photos

PATIENCE = 10


@pytest.fixture(autouse=True)
def models_are_there(monkeypatch):
    monkeypatch.setattr(models, "analysis_failure", lambda: None)
    monkeypatch.setattr(models, "analysis_loading", lambda: [])


@pytest.fixture
def analyzer(photo_library, monkeypatch):
    """Stores photos without looking at them. `reached` is set once all of
    `wanted` are in the library."""
    from test_scanner_gate import _install_fake_app

    made = types.SimpleNamespace(added=[], wanted=set(), reached=threading.Event(), before=lambda path: None)

    def process_files(paths):
        for path in paths:
            made.before(path)
            db.insert_metadata(path, {})
            made.added.append(os.path.basename(path))
            if made.wanted <= set(made.added):
                made.reached.set()
            yield path, {"media_id": 1}, None

    _install_fake_app(monkeypatch, [])
    monkeypatch.setattr(scanner, "_analyze_files", process_files)
    return made


@pytest.fixture
def pause_at(analyzer, monkeypatch):
    """Hold the walk before it reads a folder, until the analyzer has added
    the photos that are wanted by then."""
    real = os.scandir

    def install(name, *wanted):
        analyzer.wanted = set(wanted)

        def scandir(path):
            if os.path.basename(str(path)) == name and threading.current_thread() is not threading.main_thread():
                assert analyzer.reached.wait(PATIENCE), f"only {analyzer.added} were added meanwhile"
            return real(path)

        monkeypatch.setattr(surveying.os, "scandir", scandir)

    return install


def scan(*args):
    asyncio.run(asyncio.wait_for(scanner.scan_unprocessed(*args), 3 * PATIENCE))


def test_photos_are_added_before_the_last_folder_was_read(photo_library, analyzer, pause_at):
    for name in ("a.jpg", "One/b.jpg", "Two/c.jpg"):
        photo_library.write(name)
    pause_at("Two", "a.jpg", "b.jpg")
    scan()
    assert analyzer.added == ["a.jpg", "b.jpg", "c.jpg"]


def test_a_moved_photo_waits_until_everything_was_read(photo_library, analyzer, pause_at, untouched):
    """What was corrected on it would be lost if it were taken for a new one."""
    moved = photo_library.add("Two/old.jpg")
    db.set_object_tag(moved, "tractor", "add")
    (photo_library.folder / "One").mkdir()
    os.rename(photo_library.folder / "Two/old.jpg", photo_library.folder / "One/renamed.jpg")
    photo_library.write("One/new, and first by name.jpg")
    (photo_library.folder / "Two/other.jpg").write_bytes(b"something else")
    pause_at("Two", "new, and first by name.jpg")
    with untouched(photo_library.folder):
        scan()
    assert photo_library.row(moved)["Path"] == str(photo_library.folder / "One/renamed.jpg")
    assert not photo_library.row(moved)["Missing_Since"]
    assert sorted(analyzer.added) == ["new, and first by name.jpg", "other.jpg"]


def test_a_photo_that_is_added_and_then_moved_during_the_walk_keeps_its_tags(photo_library, analyzer, monkeypatch):
    one, two = photo_library.write("One/a.jpg"), photo_library.folder / "Two"
    two.mkdir()
    analyzer.wanted = {"a.jpg"}
    real = os.scandir

    def scandir(path):
        if str(path) == str(two) and one.exists() and threading.current_thread() is not threading.main_thread():
            assert analyzer.reached.wait(PATIENCE)
            db.set_object_tag(db.media_id_for_path(str(one)), "tractor", "add")
            os.rename(one, two / "b.jpg")
        return real(path)

    with monkeypatch.context() as patch:
        patch.setattr(surveying.os, "scandir", scandir)
        scan()
    assert analyzer.added == ["a.jpg"] and photos.not_shown() == set()
    assert db.media_id_for_path(str(two / "b.jpg")) and not db.media_id_for_path(str(one))


def test_a_copy_that_was_added_meanwhile_keeps_its_place(photo_library, monkeypatch):
    """Its original is gone, and would be taken for a photo that moved there."""
    original, other = photo_library.add("a.jpg"), photo_library.add("gone.jpg")
    (photo_library.folder / "b.jpg").write_bytes((photo_library.folder / "a.jpg").read_bytes())
    for name in ("a.jpg", "gone.jpg"):
        (photo_library.folder / name).unlink()
    walk, copies = surveying.walk, []

    def walk_while_it_is_added(*args):
        found = walk(*args)
        copies.append(photo_library.add("b.jpg"))
        return found

    [folder] = folders.listed()
    with monkeypatch.context() as patch:
        patch.setattr(surveying, "walk", walk_while_it_is_added)
        surveying.survey(folder)
    assert photo_library.row(copies[0])["Path"].endswith("b.jpg") and photo_library.row(original)["Path"].endswith("a.jpg")
    assert photo_library.row(other)["Missing_Since"], "the rest is stored all the same"
    surveying.survey(folder)
    assert photo_library.row(original)["Missing_Since"] and not photo_library.row(copies[0])["Missing_Since"]


def test_a_folder_asked_for_during_a_scan_joins_it(photo_library, analyzer, tmp_path):
    """On a first start someone adds the second folder while the first one is
    scanned, which can take days."""
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        photo_library.write(name)
    (tmp_path / "second").mkdir()
    (tmp_path / "second" / "d.jpg").write_bytes(b"another")
    totals = []

    async def run():
        loop, looked = asyncio.get_running_loop(), threading.Event()

        def before(path):
            if path.endswith("b.jpg"):
                second = folders.add(tmp_path / "second")["id"]
                asked = asyncio.run_coroutine_threadsafe(ask(second), loop)
                asked.result(PATIENCE)
                until_counted = threading.Event()
                for _ in range(500):
                    if scanner.progress()["total"] == 4:
                        break
                    until_counted.wait(0.01)
                totals.append((scanner.progress()["total"], scanner.is_busy(second)))
                looked.set()

        async def ask(number):
            scanner.request_scan(number)

        analyzer.before = before
        await asyncio.wait_for(scanner.scan_unprocessed(), 3 * PATIENCE)
        assert looked.is_set()

    asyncio.run(run())
    assert totals == [(4, True)] and analyzer.added == ["a.jpg", "b.jpg", "c.jpg", "d.jpg"]
    assert scanner.progress() is None


def test_what_is_unticked_during_a_scan_is_not_added(photo_library, analyzer):
    for name in ("a.jpg", "One/b.jpg", "Two/c.jpg"):
        photo_library.write(name)
    analyzer.before = lambda path: path.endswith("a.jpg") and scanner.leave_out(str(photo_library.folder / "One"))
    # Everything is found before the first one is analyzed.
    done = threading.Event()
    real = scanner.survey

    def survey(*args):
        try:
            return real(*args)
        finally:
            done.set()

    before, analyzer.before = analyzer.before, lambda path: done.wait(PATIENCE) and before(path)
    scanner.survey = survey
    try:
        scan()
    finally:
        scanner.survey = real
    assert analyzer.added == ["a.jpg", "c.jpg"]


def test_stopping_in_the_middle_leaves_nothing_behind(photo_library, analyzer):
    for name in ("a.jpg", "One/b.jpg"):
        photo_library.write(name)

    async def run():
        started = asyncio.Event()
        loop, release = asyncio.get_running_loop(), threading.Event()
        analyzer.before = lambda path: loop.call_soon_threadsafe(started.set) and release.wait(PATIENCE)
        scanner.request_scan()
        await asyncio.wait_for(started.wait(), PATIENCE)
        await asyncio.gather(scanner.stop(), asyncio.to_thread(release.set))

    asyncio.run(run())
    assert scanner.progress() is None and not scanner.is_busy(folders.listed()[0].id)
    analyzer.before = lambda path: None
    analyzer.added.clear()
    scan()
    assert "b.jpg" in analyzer.added


@pytest.mark.parametrize("how", ["an error", "nothing"])
def test_a_folder_that_comes_back_during_the_same_scan_is_scanned_again(photo_library, tmp_path, analyzer, monkeypatch, how):
    """The analysis finds that a file is gone, or fails to read it."""
    for name in ("a.jpg", "b.jpg"):
        photo_library.write(name)
    (tmp_path / "second").mkdir()
    (tmp_path / "second" / "z.jpg").write_bytes(b"another")
    [first] = folders.listed()
    folders.add(tmp_path / "second")
    opens, tries, plans = folders.opens, [], []
    unplugged = threading.Event()

    def process_files(paths):
        for path in paths:
            name = os.path.basename(path)
            plans.append(scanner._plan)
            tries.append(name)
            if name == "a.jpg" and not unplugged.is_set():
                for _ in range(500):  # the comparison would notice it too
                    if not scanner._surveying:
                        break
                    threading.Event().wait(0.01)
                unplugged.set()
                monkeypatch.setattr(folders, "opens", lambda path: False if path == first.path else opens(path))
                yield path, {}, OSError("gone") if how == "an error" else None
                continue
            if name == "z.jpg":
                monkeypatch.setattr(folders, "opens", opens)
                asyncio.run_coroutine_threadsafe(ask_again(), loop).result(PATIENCE)
                for _ in range(500):
                    if scanner._plan.waiting_in(first.path)[0] == 2:
                        break
                    threading.Event().wait(0.01)
            yield path, {"media_id": 1}, None

    async def ask_again():
        assert next(folder for folder in folders.listed() if folder.id == first.id).state == folders.AWAY
        scanner.request_scan(first.id)

    async def run():
        nonlocal loop
        loop = asyncio.get_running_loop()
        await asyncio.wait_for(scanner.scan_unprocessed(), 3 * PATIENCE)

    loop = None
    monkeypatch.setattr(scanner, "_analyze_files", process_files)
    asyncio.run(run())
    assert tries == ["a.jpg", "z.jpg", "a.jpg", "b.jpg"]
    assert len(set(map(id, plans))) == 1, "it was the same scan"


def test_an_error_in_one_folder_does_not_stop_the_others(photo_library, tmp_path, analyzer, monkeypatch, capsys):
    photo_library.write("a.jpg")
    (tmp_path / "second").mkdir()
    (tmp_path / "second" / "z.jpg").write_bytes(b"another")
    folders.add(tmp_path / "second")
    real = scanner._analyze_folder

    async def fail_first(folder_id, path, *args):
        if path.endswith("photos"):
            raise RuntimeError("the library is locked")
        return await real(folder_id, path, *args)

    monkeypatch.setattr(scanner, "_analyze_folder", fail_first)
    scan()
    assert analyzer.added == ["z.jpg"] and "the library is locked" in capsys.readouterr().out


def test_a_photo_that_is_stored_but_not_finished_is_counted_once(photo_library, monkeypatch):
    """It is in the library a moment before the scan knows that it is done."""
    from backend.folders import _amounts

    for name in ("One/a.jpg", "b.jpg", "c.jpg"):
        photo_library.write(name)
    [folder] = folders.listed()
    inner = str(photo_library.folder / "One")
    seen = []

    def process_files(paths):
        for path in list(paths):
            media_id = photo_library.add(os.path.relpath(path, photo_library.folder))
            seen.append(_amounts([folder.path, inner]))
            yield path, {"media_id": media_id}, None

    monkeypatch.setattr(scanner, "_analyze_files", process_files)
    scan()
    whole = [(now[folder.path]["photos"], now[folder.path]["waiting"]) for now in seen]
    assert whole == [(1, 2), (2, 1), (3, 0)]
    assert all(now[inner]["photos"] + now[inner]["waiting"] == 1 for now in seen)
