"""What is left of a scan, and how long that takes."""
import os

import pytest

from backend.scan_plan import MEASURE_FILES, Plan
from backend.survey import File
from database import folders

TOP = os.path.abspath(os.path.join(os.sep, "Photos"))
MB = 1_000_000


def file(way, size=MB):
    return File(os.path.join(TOP, *way.split("/")), size, 0, False)


@pytest.fixture
def plan():
    plan = Plan()
    plan.begin(1, TOP)
    return plan


def work(plan, number=1, seconds=1.0, folder_id=1):
    for _ in range(number):
        plan.finished(folder_id, plan.take(folder_id), seconds)


def parts(plan):
    [folder] = plan.overview()["folders"]
    return {part["name"]: (part["state"], part["done"], part["total"]) for part in folder["parts"]}


def test_nobody_says_how_far_it_is_before_everything_is_counted(plan):
    plan.add(1, [file("a.jpg"), file("b.jpg", 2 * MB)])
    work(plan)
    now = plan.overview()
    assert (now["counting"], now["done"], now["total"], now["size"], now["part"], now["left"]) == (True, 1, 2, 3 * MB, None, None)
    plan.counted(1)
    now = plan.overview()
    assert not now["counting"] and now["part"] == 0.5 and now["left"] is None, "one file is no measure"


def test_the_time_left_comes_from_the_measured_speed(plan):
    plan.add(1, [file(f"{number}.jpg") for number in range(MEASURE_FILES + 30)])
    plan.counted(1)
    work(plan, MEASURE_FILES, 2.0)
    assert plan.overview()["left"] == pytest.approx(60)
    work(plan, 30, 2.0)
    now = plan.overview()
    assert now["left"] is None and now["part"] == 1 and now["folders"][0]["state"] == "done"


def test_videos_are_measured_apart(plan):
    """One long video among photos takes longer than all of them."""
    plan.add(1, [*(file(f"{number:03}.jpg") for number in range(100)), *(file(f"v{number}.mp4", 1000 * MB) for number in range(4))])
    plan.counted(1)
    work(plan, 100, 0.1)
    before = plan.overview()
    assert before["part"] < 0.3, "most files are done, but little of the work"
    work(plan, 2, 300.0)
    now = plan.overview()
    assert now["left"] == pytest.approx(600, rel=0.1) and now["part"] == pytest.approx(0.5, abs=0.05)


def test_a_folder_of_only_videos_has_a_time_too(plan):
    plan.add(1, [file(f"{number:02}.mp4", 100 * MB) for number in range(20)])
    plan.counted(1)
    work(plan, 10, 5.0)
    assert plan.overview()["left"] == pytest.approx(50, rel=0.1)


def test_files_with_nothing_to_do_are_no_measure(plan):
    """One that is in the library already takes no time."""
    plan.add(1, [file(f"{number:02}.jpg") for number in range(40)])
    plan.counted(1)
    work(plan, 20, 1.0)
    work(plan, 10, None)
    assert plan.overview()["left"] == pytest.approx(10)


def test_empty_files_do_no_harm(plan):
    plan.add(1, [file("a.mp4", 0), file("b.mp4", 0), file("c.jpg", 0)])
    plan.counted(1)
    work(plan, 3, 0.0)
    assert plan.overview()["done"] == 3


def test_parts_are_the_subfolders_and_the_folder_itself(plan):
    plan.add(1, [file("a.jpg"), file("One/b.jpg"), file("One/deep/c.jpg"), file("Two/d.jpg")])
    work(plan, 2)
    assert parts(plan) == {"": ("done", 1, 1), "One": ("adding", 1, 2), "Two": ("waiting", 0, 1)}


def test_a_folder_without_subfolders_has_no_parts(plan):
    plan.add(1, [file("a.jpg"), file("b.jpg")])
    assert parts(plan) == {}
    plan.add(1, [file("One/c.jpg")])
    assert set(parts(plan)) == {"", "One"}


def test_only_some_of_many_parts_are_named(plan):
    plan.add(1, [file(f"{number:02}/a.jpg") for number in range(20)])
    work(plan, 6)
    plan.take(1)
    [folder] = plan.overview()["folders"]
    assert [part["name"] for part in folder["parts"]] == ["04", "05", "06", "07", "08", "09"]
    assert (folder["more_done"], folder["more_waiting"]) == (4, 10)


def test_a_file_is_added_once(plan):
    for _ in range(2):
        plan.add(1, [file("a.jpg")])
    work(plan)
    plan.add(1, [file("a.jpg")])
    assert plan.take(1) is None and plan.overview()["total"] == 1


def test_folders_come_one_after_another(plan):
    other = TOP + " 2"
    plan.begin(2, other)
    plan.add(2, [File(os.path.join(other, "a.jpg"), 1, 0, False)])
    plan.add(1, [file("a.jpg")])
    assert plan.next_folder() == (1, TOP)
    assert [folder["state"] for folder in plan.overview()["folders"]] == ["adding", "waiting"]
    assert plan.waiting_in(TOP) == (1, MB) and plan.waiting_in(other) == (1, 1), "their names begin the same"
    work(plan)
    assert plan.next_folder() == (2, other)


