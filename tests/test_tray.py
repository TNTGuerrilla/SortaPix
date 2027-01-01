"""The icon next to the clock, and the program behind it."""
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

import launcher

if sys.platform != "win32":
    pytest.skip("the icon is only made for Windows", allow_module_level=True)

import ctypes
import winreg

import tray

REPO = Path(launcher.__file__).parent


# The log

def test_the_log_has_the_time_and_stays_small(tmp_path):
    log = tray.Log(tmp_path / "logs/sortapix.log", most=1000)
    for number in range(100):
        log.write(f"line {number} \u732b")
    log.close()
    files = {path.name: path.read_text(encoding="utf-8") for path in (tmp_path / "logs").iterdir()}
    assert sorted(files) == ["sortapix-older.log", "sortapix.log"]
    assert all(len(text.encode()) < 1100 for text in files.values())
    last = (files["sortapix-older.log"] + files["sortapix.log"]).splitlines()[-1]
    assert last.endswith("line 99 \u732b") and last.startswith(time.strftime("%Y-"))


def test_a_log_that_cannot_be_written_stops_nothing(tmp_path):
    (tmp_path / "logs").write_text("a file where the folder should be")
    log = tray.Log(tmp_path / "logs/sortapix.log")
    log.follow([b"one\n", b"two\n"])
    log.close()


def test_a_progress_bar_is_one_line_in_the_log(tmp_path):
    log = tray.Log(tmp_path / "sortapix.log")
    log.follow([b"10%\r50%\r100%\r\n", b"\n", b"\xff is no text\n"])
    log.close()
    lines = [line[20:] for line in (tmp_path / "sortapix.log").read_text(encoding="utf-8").splitlines()]
    assert lines == ["100%", "\ufffd is no text"]


# Running the server

STAND_IN = """
    import os, sys, time
    sys.path.insert(0, {repo!r})
    import launcher
    from pathlib import Path
    root = Path(__file__).parent
    def note(text):
        with open(root / "notes.txt", "a") as file:
            file.write(text + "\\n")
    if "--serve" in sys.argv:
        note("serve " + " ".join(sys.argv[2:]))
        print("the server runs")
        {serve}
    elif "--install-update" in sys.argv:
        note("install")
        if "--watched" in sys.argv:
            note("watched")
        print("installing")
        {install}
"""
OBEYS = """for line in sys.stdin:
            note(line.strip())
            if line.strip() == "stop":
                break"""


class Trial:
    def __init__(self, root, serve, install="pass"):
        self.root, self.states, self.steps = root, [], []
        (root / "main_web.py").write_text(textwrap.dedent(STAND_IN).format(repo=str(REPO), serve=serve, install=install))
        self.log = tray.Log(root / "sortapix.log")
        self.runner = tray.Runner(root, self.log, self.states.append, lambda: self.states.append("before the update"),
                                  self.steps.append)

    def start(self, *options):
        self.ended = []
        self.thread = threading.Thread(target=lambda: self.ended.append(self.runner.run(*options)))
        self.thread.start()

    def end(self):
        self.thread.join(30)
        assert not self.thread.is_alive()
        self.log.close()
        return self.ended[0]

    def notes(self):
        file = self.root / "notes.txt"
        return file.read_text().splitlines() if file.exists() else []

    def wait_for(self, note):
        for _ in range(400):
            if note in self.notes():
                return
            time.sleep(0.05)
        raise AssertionError(f"{note!r} never came: {self.notes()}")


@pytest.fixture
def trial(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "is_running", lambda: True)
    # With letters that this PC's own alphabet may not have.
    root = tmp_path / "a folder & \u732b's"
    root.mkdir()
    return lambda serve=OBEYS, **options: Trial(root, serve, **options)


@pytest.mark.parametrize("wanted", ["quit", "restart", "pause"])
def test_the_server_gets_lines_and_stops_when_asked(trial, wanted):
    it = trial()
    it.start("--open-browser")
    it.wait_for("serve --for-icon --open-browser")
    assert it.runner.send("open /albums")
    it.runner.stop(wanted)
    assert it.end() == wanted
    assert it.notes()[1:] == ["open /albums", "stop"]
    assert "the server runs" in (it.root / "sortapix.log").read_text(encoding="utf-8")
    assert not it.runner.send("scan"), "there is nobody to send it to"


