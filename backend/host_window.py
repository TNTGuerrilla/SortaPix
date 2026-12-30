"""The window "Users and passwords", which the icon next to the clock opens: what
could lock someone out, or let someone in. The same as backend/users_terminal.py,
and like there, no page can do it.

It is a program of its own, started by tray.py. A line it prints tells the icon
to stop or start SortaPix, and "stopped" comes back.
"""
import contextlib
import io
import os
import queue
import sys
import threading
import tkinter as tk
import traceback
from tkinter import ttk

from PIL import Image, ImageDraw, ImageFont, ImageOps

import launcher
from backend import look, profile, users

LOG = "data/logs/sortapix.log"
NOBODY = "Nobody"
LETTERS = "seguisb.ttf"  # Segoe UI Semibold
LOOK_AGAIN_MS = 2000
MOST_LINES = 15  # of a question, whose buttons must stay on the screen


def _tell_the_icon(line):
    with contextlib.suppress(OSError):  # it may be gone
        print(line, flush=True)


class Form(tk.Toplevel):
    """Asks for a password twice, and for a name first when `name` is None.
    save(name, password) may raise users.Problem, which is shown here."""

    def __init__(self, parent, title, button, save, name=None):
        super().__init__(parent, background=look.PANEL)
        self.withdraw()
        self.title(title)
        self.transient(parent)
        self.resizable(False, False)
        self._save, self._name = save, name
        style = look.look_of(self)
        px = style.px
        frame = tk.Frame(self, background=look.PANEL, padx=px(24), pady=px(20))
        frame.pack()
        style.label(frame, title, "title").pack(anchor="w", pady=(0, px(6)))
        self.entries = {}
        fields = [] if name is not None else [("name", "Name", "")]
        fields += [("password", f"Password (at least {users.MIN_PASSWORD} characters)", "\u2022"),
                   ("repeat", "Password again", "\u2022")]
        for key, label, hidden in fields:
            style.label(frame, label, "quiet").pack(anchor="w", pady=(px(10), px(4)))
            self.entries[key] = ttk.Entry(frame, width=40, show=hidden, style="Round.TEntry", font=(look.FONT, 10))
            self.entries[key].pack(fill="x")
        self.problem = style.label(frame, kind="problem")
        self.problem.configure(wraplength=px(300))
        self.problem.pack(anchor="w", pady=px(10))
        buttons = tk.Frame(frame, background=look.PANEL)
        buttons.pack(anchor="e")
        style.button(buttons, "Cancel", self.destroy).pack(side="left", padx=(0, px(4)))
        self.ok = style.button(buttons, button, self.done, "Main")
        self.ok.pack(side="left")
        for entry in self.entries.values():
            entry.bind("<Return>", lambda _event: self.done())
        self.bind("<Escape>", lambda _event: self.destroy())
        look.place(self, parent)
        next(iter(self.entries.values())).focus_set()

    def done(self):
        typed = {key: entry.get() for key, entry in self.entries.items()}
        name = self._name if self._name is not None else typed["name"].strip()
        problem = None if name else "Type a name."
        problem = problem or users.password_problem(typed["password"], typed["repeat"])
        if problem is None:
            try:
                self._save(name, typed["password"])
            except users.Problem as error:
                problem = str(error)
            except OSError as error:
                problem = f"This could not be saved. {error}"
        if problem:
            self.problem["text"] = problem
        else:
            self.destroy()


