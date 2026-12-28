"""Counting a folder that someone may add."""
import threading
import time

import pytest

from backend import counting, survey
from database import folders


@pytest.fixture(autouse=True)
def no_counts(monkeypatch):
    monkeypatch.setattr(counting, "_counts", {})


@pytest.fixture
def new(tmp_path):
    top = tmp_path / "new"
    for way, size in (("a.jpg", 10), ("notes.txt", 500), ("One/b.jpg", 20), ("One/deep/c.mp4", 300), ("Two/d.jpg", 4000)):
        (top / way).parent.mkdir(parents=True, exist_ok=True)
        (top / way).write_bytes(b"x" * size)
    (top / "Empty").mkdir()
    return top


def ended(count):
    count._thread.join(10)
    assert not count._thread.is_alive()
    return count


def numbers(count, path):
    found = count.of(str(path))
    return found["items"], found["size"], found["direct"], found["counted"]


def test_every_folder_is_counted_with_what_is_in_it(new, untouched):
    with untouched(new):
        count = ended(counting.start(str(new)))
    assert numbers(count, new) == (4, 4330, 1, True)
    assert numbers(count, new / "One") == (2, 320, 1, True)
    assert numbers(count, new / "One/deep") == (1, 300, 1, True)
    assert numbers(count, new / "Empty") == (0, 0, 0, True)


def test_no_file_is_opened(new, monkeypatch):
    monkeypatch.setattr("builtins.open", lambda *args, **options: pytest.fail("opened a file"))
    assert numbers(ended(counting.start(str(new))), new)[0] == 4


def test_numbers_come_while_it_counts(new, monkeypatch):
    go_on, contents = threading.Event(), survey.contents

    def slow(top):
        for one in contents(top):
            if one[0].endswith("Two"):
                go_on.wait(10)
            yield one

    monkeypatch.setattr(survey, "contents", slow)
    count = counting.start(str(new))
    until = time.monotonic() + 10
    while numbers(count, new / "One") != (2, 320, 1, True) and time.monotonic() < until:
        time.sleep(0.01)
    assert numbers(count, new / "One") == (2, 320, 1, True)
    assert numbers(count, new) == (3, 330, 1, False) and numbers(count, new / "Two") == (0, 0, 0, False)
    assert not count.chosen([])["counted"]
    go_on.set()
    assert numbers(ended(count), new) == (4, 4330, 1, True)


def test_the_checkboxes_decide_what_is_added(new):
    count = ended(counting.start(str(new)))

    def chosen(*choices):
        found = count.chosen([(str(new / way), included) for way, included in choices])
        return found["items"], found["size"]

    assert chosen() == (4, 4330)
    assert chosen(("Two", False)) == (3, 330)
    assert chosen(("One", False), ("One/deep", True)) == (3, 4310)
    assert chosen(("One", False), ("One", True)) == (4, 4330)
    assert chosen(("", False)) == (0, 0)
    with pytest.raises(ValueError):
        count.chosen([(str(new.parent), False)])
    assert folders.listed() == [], "looking at it adds nothing"


def test_a_folder_that_cannot_be_read_does_not_stop_it(new, monkeypatch):
    entries = survey._entries

    def failing(place, wanted):
        if str(place).endswith("One"):
            raise OSError("no")
        return entries(place, wanted)

    monkeypatch.setattr(survey, "_entries", failing)
    count = ended(counting.start(str(new)))
    assert numbers(count, new) == (2, 4010, 1, True) and numbers(count, new / "One") == (0, 0, 0, True)


def test_a_count_nobody_asks_for_ends(new, monkeypatch):
    monkeypatch.setattr(counting, "FORGET_SEC", -1)
    count = ended(counting.start(str(new)))
    assert not count.is_usable and counting.running(str(new)) is None


def test_starting_again_replaces_the_old_count(new):
    old = ended(counting.start(str(new)))
    (new / "e.jpg").write_bytes(b"x")
    ended(counting.start(str(new)))
    assert numbers(counting.running(str(new)), new)[0] == 5 and not old.is_usable
    counting.stop(str(new))
    assert counting.running(str(new)) is None


def test_the_totals_of_the_library(photo_library):
    assert folders.library_totals() == {"photos": 0, "videos": 0, "size": 0}
    sizes = [photo_library.row(photo_library.add(name))["Size"] for name in ("a.jpg", "sub/b.JPG", "c.MP4", "gone.jpg")]
    photo_library.add("private/d.jpg")
    folders.choose(photo_library.folder / "private", False)
    from database import db
    conn = db._connect()
    conn.execute("UPDATE Media SET Missing_Since = 1 WHERE Path LIKE '%gone.jpg'")
    conn.commit()
    conn.close()
    assert folders.library_totals() == {"photos": 2, "videos": 1, "size": sum(sizes[:3])}