def test_what_is_asked_before_the_server_runs_is_not_lost(trial):
    it = trial()
    for line in ("open /", "open /albums", "open /albums"):
        assert it.runner.send(line)
    it.start("--open-browser")
    it.wait_for("open /albums")
    it.runner.stop("quit")
    it.end()
    assert it.notes()[1:] == ["open /albums", "stop"], "the server opens the start page by itself"


def test_the_installer_ends_with_the_program_that_started_it(trial):
    """Otherwise the next start would undo an update that still goes on."""
    it = trial(f"sys.exit({launcher.UPDATE_EXIT})")
    it.start()
    it.end()
    assert "watched" in it.notes()


def test_after_a_pause_the_server_runs_again(trial):
    it = trial()
    for wanted in ("pause", "quit"):
        it.start()
        it.wait_for("serve --for-icon")
        it.runner.stop(wanted)
        assert it.end() == wanted
        (it.root / "notes.txt").unlink()


def test_quitting_before_the_server_has_started(trial):
    it = trial()
    it.runner.stop("quit")
    it.start()
    assert it.end() == "quit" and it.notes() == []


def test_quitting_counts_more_than_what_was_asked_before(trial):
    it = trial("time.sleep(2)")
    it.start()
    it.wait_for("serve --for-icon")
    for wanted in ("restart", "quit", "pause"):
        it.runner.stop(wanted)
    assert it.end() == "quit"


def test_a_server_that_ends_by_itself_has_failed(trial):
    it = trial("raise SystemExit(3)")
    it.start()
    assert it.end() == "failed"
    assert "ended with code 3" in (it.root / "sortapix.log").read_text(encoding="utf-8")


def test_a_server_that_does_not_stop_is_ended(trial, monkeypatch):
    monkeypatch.setattr(tray, "PATIENCE_SEC", 1)
    it = trial("time.sleep(60)")
    it.start()
    it.wait_for("serve --for-icon")
    it.runner.stop("quit")
    began = time.monotonic()
    assert it.end() == "quit" and time.monotonic() - began < 15


def test_an_update_is_installed_after_other_programs_were_closed(trial):
    it = trial(f"sys.exit({launcher.UPDATE_EXIT})")
    it.start()
    assert it.end() == "updated"
    assert it.notes() == ["serve --for-icon", "install", "watched"]
    states = [state for state in it.states if state != tray.RUNNING]
    assert states == [tray.UPDATING, "before the update"]


STEPS = 'launcher.with_icon = True; launcher.show_progress("1.2.0", {part}, {until}, "Step {part}")'


@pytest.mark.parametrize("code, result, last", [
    (0, {"ok": True, "message": "Fine."}, {"part": 94, "until": 100, "text": "Starting SortaPix", "waiting": True}),
    (1, {"ok": False, "message": "It broke."}, {"failed": "It broke."}),
    (1, {"ok": True, "message": "An earlier one."}, {"failed": tray.INSTALL_FAILED}),
])
def test_the_steps_of_an_update_are_shown_and_not_logged(trial, code, result, last):
    it = trial(f"print(launcher.PREPARING); {STEPS.format(part=10, until=20)}; sys.exit({launcher.UPDATE_EXIT})",
               install=f"{STEPS.format(part=70, until=80)}; sys.exit({code})")
    launcher.write_json(it.root / launcher.UPDATES / "result.json", result)
    it.start()
    assert it.end() == "updated"
    assert it.steps == [None, {"version": "1.2.0", "part": 10, "until": 20, "text": "Step 10"},
                        {"version": "1.2.0", "part": 70, "until": 80, "text": "Step 70"}, last]
    assert "Step" not in (it.root / "sortapix.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("line", [
    'IMG_1 {mark}{{"version": "1", "part": 1, "until": 2, "text": "x"}}', "{mark}[1]", "{mark}" + "[" * 100_000, "{mark}{{}}",
    '{mark}{{"version": "1", "part": "1", "until": 2, "text": "x"}}', '{mark}{{"version": "1", "part": 1, "until": 1e999, "text": "x"}}',
], ids=["in a name", "list", "deep", "empty", "text", "endless"])
def test_a_name_of_a_photo_is_not_taken_for_progress(line):
    assert tray._step_in(line.format(mark=launcher.PROGRESS)) is None


