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


def test_a_photo_added_during_the_walk_is_not_looked_for_again(photo_library, analyzer, pause_at, monkeypatch):
    for name in ("a.jpg", "Two/c.jpg"):
        photo_library.write(name)
    pause_at("Two", "a.jpg")
    monkeypatch.setattr(surveying, "_is_gone", lambda row, *args: pytest.fail(f"looked for {row.path}"))
    scan()
    assert analyzer.added == ["a.jpg", "c.jpg"] and photos.not_shown() == set()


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


def test_a_folder_that_comes_back_during_the_same_scan_is_scanned_again(photo_library, analyzer, monkeypatch):
    photo_library.write("a.jpg")
    [folder] = folders.listed()
    opens, tries = folders.opens, []

    def process_files(paths):
        for path in paths:
            tries.append(path)
            if len(tries) == 1:
                monkeypatch.setattr(folders, "opens", lambda path: False)
                asked = asyncio.run_coroutine_threadsafe(come_back(), loop)
                yield path, {}, OSError("gone")
                asked.result(PATIENCE)
            else:
                yield path, {"media_id": 1}, None

    async def come_back():
        await asyncio.sleep(0.2)
        monkeypatch.setattr(folders, "opens", opens)

    async def run():
        global loop
        loop = asyncio.get_running_loop()
        scanner.request_scan(folder.id)
        await asyncio.sleep(0.4)
        await scanner.request_scan(folder.id)

    monkeypatch.setattr(scanner, "_analyze_files", process_files)
    asyncio.run(run())
    assert len(tries) == 2
