"""The window that shows how far an update is: python main_web.py --update-window.
For the icon next to the clock, see tray.py, which sends each step as a line of
JSON. At the end, this waits by itself until the new version answers, because the
icon starts anew then.

This uses only Python's own library, because the packages may be exchanged while
it is open. Everything it needs is loaded at the start, as the program files are
exchanged too.
"""
import json
import queue
import sys
import threading
import time
import tkinter as tk

import launcher
from backend import look

TICK_MS = 50
STAY_MS = 3000  # how long it says that the update worked
PATIENCE_SEC = 180
CLOSE_IT = "You can close this window. The update goes on. Your photos are not touched."
LATE = "It does not answer yet. If it does not open in a few minutes, start it again."


def nearer(shown, part, until):
    """What the bar shows next. It catches up with what is done, and then creeps
    towards the end of the step without getting there, so that a long step does
    not look as if it had stopped."""
    if shown < part:
        return min(part, shown + max((part - shown) * 0.2, 0.3))
    return shown + max(0, until - 1 - shown) * 0.005


class Window:
    def __init__(self, root, is_running=launcher.is_running):
        self.root, self._is_running = root, is_running
        self.steps = queue.SimpleQueue()  # from other threads; None when there will be no more
        self.shown, self.part, self.until = 0.0, 0, 1
        self.state = "working"  # or "waiting" for the new version, "done" or "failed"
        self.version = None
        root.title("SortaPix")
        root.resizable(False, False)
        root.bind("<Escape>", lambda _event: root.destroy())
        style = look.look_of(root)
        px = style.px
        root.configure(background=look.PANEL)
        frame = tk.Frame(root, background=look.PANEL, padx=px(24), pady=px(20))
        frame.pack()
        self.title = style.label(frame, "Updating SortaPix", "title")
        self.title.pack(anchor="w")
        self._width, self._thick = px(400), px(8)
        line = tk.Frame(frame, background=look.PANEL)
        line.pack(anchor="w", pady=(px(14), px(10)))
        self._bar = tk.Canvas(line, width=self._width, height=self._thick, background=look.PANEL, highlightthickness=0)
        self._bar.pack(side="left")
        self._percent = style.label(line, "0%", "quiet")
        self._percent.configure(width=5, anchor="e")
        self._percent.pack(side="left")
        ends = {"width": self._thick, "capstyle": "round"}
        middle = self._thick / 2
        self._bar.create_line(middle, middle, self._width - middle, middle, fill=look.LINE, **ends)
        self._done = self._bar.create_line(middle, middle, middle, middle, fill=look.ACCENT, **ends)
        self.text = style.label(frame, "Starting", "usual")
        self.text.configure(wraplength=px(440))
        self.text.pack(anchor="w")
        self.note = style.label(frame, CLOSE_IT, "quiet")
        self.note.configure(wraplength=px(440))
        self.note.pack(anchor="w", pady=(px(4), 0))
        self.button = style.button(frame, "Close", root.destroy, "Main")
        self._tick()

    def _tick(self):
        while not self.steps.empty():
            self.take(self.steps.get())
            if self.state == "closed":
                return
        if self.state != "failed":
            self.shown = nearer(self.shown, self.part, self.until)
            middle = self._thick / 2
            self._bar.coords(self._done, middle, middle, middle + (self._width - 2 * middle) * self.shown / 100, middle)
            self._percent.configure(text=f"{int(self.shown)}%")
        self.root.after(TICK_MS, self._tick)

    def take(self, step):
        if step is None:
            if self.state == "working":  # SortaPix was quit, which cancels the update
                self.state = "closed"
                self.root.destroy()
            return
        if step.get("version"):
            self.version = step["version"]
            self.title.configure(text=f"Updating SortaPix to {self.version}")
        if "failed" in step:
            self._end("failed", step.get("title", "The update did not work"), step["failed"])
        elif step.get("done"):
            self.part = self.until = 100
            self._end("done", f"SortaPix was updated{f' to {self.version}' if self.version else ''}", "It is ready.")
            self.root.after(STAY_MS, self.root.destroy)
        elif self.state == "working":
            self.part, self.until = step["part"], step["until"]
            self.text.configure(text=step["text"])
            if step.get("waiting"):
                self.state = "waiting"
                threading.Thread(target=self._wait, daemon=True).start()

    def _end(self, state, title, text):
        self.state = state
        self.title.configure(text=title)
        self.text.configure(text=text)
        self.note.pack_forget()
        if state == "failed":
            self._percent.configure(text="")
            self._bar.itemconfigure(self._done, fill=look.DANGER)
            self.button.pack(anchor="e", pady=(self._thick * 2, 0))
            self.button.focus_set()

    def _wait(self):
        """In a thread, as asking takes a while when nobody answers."""
        late = time.monotonic() + PATIENCE_SEC
        while time.monotonic() < late:
            if self._is_running():
                self.steps.put({"done": True})
                return
            time.sleep(0.5)
        self.steps.put({"title": "SortaPix was updated", "failed": LATE})


def _follow(lines, steps):
    for line in lines:
        try:
            steps.put(json.loads(line))
        except ValueError:
            pass
    steps.put(None)


def run():
    look.sharp_text()
    root = tk.Tk()
    root.withdraw()
    if sys.platform == "win32":
        root.iconbitmap(default="static/favicon.ico")
    window = Window(root)
    threading.Thread(target=_follow, args=(sys.stdin.buffer, window.steps), daemon=True).start()
    look.place(root)
    # In front of the browser at first, but not for good.
    root.attributes("-topmost", True)
    root.after(1000, lambda: root.attributes("-topmost", False))
    root.mainloop()