def test_progress_counts_only_while_an_update_is_prepared(trial):
    it = trial(STEPS.format(part=10, until=20) + "; raise SystemExit(3)")
    it.start()
    assert it.end() == "failed" and it.steps == []


def test_the_window_closes_when_the_server_ends_while_it_prepares_an_update(trial):
    it = trial("print(launcher.PREPARING); raise SystemExit(3)")
    it.start()
    assert it.end() == "failed" and it.steps == [None, None]


def test_a_helper_that_keeps_the_output_open_holds_nothing_up(trial):
    it = trial("import subprocess; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(40)'], stdout=sys.stdout)")
    it.start()
    began = time.monotonic()
    it.end()
    assert time.monotonic() - began < 30


# Starting with Windows

@pytest.fixture
def registry(monkeypatch):
    """Keys of their own, in the real registry."""
    top = r"Software\SortaPixTest"
    monkeypatch.setattr(tray, "RUN_KEY", top + r"\Run")
    monkeypatch.setattr(tray, "APPROVED_KEY", top + r"\Approved")
    yield
    for key in (r"\Run", r"\Approved", ""):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, top + key)
        except FileNotFoundError:
            pass


def test_starting_with_windows_is_turned_on_and_off(registry, tmp_path):
    root = tmp_path / "with a space"
    assert not tray.starts_with_windows(root)
    tray.set_start_with_windows(root, True)
    assert tray.starts_with_windows(root) and not tray.starts_with_windows(tmp_path / "another copy")
    command = tray._registry(tray.RUN_KEY)
    assert f'"{root / "main_web.py"}"' in command and command.endswith("--tray --quiet")
    tray.set_start_with_windows(root, False)
    tray.set_start_with_windows(root, False)
    assert not tray.starts_with_windows(root)


def test_what_was_turned_off_in_task_manager_is_shown_and_can_be_turned_on(registry, tmp_path):
    tray.set_start_with_windows(tmp_path, True)
    for first, on in ((2, True), (3, False)):
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, tray.APPROVED_KEY) as key:
            winreg.SetValueEx(key, tray.RUN_NAME, 0, winreg.REG_BINARY, bytes([first]) + bytes(11))
        assert tray.starts_with_windows(tmp_path) is on
    tray.set_start_with_windows(tmp_path, True)
    assert tray.starts_with_windows(tmp_path)


def test_an_address_that_windows_would_not_start_is_refused(registry, tmp_path):
    with pytest.raises(OSError, match="too long"):
        tray.set_start_with_windows(tmp_path / ("x" * 250), True)
    assert tray._registry(tray.RUN_KEY) is None


# The menu

def commands(state=tray.RUNNING, update=None, with_windows=False):
    return {text: what for text, what, _ticked in tray.menu(state, update, with_windows) if text}


def test_the_menu_leads_to_pages_that_there_are():
    from backend import host_link

    pages = {what.partition(" ")[2] for what in commands().values() if what.startswith("open ")}
    assert pages == set(host_link.PAGES)


def test_an_update_is_only_offered_when_there_is_one():
    assert "update" not in commands().values()
    assert commands(update="1.2.0")["Install update 1.2.0"] == "update"


@pytest.mark.parametrize("state", [tray.UPDATING, tray.STOPPING, tray.ERASING])
def test_nothing_can_be_chosen_while_sortapix_is_changed(state):
    assert commands(state) == {state: None}


def test_only_starting_with_windows_can_be_ticked():
    assert [text for text, _what, ticked in tray.menu(tray.RUNNING, "1.2.0", True) if ticked] == ["Start with Windows"]


