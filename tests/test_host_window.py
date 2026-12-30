"""The window "Users and passwords". Its real buttons are pressed, while it
stays off the screen."""
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path

import pytest

import launcher
from backend import erase, host_window, look, profile, users

PASSWORD = "correct horse"
REAL_TELL = host_window._tell_the_icon


@pytest.fixture(scope="module")
def tk_root():
    """One for all tests, kept for good: Tcl ends the whole program when the
    garbage collector of another thread deletes it."""
    global kept
    for attempt in range(10):
        try:
            kept = tk.Tk()
            break
        except tk.TclError as error:
            if "display" in str(error):
                pytest.skip("there is no screen")
            # Under pytest on Windows, Tcl now and then does not find one of
            # its own files that is there.
            if attempt == 9:
                raise
    kept.withdraw()
    return kept


@pytest.fixture
def window(monkeypatch, tk_root):
    root = tk.Toplevel(tk_root)
    root.withdraw()
    said, answers = [], []
    monkeypatch.setattr(look, "tell", lambda _parent, text: said.append(text))

    def ask(_parent, text, yes, danger=False):
        said.append(text)
        return answers.pop(0)

    monkeypatch.setattr(look, "ask", ask)
    told = []
    monkeypatch.setattr(host_window, "_tell_the_icon", told.append)
    window = host_window.Window(root)
    window.said, window.answers, window.told = said, answers, told
    yield window
    for number in tk_root.tk.splitlist(tk_root.tk.call("after", "info")):
        tk_root.tk.call("after", "cancel", number)
    if root.winfo_exists():
        root.destroy()
    assert answers == [], "something was not asked"


@pytest.fixture
def anna():
    return users.add("Anna", PASSWORD)


@pytest.fixture
def ben(anna):
    return users.add("Ben", PASSWORD)


def rows(window):
    return [tuple(window.table.item(row, "values")) for row in window.table.get_children()]


def choose(window, user):
    window.table.selection_set(str(user.id))
    window.root.update()


def enabled(window):
    return {key for key, button in window.buttons.items() if not button.instate(["disabled"])}


def fill(form, **values):
    for key, value in values.items():
        form.entries[key].delete(0, "end")
        form.entries[key].insert(0, value)
    form.ok.invoke()


def test_the_first_user_is_added_and_turns_the_login_on(window):
    assert "login is off" in window.login["text"] and enabled(window) == {"add"}
    assert window.turn.instate(["disabled"]), "there is nobody who could sign in"
    form = window.add()
    fill(form, name="", password=PASSWORD, repeat=PASSWORD)
    assert form.problem["text"] == "Type a name."
    fill(form, name="Anna", password="short", repeat="short")
    assert "at least 8" in form.problem["text"]
    fill(form, name="Anna", password=PASSWORD, repeat="something else")
    assert "not the same" in form.problem["text"] and not users.everyone()
    fill(form, name=" Anna ", password=PASSWORD, repeat=PASSWORD)
    assert not form.winfo_exists() and users.check("Anna", PASSWORD) and users.is_on()
    assert rows(window) == [("Anna", "No")] and "login is on" in window.login["text"]


def test_a_name_that_is_taken_is_said_in_the_form(anna, window):
    form = window.add()
    fill(form, name="anna", password=PASSWORD, repeat=PASSWORD)
    assert "already a user named Anna" in form.problem["text"] and form.winfo_exists()


def test_passwords_are_not_shown(anna, window):
    for form in (window.add(), window.reset()):
        assert all(form.entries[key].cget("show") for key in ("password", "repeat"))


def test_a_password_is_reset(ben, window):
    token = users.start_session(ben.id, True)[0]
    choose(window, ben)
    form = window.reset()
    assert "Ben" in form.title() and "name" not in form.entries
    fill(form, password="a new password", repeat="a new password")
    assert users.check("Ben", "a new password") and users.check("Anna", PASSWORD) and not users.user_of(token)


def test_deleting_is_allowed_after_a_question_and_forbidden_without(ben, window):
    choose(window, ben)
    window.answers.append(False)
    window.buttons["deletes"].invoke()
    assert rows(window)[1] == ("Ben", "No")
    window.answers.append(True)
    window.buttons["deletes"].invoke()
    assert rows(window) == [("Anna", "No"), ("Ben", "Yes")]
    assert window.buttons["deletes"]["text"] == "Forbid deleting files"
    window.buttons["deletes"].invoke()
    assert rows(window)[1] == ("Ben", "No")


def test_a_user_is_removed_and_brought_back(ben, window):
    choose(window, ben)
    window.answers += [False, True]
    window.buttons["remove"].invoke()
    assert len(users.everyone()) == 2
    window.buttons["remove"].invoke()
    assert rows(window) == [("Anna", "No"), ("Ben (removed)", "")]
    choose(window, ben)
    assert enabled(window) == {"add", "back"}
    users.add("ben", PASSWORD)
    window.buttons["back"].invoke()
    assert {user.name for user in users.everyone()} == {"Anna", "ben", "Ben 2"}
    assert "Ben 2 can sign in again" in window.said[-1]


