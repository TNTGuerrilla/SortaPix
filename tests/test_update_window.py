"""The window that shows how far an update is. It stays off the screen here."""
import json
import subprocess
import sys
import time
import tkinter as tk
from pathlib import Path

import pytest

from backend import update_window
from test_host_window import tk_root  # noqa: F401 - one for all windows

REPO = Path(__file__).resolve().parents[1]
STEP = {"version": "1.2.0", "part": 30, "until": 60, "text": "Installing packages"}
WAITING = {"part": 94, "until": 100, "text": "Starting SortaPix", "waiting": True}


@pytest.fixture
def window(tk_root, monkeypatch):  # noqa: F811
    monkeypatch.setattr(update_window, "STAY_MS", 300)
    root = tk.Toplevel(tk_root)
    root.withdraw()
    answers = []
    window = update_window.Window(root, lambda: bool(answers))
    window.answers = answers
    yield window
    for number in tk_root.tk.splitlist(tk_root.tk.call("after", "info")):
        tk_root.tk.call("after", "cancel", number)
    if root.winfo_exists():
        root.destroy()


def until(window, condition):
    for _ in range(400):
        window.root._root().update()
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError(f"it did not happen; {window.state}")


def test_it_says_what_is_done_and_how_far_it_is(window):
    window.steps.put(STEP)
    until(window, lambda: window.shown >= 30)
    assert window.title["text"] == "Updating SortaPix to 1.2.0" and window.text["text"] == "Installing packages"
    assert window._percent["text"] == f"{int(window.shown)}%"


def test_the_bar_never_goes_back_or_says_that_a_step_is_done_before_it_is():
    shown = 0
    for part, end in ((0, 30), (10, 30), (35, 60), (35, 60)):
        for _ in range(5000):
            before, shown = shown, update_window.nearer(shown, part, end)
            assert before <= shown < end
        assert shown > part


def test_it_waits_for_the_new_version_although_the_icon_has_ended(window):
    for step in (STEP, WAITING, None):
        window.steps.put(step)
    until(window, lambda: window.state == "waiting")
    assert window.root.winfo_exists()
    window.answers.append("it runs")
    until(window, lambda: window.state == "done")
    assert window.title["text"] == "SortaPix was updated to 1.2.0"
    until(window, lambda: not window.root.winfo_exists())


def test_a_failure_stays_until_someone_has_read_it(window):
    for step in (STEP, {"version": "1.2.0", "failed": "The disk is full."}, None):
        window.steps.put(step)
    until(window, lambda: window.state == "failed")
    until(window, window.steps.empty)
    assert window.root.winfo_exists() and window.text["text"] == "The disk is full."
    window.button.invoke()
    assert not window.root.winfo_exists()


def test_a_version_that_does_not_answer_is_not_called_a_failed_update(window, monkeypatch):
    monkeypatch.setattr(update_window, "PATIENCE_SEC", 0)
    window.steps.put(WAITING)
    until(window, lambda: window.state == "failed")
    assert window.title["text"] == "SortaPix was updated" and "does not answer" in window.text["text"]


def test_it_closes_when_sortapix_is_quit(window):
    window.steps.put(STEP)
    window.steps.put(None)
    until(window, lambda: not window.root.winfo_exists())


def test_it_loads_no_packages_and_everything_at_the_start():
    """Packages and program files are exchanged while it is open."""
    script = ("import sys; sys.path.insert(0, sys.argv[1]); from backend import update_window\n"
              "print([name for name, module in sys.modules.items() if 'site-packages' in (getattr(module, '__file__', None) or '')])")
    done = subprocess.run([sys.executable, "-S", "-c", script, str(REPO)], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "[]", done.stderr


def test_strange_lines_are_passed_over(window):
    update_window._follow([b"no json\n", json.dumps(STEP).encode()], window.steps)
    assert window.steps.get() == STEP and window.steps.get() is None