@pytest.mark.parametrize("found, git, offered", [
    ({"version": "1.10.0"}, False, "1.10.0"), ({"version": "1.1.0"}, False, None), ({"version": "1.0.9"}, False, None),
    ({"version": "1.10.0"}, True, None), (None, False, None), ({"version": 5}, False, None), ({}, False, None),
])
def test_which_update_is_offered(tmp_path, found, git, offered):
    launcher.write_json(tmp_path / "release.json", {"version": "1.1.0"})
    launcher.write_json(tmp_path / launcher.UPDATES / "state.json", {"checked": 1, "found": found})
    if git:
        (tmp_path / ".git").mkdir()
    assert tray.offered_update(tmp_path) == offered


# The icon's window

@pytest.fixture
def icon(tmp_path, monkeypatch):
    """The real window, without a picture next to the clock."""
    shown = []

    def notify(what, data):
        shown.append((what, data._obj.tip, data._obj.title, data._obj.notice))
        return True

    monkeypatch.setattr(tray.shell32, "Shell_NotifyIconW", notify)
    chosen = []
    icon = tray.Icon(tmp_path, chosen.append)
    icon.chosen, icon.calls = chosen, shown
    yield icon
    icon.close()
    icon.run()  # takes the message that ends it


def handle_messages(icon):
    icon.call(tray.user32.PostQuitMessage, 0)
    icon.run()


def test_a_second_start_opens_the_browser_of_the_first(icon):
    icon.set_state(tray.RUNNING)
    tray._tell_the_first(tray._name_for(icon.root))
    handle_messages(icon)
    assert icon.chosen == ["open /"]


def test_a_double_click_opens_the_browser_once(icon):
    icon.set_state(tray.RUNNING)
    for _ in range(2):
        tray.user32.PostMessageW(icon.window, tray.FROM_ICON, 0, tray.SELECTED)
    handle_messages(icon)
    assert icon.chosen == ["open /"]


def test_clicks_work_when_windows_added_the_icon_but_said_no(icon, monkeypatch):
    asked = []

    def slow(what, data):
        asked.append(what)
        return what != tray.ADD

    monkeypatch.setattr(tray.shell32, "Shell_NotifyIconW", slow)
    icon._show()
    icon.set_state(tray.RUNNING)
    assert asked == [tray.ADD, tray.MODIFY, tray.SET_VERSION]
    icon.set_state(tray.STOPPING)
    assert asked[3:] == [tray.MODIFY]


def test_a_click_during_an_update_does_nothing(icon):
    icon.set_state(tray.UPDATING)
    tray.user32.PostMessageW(icon.window, tray.FROM_ICON, 0, tray.SELECTED)
    handle_messages(icon)
    assert icon.chosen == []


def test_the_icon_comes_back_when_explorer_starts_again(icon):
    icon.set_state(tray.RUNNING)
    icon.calls.clear()
    tray.user32.PostMessageW(icon.window, icon._taskbar_made, 0, 0)
    handle_messages(icon)
    assert (tray.ADD, tray.RUNNING, "", "") in icon.calls


def test_the_icon_is_added_later_when_windows_was_too_busy(icon, monkeypatch):
    asked = []

    def busy(what, data):
        asked.append(what)
        return what != tray.MODIFY

    monkeypatch.setattr(tray.shell32, "Shell_NotifyIconW", busy)
    icon.set_state(tray.RUNNING)
    assert asked == [tray.MODIFY, tray.ADD, tray.SET_VERSION]


def test_texts_that_are_too_long_are_cut(icon):
    icon.notify("t" * 100, "n" * 300)
    icon.set_state("s" * 200)
    assert icon.calls[-2][2:] == ("t" * 63, "n" * 255) and icon.calls[-1][1] == "s" * 127


def test_the_structures_have_the_sizes_that_windows_expects():
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(tray.IconData) == 976 and ctypes.sizeof(tray.WindowClass) == 72


def test_two_copies_have_names_of_their_own(tmp_path):
    names = {tray._name_for(path) for path in (tmp_path, tmp_path / "x")}
    assert len(names) == 2 and tray._name_for(str(tmp_path).upper()) in names