def _face(user, size, room, faded):
    """The picture of a user as on the pages: round, or the first letter of
    their name on their color. Returns the content of a PNG file, with room on
    the left."""
    large = 4 * size  # made smaller at the end, which makes the edge smooth
    face = Image.new("RGB", (large, large), user.color)
    try:
        with Image.open(profile._file(user.id)) as picture:
            face.paste(ImageOps.fit(picture.convert("RGB"), (large, large)))
    except OSError:
        # Without a letter when this font does not have it.
        with contextlib.suppress(OSError):
            font, letter = ImageFont.truetype(LETTERS, large // 2), profile.letter(user.name)
            if bytes(font.getmask(letter)) != bytes(font.getmask("\uffff")):
                ImageDraw.Draw(face).text((large / 2, large / 2), letter, look.ON_ACCENT, font, anchor="mm")
    shape = Image.new("L", (large, large))
    ImageDraw.Draw(shape).ellipse((0, 0, large - 1, large - 1), fill=100 if faded else 255)
    face.putalpha(shape)
    file = io.BytesIO()
    with_room = Image.new("RGBA", (size + room, size))
    with_room.paste(face.resize((size, size), Image.Resampling.LANCZOS), (room, 0))
    with_room.save(file, "PNG")
    return file.getvalue()


class Window:
    def __init__(self, root):
        self.root = root
        self.lines = queue.SimpleQueue()  # from the icon
        self._busy = None
        self._after_stop = None
        self._alone = False  # the icon is gone
        root.report_callback_exception = self._report
        root.title("SortaPix - Users and passwords")
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", lambda _event: self.close())
        style = self.look = look.look_of(root)
        root.configure(background=look.BACKGROUND)
        px = style.px
        ring = px(look.RING)
        frame = tk.Frame(root, background=look.BACKGROUND, padx=px(20), pady=px(20))
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)

        def card(row):
            made = style.card(frame)
            made.grid(row=row, sticky="nsew", padx=ring, pady=(0, px(12)))
            made.columnconfigure(0, weight=1)
            return made

        top = card(0)
        self.login = style.label(top, kind="title")
        self.login.grid(row=0, column=0, sticky="w", padx=ring)
        self.meaning = style.wraps(style.label(top, kind="quiet"))
        self.meaning.grid(row=1, column=0, sticky="ew", padx=ring, pady=(px(4), 0))
        self.turn = style.button(top, "", self.turn_login)
        self.turn.grid(row=0, column=1, rowspan=2, padx=(px(16), 0))

        middle = card(1)
        middle.rowconfigure(1, weight=1)
        style.label(middle, "Users", "title").grid(row=0, column=0, sticky="w", padx=ring)
        self.buttons = {"add": style.button(middle, "Add a user", self.add, "Main")}
        self.buttons["add"].grid(row=0, column=1, columnspan=2, sticky="e")
        self.table = ttk.Treeview(middle, columns=("name", "deletes"), show="tree headings", selectmode="browse",
                                  height=4, style="Users.Treeview")
        self.table.heading("name", text="Name", anchor="w")
        self.table.heading("deletes", text="Can delete files", anchor="w")
        self.table.column("#0", width=px(56), minwidth=px(56), stretch=False)
        self.table.column("name", width=px(300))
        self.table.column("deletes", width=px(130), stretch=False)
        self.table.grid(row=1, column=0, columnspan=2, sticky="nsew", padx=ring, pady=px(12))
        self._bar = ttk.Scrollbar(middle, command=self.table.yview, style="Users.Vertical.TScrollbar")
        self._bar.grid(row=1, column=2, sticky="ns", pady=px(12))
        self.table.configure(yscrollcommand=self._scrolled)
        self.table.bind("<<TreeviewSelect>>", lambda _event: self._show_buttons())
        self.nobody = style.label(middle, "Nobody yet. Add a user, and every device asks for a name and password.", "quiet")
        side = tk.Frame(middle, background=look.PANEL)
        side.grid(row=2, column=0, columnspan=3, sticky="w")
        for key, text, command in (
            ("reset", "Reset password", self.reset), ("deletes", "Allow deleting files", self.change_deleting),
            ("remove", "Remove", self.remove), ("back", "Bring back", self.bring_back),
        ):
            self.buttons[key] = style.button(side, text, command)

        here = card(2)
        style.label(here, "On this computer", "title").grid(row=0, column=0, sticky="w", padx=ring)
        style.wraps(style.label(here, "Who is signed in by itself when SortaPix opens the browser here.", "quiet")).grid(
            row=1, column=0, sticky="ew", padx=ring, pady=(px(4), 0))
        self.here = ttk.Combobox(here, state="readonly", width=18, style="Round.TCombobox", font=(look.FONT, 10))
        self.here.grid(row=0, column=1, rowspan=2, padx=(px(16), ring))
        self.here.bind("<<ComboboxSelected>>", lambda _event: self.choose_here())

        last = tk.Frame(frame, background=look.BACKGROUND)
        last.grid(row=3, sticky="ew")
        self.erase_button = style.button(last, "Erase stored data", self.erase, "Outside")
        self.erase_button.pack(side="left")
        style.button(last, "Show log", self.show_log, "Outside").pack(side="left", padx=px(4))
        style.button(last, "Close", self.close, "Outside").pack(side="right")

        self._known, self._people, self._faces, self._shown = None, {}, {}, []
        self.refresh()
        root.update_idletasks()
        root.minsize(root.winfo_reqwidth(), root.winfo_reqheight())

    def _scrolled(self, first, last):
        """Only shows a scroll bar when there is something to scroll."""
        if float(first) <= 0 and float(last) >= 1:
            self._bar.grid_remove()
        else:
            self._bar.grid()
        self._bar.set(first, last)

    def _face(self, user, is_removed):
        key = user, profile.picture_version(user.id), is_removed
        if key not in self._faces:
            self._faces[key] = self.look.picture(_face(user, self.look.px(32), self.look.px(8), is_removed))
        return self._faces[key]

    # What is shown

    def refresh(self):
        """Also called again and again, as users can be added on a page too."""
        if users.is_damaged():
            now = None
        else:
            here = users.signed_in_here()
            everyone, removed = users.everyone(), users.removed()
            pictures = [profile.picture_version(user.id) for user in [*everyone, *removed]]
            now = users.is_on(), everyone, removed, here and here.id, pictures
        if now == self._known and now is not None:
            return
        chosen = self.table.selection()
        self._known, self._people = now, {}
        self.table.delete(*self.table.get_children())
        if now is None:
            self.login["text"] = "The file with the users cannot be read"
            self.meaning["text"] = "Nobody can sign in. You can start over without users."
            self.turn["text"] = "Start over"
            self.here["values"] = ()
            self.nobody.place_forget()
            self._show_buttons()
            return
        on, everyone, removed, here, _pictures = now
        self.login["text"] = "The login is on" if on else "The login is off"
        self.meaning["text"] = ("Every device asks for a name and password." if on else
                                "Anyone on your network who opens SortaPix can see your photos, and change their tags, "
                                "people and albums.")
        self.turn["text"] = "Turn off" if on else "Turn on"
        self.turn.state(["!disabled" if on or everyone else "disabled"])
        for user, is_removed in [*((user, False) for user in everyone), *((user, True) for user in removed)]:
            row = str(user.id)
            self._people[row] = user, is_removed
            self.table.insert("", "end", iid=row, image=self._face(user, is_removed), values=(
                (f"{user.name} (removed)", "") if is_removed else (user.name, "Yes" if user.may_delete else "No")))
        if self._people:
            self.nobody.place_forget()
        else:
            self.nobody.place(in_=self.table, relx=0.5, rely=0.5, anchor="center")
        self.table.selection_set([row for row in chosen if row in self._people] or self.table.get_children()[:1])
        self.here["values"] = [NOBODY, *(user.name for user in everyone)]
        self.here.current(next((at for at, user in enumerate(everyone, 1) if user.id == here), 0))
        self._show_buttons()

    def _chosen(self):
        """(the chosen user or None, whether they were removed)."""
        return self._people.get(next(iter(self.table.selection()), None), (None, False))

    def _show_buttons(self):
        user, is_removed = self._chosen()
        there = user is not None and not is_removed
        possible = {"add": self._known is not None, "reset": there, "deletes": there, "remove": there, "back": is_removed}
        for key, button in self.buttons.items():
            button.state(["!disabled" if possible[key] else "disabled"])
        shown = [key for key in ("reset", "deletes", "remove", "back") if possible[key]]
        if shown != self._shown:  # moving them draws the whole card again
            for key in self._shown:
                self.buttons[key].pack_forget()
            for key in shown:
                self.buttons[key].pack(side="left", padx=(0, self.look.px(4)))
            self._shown = shown
        self.buttons["deletes"]["text"] = "Forbid deleting files" if there and user.may_delete else "Allow deleting files"
        self.here.state(["!disabled" if self._known and self._known[1] else "disabled"])

    # What the buttons do

    def _report(self, kind, error, trace):
        """For what nobody expected. Otherwise a button would just do nothing."""
        traceback.print_exception(kind, error, trace)
        look.tell(self.root, f"This did not work\n\n{kind.__name__}: {error}")

    def _do(self, action, *arguments):
        try:
            action(*arguments)
        except (users.Problem, OSError) as problem:
            look.tell(self.root, str(problem))
        self.refresh()

    def _is_sure(self, question, yes, danger=False):
        return look.ask(self.root, question, yes, danger)

    def turn_login(self):
        if self._known is None:
            if self._is_sure("Start over without users?\n\nThe old file is kept beside the new one, and your library "
                             "stays as it is. Until you add a user, there is no login.", "Start over", danger=True):
                self._do(users.start_over)
        elif not self._known[0]:
            self._do(users.turn, True)
        elif self._is_sure("Turn the login off?\n\nThen anyone who can open SortaPix can see your photos, and change "
                           "their tags, people and albums. The users are kept. Photos that someone hid only for "
                           "themselves stay hidden.", "Turn off", danger=True):
            self._do(users.turn, False)

    def add(self):
        def save(name, password):
            users.add(name, password)
            self.refresh()

        return Form(self.root, "Add a user", "Add", save)

    def reset(self):
        user, _removed = self._chosen()

        def save(_name, password):
            users.set_password(user.id, password)
            look.tell(self.root, f"{user.name} has a new password\n\nThey have to sign in again on every device.")

        return Form(self.root, f"New password for {user.name}", "Save", save, name=user.name)

    def change_deleting(self):
        user, _removed = self._chosen()
        if user.may_delete or self._is_sure(f"Let {user.name} delete files?\n\nThey can then move photos and videos to "
                                            "SortaPix's trash, where they stay for 30 days.", "Allow"):
            self._do(users.allow_deleting, user.id, not user.may_delete)

    def remove(self):
        user, _removed = self._chosen()
        if self._is_sure(f"Remove {user.name}?\n\nThey are signed out everywhere. You can bring them back here, with "
                         "what they had hidden.", "Remove", danger=True):
            self._do(users.remove, user.id)

    def bring_back(self):
        user, _removed = self._chosen()
        self._do(self._bring_back, user)

    def _bring_back(self, user):
        # Someone else may have the name by now.
        name, number = user.name, 2
        while any(users.same_name(name, other.name) for other in users.everyone()):
            name, number = f"{user.name[:users.MAX_NAME - 4]} {number}", number + 1
        users.bring_back(user.id, name)
        look.tell(self.root, f"{name} can sign in again\n\nThe password is the same as before.")

    def choose_here(self):
        at = self.here.current()
        user = self._known[1][at - 1] if at > 0 else None
        if user is not None and not self._is_sure(f"Sign {user.name} in by itself?\n\nWhoever uses this computer can then "
                                                  "open SortaPix without a password.", "Sign in by itself"):
            self._known = None  # shows again what is stored
            self.refresh()
            return
        self._do(users.sign_in_here, user and user.id)

    def show_log(self):
        try:
            os.startfile(os.path.abspath(LOG))
        except OSError as error:
            look.tell(self.root, f"The log cannot be opened\n\n{error}")

    # Erasing, which needs a stopped SortaPix

    def erase(self):
        from backend import erase

        chosen, lines = erase.find()
        if not chosen:
            look.tell(self.root, "There is nothing to erase\n\nSortaPix only keeps data about photos that are gone when "
                                 "you remove or untick a folder, or when files are missing.")
            return
        if len(lines) > MOST_LINES:
            lines = [*lines[:MOST_LINES - 1], f"and {len(lines) - MOST_LINES + 1} more lines like these"]
        listed = "\n".join(f"    {line}" for line in lines)
        if not self._is_sure(f"Erase what SortaPix has stored about these photos?\n\n{listed}\n\n{erase.MEANING}\n\n"
                             "SortaPix stops for this, and starts again by itself.", "Erase", danger=True):
            return
        self._show_busy("SortaPix is stopping.")
        self._after_stop = lambda: self._erase_now(chosen)
        _tell_the_icon("stop")

    def _erase_now(self, chosen):
        from backend import erase

        self._say_busy("Erasing. Please leave this computer on.")
        done = []

        def work():
            try:
                # Something may have come back while SortaPix was stopping.
                now, _lines = erase.find()
                still = {number: now[number] for number in chosen if number in now}
                done.append(f"Erased\n\n{erase.outcome(still, erase.erase(still)).removeprefix('Done. ')}")
            except Exception as error:
                done.append(f"This did not work\n\n{type(error).__name__}: {error}\n\nYou can try it again.")

        worker = threading.Thread(target=work)
        worker.start()

        def finish():
            if worker.is_alive():
                self.root.after(100, finish)
                return
            _tell_the_icon("start")
            self._end_busy()
            text = done[0]
            if self._alone:
                text += "\n\nSortaPix is not running any more. Start it again to use it."
            look.tell(self.root, text)
            if self._alone:
                self.close()

        finish()

    def _show_busy(self, text):
        self._busy = tk.Toplevel(self.root, background=look.PANEL)
        self._busy.withdraw()
        self._busy.title("SortaPix")
        self._busy.transient(self.root)
        self._busy.resizable(False, False)
        self._busy.protocol("WM_DELETE_WINDOW", lambda: None)
        self._busy_text = self.look.label(self._busy, text)
        self._busy_text.pack(padx=self.look.px(28), pady=self.look.px(24))
        look.place(self._busy, self.root)

    def _say_busy(self, text):
        self._busy_text["text"] = text

    def _end_busy(self):
        self._busy.destroy()
        self._busy = None

    # The window itself

    def close(self):
        if self._busy is None:
            self.root.destroy()

    def come_to_front(self):
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(200, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()

    def look_for_lines(self):
        """What the icon has sent. Only this thread may touch the window."""
        while not self.lines.empty():
            line = self.lines.get()
            if line == "show":
                self.come_to_front()
            elif line == "stopped" and self._after_stop is not None:
                after, self._after_stop = self._after_stop, None
                after()
            elif line == "updating" and self._after_stop is not None:
                self._after_stop = None
                self._end_busy()
                look.tell(self.root, "Nothing was erased\n\nSortaPix is preparing an update. Try it again after the "
                                     "update.")
            elif line is None:
                # The icon is gone, and with it whoever could start SortaPix.
                # What is being erased is finished first.
                self._alone = True
                if self._after_stop is not None:
                    self._end_busy()
                    self._after_stop = None
                self.close()
                return
        self.root.after(100, self.look_for_lines)

    def look_again(self):
        self.refresh()
        self.root.after(LOOK_AGAIN_MS, self.look_again)


def run():
    look.sharp_text()
    root = tk.Tk()
    root.withdraw()
    if sys.platform == "win32":
        root.iconbitmap(default="static/favicon.ico")
    window = Window(root)
    look.dark_frame(root, look.BACKGROUND)

    launcher.when_launcher_ends(lambda: window.lines.put(None), window.lines.put)
    window.come_to_front()
    window.look_for_lines()
    window.look_again()
    root.mainloop()