def test_the_last_user_cannot_be_removed(anna, window):
    window.answers.append(True)
    window.buttons["remove"].invoke()
    assert "only user" in window.said[-1] and rows(window) == [("Anna", "No")]


def test_the_login_is_turned_off_and_on(anna, window):
    window.answers += [False, True]
    window.turn.invoke()
    assert users.is_on()
    window.turn.invoke()
    assert not users.is_on() and "login is off" in window.login["text"]
    window.turn.invoke()
    assert users.is_on()


def test_who_is_signed_in_on_this_computer(ben, window):
    def pick(number):
        window.here.current(number)
        window.choose_here()

    assert window.here.get() == host_window.NOBODY
    window.answers += [False, True]
    pick(2)
    assert users.signed_in_here() is None and window.here.get() == host_window.NOBODY
    pick(2)
    assert users.signed_in_here().name == "Ben" and window.here.get() == "Ben"
    pick(0)
    assert users.signed_in_here() is None


def test_what_changes_elsewhere_appears_and_the_choice_stays(ben, window):
    choose(window, ben)
    users.add("Cleo", PASSWORD)
    window.refresh()
    assert [row[0] for row in rows(window)] == ["Anna", "Ben", "Cleo"]
    assert window.table.selection() == (str(ben.id),)


def test_a_damaged_file_can_be_set_aside(anna, window):
    with open(users.FILE, "w") as file:
        file.write("{")
    users.forget_cached()
    window.refresh()
    assert "cannot be read" in window.login["text"] and enabled(window) == set()
    window.answers.append(True)
    window.turn.invoke()
    assert not users.is_damaged() and enabled(window) == {"add"}


# Erasing

def until(window, condition):
    import time

    for _ in range(500):
        window.root.update()
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("it did not happen")


@pytest.fixture
def forgotten(photo_library):
    """Two photos in a folder that was taken off the list."""
    from database import folders

    numbers = [photo_library.add("a.jpg"), photo_library.add("b.jpg")]
    folders.remove(folders.listed()[0].id)
    return numbers


def test_erasing_waits_until_sortapix_has_stopped(window, forgotten, photo_library, untouched):
    window.look_for_lines()
    window.answers += [False, True]
    with untouched(photo_library.folder):
        window.erase()
        assert window.told == []
        window.erase()
        assert window.told == ["stop"] and "photos themselves are not touched" in window.said[-1]
        window.close()
        assert window.root.winfo_exists() and photo_library.row(forgotten[0]), "closing it now would leave SortaPix stopped"
        window.lines.put("stopped")
        until(window, lambda: "start" in window.told)
    assert window.told == ["stop", "start"] and "about 2 photos is gone" in window.said[-1]
    assert photo_library.row(forgotten[0]) is None


def test_only_what_was_shown_is_erased(window, forgotten, photo_library, monkeypatch):
    """A folder can come back while SortaPix is stopping."""
    first, second = forgotten
    window.look_for_lines()
    window.answers.append(True)
    window.erase()
    everything = erase.find()[0]
    monkeypatch.setattr(erase, "find", lambda: ({second: everything[second], 99: "another"}, []))
    window.lines.put("stopped")
    until(window, lambda: "start" in window.told)
    assert photo_library.row(first) and photo_library.row(second) is None


def test_sortapix_starts_again_when_erasing_fails(window, forgotten, monkeypatch):
    window.look_for_lines()
    window.answers.append(True)
    window.erase()
    monkeypatch.setattr(erase, "erase", lambda chosen: 1 / 0)
    window.lines.put("stopped")
    until(window, lambda: "start" in window.told)
    assert "did not work" in window.said[-1]


def test_there_may_be_nothing_to_erase(window, photo_library):
    photo_library.add("a.jpg")
    window.erase()
    assert "nothing to erase" in window.said[-1] and window.told == []


LOADS_PACKAGES = """
import sys
sys.path.insert(0, sys.argv[1])
from backend import host_window
def erase(window):
    import numpy
    print("loaded", flush=True)
host_window.Window.come_to_front = lambda window: window.root.withdraw()
host_window.Window.look_again = lambda window: window.root.after(300, erase, window)
host_window.run()
print("closed", flush=True)
"""


def test_erasing_can_load_packages_while_the_window_listens_to_the_icon(tk_root):
    """Libraries of numpy look at standard input, which on Windows waits for
    whoever is reading from it."""
    repo = Path(launcher.__file__).parent
    program = subprocess.Popen([sys.executable, "-c", LOADS_PACKAGES, str(repo)], cwd=repo, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, text=True)
    lines = queue.SimpleQueue()
    threading.Thread(target=lambda: [lines.put(line.strip()) for line in program.stdout], daemon=True).start()
    try:
        assert lines.get(timeout=20) == "loaded"
        program.stdin.close()
        assert lines.get(timeout=20) == "closed"
    finally:
        program.kill()