# Messages

@pytest.mark.parametrize("code, answer", [(10, True), (11, False), (1, "from Windows")])
def test_a_question_is_asked_even_when_its_program_fails(monkeypatch, tmp_path, code, answer):
    (tmp_path / "main_web.py").write_text("import sys, json\n"
                                          "assert json.loads(sys.argv[2])['text'] == 'A \u732b?' and '--watched' in sys.argv\n"
                                          f"raise SystemExit({code})", encoding="utf-8")
    monkeypatch.setattr(launcher, "ROOT", tmp_path)
    shown = []
    monkeypatch.setattr(tray, "_message", lambda text, kind: shown.append(text) or 6)
    assert tray.ask("A \u732b?", "Do it", "Cancel", safe="no") is (answer if answer != "from Windows" else True)
    assert shown == (["A \u732b?\n\nDo it?"] if answer == "from Windows" else [])


def test_the_answers_mean_the_same_on_both_sides():
    from backend import look

    assert (look.YES, look.NO) == (10, 11)


# All of it

PREPARES = f"""print({launcher.PREPARING!r}, flush=True)
    {OBEYS}"""


class Whole:
    """The whole program with its real window, which starts a stand-in server."""

    def __init__(self, root, serve, **options):
        (root / "main_web.py").write_text(textwrap.dedent(STAND_IN).format(repo=str(REPO), serve=serve, install="pass"))
        self.root, self.notices, self.again = root, [], "still running"
        made = threading.Event()

        def run():
            self.app = tray.App(root, **options)
            self.app.icon.notify = lambda title, text: self.notices.append((title, text))
            made.set()
            self.again = self.app.run()

        self.thread = threading.Thread(target=run)
        self.thread.start()
        assert made.wait(10)

    def choose(self, what):
        self.app.icon.call(self.app.choose, what)

    def end(self):
        self.thread.join(30)
        assert not self.thread.is_alive()
        return self.again

    notes, wait_for = Trial.notes, Trial.wait_for

    def until(self, condition):
        for _ in range(400):
            if condition():
                return
            time.sleep(0.05)
        raise AssertionError(f"it did not happen; {self.app.icon.state}, {self.notes()}")

    def until_ready(self):
        self.until(lambda: self.app.icon.state == tray.RUNNING)


@pytest.fixture
def whole(tmp_path, monkeypatch):
    root = tmp_path / "app"
    root.mkdir()
    said, made = [], []
    monkeypatch.setattr(tray.shell32, "Shell_NotifyIconW", lambda what, data: True)
    monkeypatch.setattr(tray, "say", said.append)
    monkeypatch.setattr(tray, "ask", lambda text, yes, no, safe="yes": said.append(text) or whole.answers.pop(0))

    def is_running():
        server = made[0].app.runner._server
        return server is not None and server.poll() is None

    monkeypatch.setattr(launcher, "is_running", is_running)

    def whole(serve=OBEYS, **options):
        it = object.__new__(Whole)
        made.append(it)
        it.__init__(root, serve, **options)
        it.said = said
        return it

    whole.answers = []
    yield whole
    for it in made:
        it.app.runner.stop("quit")
        it.app.users.finished.set()
        it.end()
    assert whole.answers == [], "something was not asked"


def test_it_starts_opens_pages_and_quits(whole):
    it = whole()
    it.until_ready()
    it.choose("open /albums")
    it.wait_for("open /albums")
    it.choose("quit")
    assert it.end() is None
    assert it.notes() == ["serve --for-icon --open-browser", "open /albums", "stop"]
    assert it.notices[0][0] == "SortaPix is running" and it.said == []


@pytest.mark.parametrize("options, introduced", [({"quiet": True}, "SortaPix is running"),
                                                 ({"quiet": True, "updated": True}, "SortaPix was updated")])
def test_a_quiet_start_opens_nothing(whole, tmp_path, options, introduced):
    launcher.write_json(tmp_path / "app" / launcher.UPDATES / "result.json", {"ok": True, "message": "It is new."})
    it = whole(**options)
    it.until_ready()
    it.choose("restart")
    assert it.end() == ["--quiet"]
    assert it.notes() == ["serve --for-icon", "stop"] and [title for title, _text in it.notices] == [introduced]