def test_what_is_unticked_is_not_analyzed(plan):
    plan.add(1, [file("One/a.jpg"), file("One 2/b.jpg"), file("One/deep/c.jpg")])
    plan.leave_out(os.path.join(TOP, "One"))
    plan.add(1, [file("One/later.jpg")])
    now = plan.overview()
    assert now["total"] == 1 and plan.waiting_in(TOP) == (1, MB)
    assert plan.take(1) == file("One 2/b.jpg").path and plan.take(1) is None

    plan.begin(1, TOP)  # it was ticked again, so it is compared again
    plan.add(1, [file("One/a.jpg")])
    assert plan.take(1) == file("One/a.jpg").path


def test_what_is_unticked_on_its_way_can_be_ticked_again(plan):
    """The analysis skips such a file at the end, when it is not wanted."""
    plan.add(1, [file("One/a.jpg")])
    path = plan.take(1)
    plan.leave_out(os.path.join(TOP, "One"))
    for _ in range(2):
        plan.begin(1, TOP)
    for _ in range(2):
        plan.add(1, [file("One/a.jpg")])
    assert plan.take(1) == path and plan.take(1) is None
    for _ in range(2):
        plan.finished(1, path, None)
    plan.counted(1)
    now = plan.overview()
    assert now["done"] == now["total"] and not plan.is_open(1) and plan.waiting_in(TOP) == (0, 0)


def test_a_file_that_could_not_be_added_is_tried_again_when_asked(plan):
    """It may have been half copied, and a scan can take days."""
    plan.add(1, [file("a.jpg"), file("b.jpg"), file("c.jpg")])
    work(plan)
    plan.take(1)
    plan.begin(1, TOP)
    plan.add(1, [file("a.jpg"), file("b.jpg"), file("c.jpg")])
    assert [plan.take(1) for _ in range(3)] == [file("c.jpg").path, file("a.jpg").path, None]


def test_a_folder_that_was_moved_has_its_new_place(plan):
    plan.add(1, [file("a.jpg")])
    plan.counted(1)
    work(plan)
    place = TOP + " moved"
    plan.begin(1, place)
    plan.add(1, [File(os.path.join(place, "2020 Holiday", "a.jpg"), 1, 0, False)])
    assert plan.next_folder() == (1, place) and set(parts(plan)) == {"2020 Holiday"}


def test_a_folder_added_around_another_is_not_counted_twice(plan):
    inner = os.path.join(TOP, "One")
    plan = Plan()
    plan.begin(2, inner)
    plan.add(2, [file(f"One/{name}.jpg") for name in "abcd"])
    work(plan, 1, folder_id=2)
    on_its_way = plan.take(2)
    plan.begin(1, TOP)
    plan.add(1, [file(f"One/{name}.jpg") for name in "bcd"])
    assert plan.overview()["total"] == 4 and plan.waiting_in(TOP)[0] + plan.waiting_in(inner)[0] >= 3
    plan.finished(2, on_its_way, 1)
    assert plan.next_folder() == (1, TOP) and plan.waiting_in(inner) == (2, 2 * MB) == plan.waiting_in(TOP)


def test_a_folder_that_did_nothing_yet_leaves_the_list_for_one_around_it():
    plan = Plan()
    plan.begin(2, os.path.join(TOP, "One"))
    plan.add(2, [file("One/a.jpg")])
    plan.begin(1, TOP)
    assert [folder["id"] for folder in plan.overview()["folders"]] == [1]


def test_what_waits_is_new_or_changed(plan):
    """A changed photo is in the library already, and is not counted twice."""
    plan.add(1, [file("a.jpg")])
    plan.add(1, [file("b.jpg")], changed=True)
    assert plan.waiting_in(TOP) == (1, MB) and plan.overview()["total"] == 2
    work(plan, 2)
    assert plan.waiting_in(TOP) == (0, 0)


def test_a_folder_that_goes_away_is_read_again_later(plan):
    plan.add(1, [file("a.jpg"), file("b.jpg"), file("c.jpg")])
    plan.counted(1)
    first, _second = plan.take(1), plan.take(1)
    plan.finished(1, first, 1)
    plan.drop(1)
    assert not plan.is_open(1) and plan.waiting_in(TOP) == (0, 0)
    plan.begin(1, TOP)
    plan.add(1, [file("a.jpg"), file("b.jpg"), file("c.jpg")])
    assert [plan.take(1) for _ in range(3)] == [file(name).path for name in ("a.jpg", "b.jpg", "c.jpg")]


def test_giving_up_is_for_good(plan):
    plan.add(1, [file("a.jpg")])
    plan.give_up()
    plan.add(1, [file("b.jpg")])
    assert plan.next_folder() is None and plan.overview()["total"] == 0


def test_a_whole_drive_can_be_a_folder():
    drive = folders.clean("C:\\") if os.name == "nt" else "/"
    plan = Plan()
    plan.begin(1, drive)
    plan.add(1, [File(os.path.join(drive, "One", "a.jpg"), 5, 0, False), File(os.path.join(drive, "b.jpg"), 5, 0, False)])
    assert set(parts(plan)) == {"", "One"} and plan.waiting_in(drive) == (2, 10)