def test_erasing_is_finished_when_the_icon_goes_away(window, forgotten, photo_library, monkeypatch, capsys):
    """Then the window closes, as nobody could start SortaPix from it."""
    go_on, really = threading.Event(), erase.erase
    monkeypatch.setattr(erase, "erase", lambda chosen: go_on.wait(20) and really(chosen))
    window.look_for_lines()
    window.answers.append(True)
    window.erase()
    window.lines.put("stopped")
    window.lines.put(None)
    until(window, lambda: window._alone)
    assert window.root.winfo_exists()
    go_on.set()
    until(window, lambda: len(window.said) == 2)
    assert "is gone" in window.said[-1] and "Start it again" in window.said[-1]
    assert not window.root.winfo_exists() and photo_library.row(forgotten[0]) is None


def test_an_icon_that_is_gone_is_told_nothing(monkeypatch):
    class Gone:
        def write(self, text):
            raise OSError(22, "Invalid argument")

    monkeypatch.setattr(sys, "stdout", Gone())
    REAL_TELL("start")


def test_nothing_is_erased_while_an_update_is_prepared(window, forgotten, photo_library):
    window.look_for_lines()
    window.answers.append(True)
    window.erase()
    window.lines.put("updating")
    until(window, lambda: len(window.said) == 2)
    assert "preparing an update" in window.said[-1] and photo_library.row(forgotten[0])
    window.close()
    assert not window.root.winfo_exists()


def test_a_long_list_leaves_room_for_the_buttons(window, monkeypatch):
    monkeypatch.setattr(erase, "find", lambda: ({1: "x"}, [f"1 in folder {number}" for number in range(100)]))
    window.answers.append(False)
    window.erase()
    assert "folder 13" in window.said[0] and "folder 14" not in window.said[0] and "and 86 more" in window.said[0]


def test_a_full_disk_is_said_in_the_form(window, monkeypatch):
    def full(*_arguments):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(users, "add", full)
    form = window.add()
    fill(form, name="Anna", password=PASSWORD, repeat=PASSWORD)
    assert "No space left" in form.problem["text"] and form.winfo_exists()


def test_an_unexpected_error_is_shown(window, monkeypatch):
    window.root.report_callback_exception(ValueError, ValueError("something odd"), None)
    assert "something odd" in window.said[-1]


# How it looks

def test_a_question_has_its_answers_on_the_buttons_and_enter_does_no_harm(tk_root):
    for button, answer in (("yes", True), ("no", False)):
        box = look.Box(tk_root, "Remove Ben?\n\nThey are signed out.", "Remove", "Cancel", safe="no", danger=True)
        assert box.first is box.no and (box.yes["text"], box.no["text"]) == ("Remove", "Cancel")
        getattr(box, button).invoke()
        assert box.answer is answer and not box.winfo_exists()


def test_a_message_has_one_button(tk_root):
    box = look.Box(tk_root, "Nothing was erased")
    assert not box.no and box.first is box.yes
    box.yes.invoke()


def test_a_message_can_be_shown_without_any_package():
    """They may be exchanged while it is open."""
    script = ("import sys; sys.path.insert(0, sys.argv[1]); from backend import look\n"
              "print([name for name, module in sys.modules.items() if 'site-packages' in (getattr(module, '__file__', None) or '')])")
    done = subprocess.run([sys.executable, "-S", "-c", script, str(Path(launcher.__file__).parent)], capture_output=True,
                          text=True, timeout=60)
    assert done.stdout.strip() == "[]", done.stderr


@pytest.mark.parametrize("name", ["Anna", "\u732b", "?!", "\U0001f431"])
def test_everyone_has_a_round_picture(name):
    import io

    from PIL import Image

    user = users.add(name, PASSWORD)
    for faded in (False, True):
        face = Image.open(io.BytesIO(host_window._face(user, 32, 8, faded)))
        assert face.size == (40, 32) and face.getpixel((8, 0))[3] == 0 and face.getpixel((24, 2))[3] == (100 if faded else 255)


def test_shapes_are_filled_with_large_pieces(tk_root):
    """ttk repeats the middle of a picture to fill a shape. With one of a few
    dots, each click on the window took a second."""
    made = look.look_of(tk_root)
    for name in ("Card.border", "Round.field", "Main.pill"):
        assert made.middles[name] >= 100


def test_buttons_stay_in_place_when_they_are_the_same(ben, window, monkeypatch):
    moved = []
    for button in window.buttons.values():
        monkeypatch.setattr(button, "pack_forget", lambda: moved.append("away"))
    others = [user for user in users.everyone() if user != ben]
    choose(window, ben)
    choose(window, others[0])
    assert moved == []
    users.remove(ben.id)
    window.refresh()
    choose(window, ben)
    assert moved


def test_a_new_picture_appears_in_the_list(ben, window, monkeypatch):
    before = window.table.item(str(ben.id), "image")
    monkeypatch.setattr(profile, "picture_version", lambda user_id: 5)
    window.refresh()
    assert window.table.item(str(ben.id), "image") != before


def test_the_window_closes_when_the_icon_is_gone(window):
    window.lines.put(None)
    window.look_for_lines()
    assert not window.root.winfo_exists()