def test_starting_it_while_it_stops_starts_it_again(whole):
    it = whole(OBEYS + "\n    time.sleep(2)")
    it.until_ready()
    it.choose("quit")
    it.until(lambda: it.app.icon.state == tray.STOPPING)
    assert tray._tell_the_first(tray._name_for(it.root))
    assert it.end() == [], "it starts anew, and opens the browser"


def test_starting_it_while_it_is_updated_says_so(whole):
    it = whole("time.sleep(1)")
    it.app.icon.call(it.app.icon.set_state, tray.UPDATING)
    it.until(lambda: it.app.icon.state == tray.UPDATING)
    assert tray._tell_the_first(tray._name_for(it.root))
    it.until(lambda: ("SortaPix", tray.UPDATING) in it.notices)


def test_a_polite_request_to_close_ends_the_server_too(whole):
    """Task Manager and installers send this."""
    it = whole()
    it.until_ready()
    tray.user32.PostMessageW(it.app.icon.window, tray.WM_CLOSE, 0, 0)
    assert it.end() is None and it.notes()[-1] == "stop"
    assert it.app.icon.state == tray.STOPPING, "the icon stays until the server has ended, and says so"


def test_the_server_ends_when_the_window_is_closed_by_force(whole):
    it = whole()
    it.until_ready()
    it.app.icon.call(tray.user32.PostQuitMessage, 0)
    assert it.end() is None and it.notes()[-1] == "stop"


def test_a_server_that_fails_is_started_again_after_a_question(whole):
    whole.answers += [True, False]
    it = whole("sys.exit(3)")
    assert it.end() is None
    assert [note.split()[0] for note in it.notes()] == ["serve", "serve"] and len(it.said) == 2
    assert "because of an error" in it.said[0] and "sortapix.log" in it.said[0]


def test_a_port_that_is_taken_later_is_named_as_the_reason(whole, monkeypatch):
    monkeypatch.setattr(tray, "_is_sortapix", lambda: False)
    it = whole("time.sleep(1); sys.exit(1)")
    it.wait_for("serve --for-icon --open-browser")
    monkeypatch.setattr(launcher, "is_running", lambda: True)
    assert it.end() is None and it.said == [tray.PORT_TAKEN]


@pytest.mark.parametrize("what", ["quit", "restart"])
def test_stopping_asks_first_while_an_update_is_prepared(whole, what):
    whole.answers += [False, True]
    it = whole(PREPARES)
    it.until(lambda: it.app.runner.preparing)
    it.choose(what)
    it.choose("open /albums")
    it.wait_for("open /albums")
    assert it.said == [tray.CANCELS_UPDATE] and "stop" not in it.notes()
    it.choose(what)
    it.end()
    assert it.notes()[-1] == "stop"


def test_erasing_stops_the_server_and_starts_it_again(whole):
    it = whole()
    it.until_ready()
    lines = []
    it.app.users.send = lines.append
    assert it.app.users._obey("stop")
    it.until(lambda: lines == ["stopped"])
    assert it.app.icon.state == tray.ERASING and it.notes()[-1] == "stop"
    assert it.app.users._obey("start")
    it.until_ready()
    it.until(lambda: len(it.notes()) == 3)
    assert it.notes() == ["serve --for-icon --open-browser", "stop", "serve --for-icon"]


def test_nothing_is_erased_while_an_update_is_prepared(whole):
    it = whole(PREPARES)
    it.until(lambda: it.app.runner.preparing)
    lines = []
    it.app.users.send = lines.append
    it.app.users._obey("stop")
    assert lines == ["updating"] and "stop" not in it.notes()


def test_the_notice_about_a_scan_only_comes_when_there_is_one(whole):
    it = whole()
    it.until_ready()
    it.choose("scan")
    it.wait_for("scan")
    it.until(lambda: len(it.notices) == 2)
    it.app.runner.stop("quit")
    it.choose("scan")
    it.end()
    assert len(it.notices) == 2


def test_after_an_update_the_new_version_is_started(whole):
    it = whole(f"sys.exit({launcher.UPDATE_EXIT})")
    assert it.end() == ["--updated"] and it.notes()[1:] == ["install", "watched"]


def test_a_users_window_that_cannot_open_says_so(whole):
    it = whole()  # whose main_web.py does not know that window, and ends
    main = it.root / "main_web.py"
    it.until_ready()
    it.wait_for("serve --for-icon --open-browser")  # until then, the server could still read what comes next
    main.write_text("raise SystemExit(1)")
    it.choose("users")
    it.until(lambda: it.said)
    assert "users and passwords" in it.said[0]


WINDOW = """
    import sys
    from pathlib import Path
    with open(Path(__file__).parent / "notes.txt", "a") as file:
        file.write("opened\\n")
        for line in {lines}:
            file.write(line)
            file.flush()
"""


def test_the_update_window_opens_once_for_each_update(tmp_path):
    main = tmp_path / "main_web.py"
    main.write_text(textwrap.dedent(WINDOW).format(lines="sys.stdin"))
    window = tray.UpdateWindow(tmp_path, tray.Log(tmp_path / "sortapix.log"))
    for step in (None, {"part": 1}, {"part": 2}, None, {"part": 3}):
        window.show(step)
        time.sleep(0.5)
    window.close()
    window._program.wait(10)
    assert (tmp_path / "notes.txt").read_text().split("\n")[:-1] == ["opened", '{"part": 1}', '{"part": 2}', "opened", '{"part": 3}']


def test_an_update_goes_on_when_its_window_is_closed(tmp_path):
    (tmp_path / "main_web.py").write_text(textwrap.dedent(WINDOW).format(lines="()"))
    window = tray.UpdateWindow(tmp_path, tray.Log(tmp_path / "sortapix.log"))
    window.show({"part": 1})
    window._program.wait(10)
    for part in range(3):
        window.show({"part": part})
    window.close()
    assert (tmp_path / "notes.txt").read_text() == "opened\n", "it must not come back"


def test_only_one_runs_and_a_start_waits_for_the_one_that_ends(tmp_path, monkeypatch):
    said = []
    monkeypatch.setattr(tray, "say", said.append)
    name = tray._name_for(tmp_path)
    first = tray._become_the_only_one(name, quiet=False)
    assert first and tray._become_the_only_one(name, quiet=True) is None and said == []
    assert tray._become_the_only_one(name, quiet=False, seconds=0.3) is None and said == [tray.STILL_ENDING]
    threading.Timer(0.5, tray.kernel32.CloseHandle, (first,)).start()
    second = tray._become_the_only_one(name, quiet=False)
    assert second
    tray.kernel32.CloseHandle(second)


@pytest.mark.parametrize("program", ["python.exe", "pythonw.exe"])
def test_it_starts_itself_without_a_window_only_once(monkeypatch, tmp_path, program):
    """Also where there is no pythonw.exe."""
    started = []
    monkeypatch.setattr(tray, "_python", lambda name: program)
    monkeypatch.setattr(tray.subprocess, "Popen", lambda command, **options: started.append(command))
    monkeypatch.setattr(tray, "_become_the_only_one", lambda name, quiet: started.append("it goes on"))
    monkeypatch.setattr(sys, "executable", program)
    tray.main(["--tray"], tmp_path)
    if program == "python.exe":
        assert len(started) == 1
        tray.main(started.pop()[2:], tmp_path)
    assert started == ["it goes on"]


# Only Python's own library

def test_the_program_of_the_icon_loads_no_packages():
    """They are exchanged while it runs, which Windows refuses for a file in use."""
    script = ("import sys; sys.path.insert(0, sys.argv[1]); import tray\n"
              "print([name for name, module in sys.modules.items() if 'site-packages' in (getattr(module, '__file__', None) or '')])")
    done = subprocess.run([sys.executable, "-S", "-c", script, str(REPO)], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "[]", done.stderr
