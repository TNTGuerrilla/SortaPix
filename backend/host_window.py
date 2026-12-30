"""The window "Users and passwords", which the icon next to the clock opens: what
could lock someone out, or let someone in. The same as backend/users_terminal.py,
and like there, no page can do it.

It is a program of its own, started by tray.py. A line it prints tells the icon
to stop or start SortaPix, and "stopped" comes back.
"""
import contextlib
import os
import queue
import sys
import threading
import tkinter as tk
import traceback
from tkinter import messagebox, ttk

import launcher
from backend import users

LOG = "data/logs/sortapix.log"
NOBODY = "Nobody"
LOOK_AGAIN_MS = 2000
MOST_LINES = 15  # of a question, whose buttons must stay on the screen


def _tell_the_icon(line):
    with contextlib.suppress(OSError):  # it may be gone
        print(line, flush=True)


class Form(tk.Toplevel):
    """Asks for a password twice, and for a name first when `name` is None.
    save(name, password) may raise users.Problem, which is shown here."""

    def __init__(self, parent, title, button, save, name=None):
        super().__init__(parent)
        self.title(title)
        self.transient(parent)
        self.resizable(False, False)
        self._save, self._name = save, name
        frame = ttk.Frame(self, padding=16)
        frame.grid()
        self.entries = {}
        fields = [] if name is not None else [("name", "Name", "")]
        fields += [("password", f"Password (at least {users.MIN_PASSWORD} characters)", "\u2022"),
                   ("repeat", "Password again", "\u2022")]
        for row, (key, label, hidden) in enumerate(fields):
            ttk.Label(frame, text=label).grid(row=2 * row, sticky="w", pady=(8 if row else 0, 2))
            self.entries[key] = ttk.Entry(frame, width=36, show=hidden)
            self.entries[key].grid(row=2 * row + 1, columnspan=2)
        self.problem = ttk.Label(frame, foreground="#b00020", wraplength=260)
        self.problem.grid(row=10, columnspan=2, sticky="w", pady=8)
        self.ok = ttk.Button(frame, text=button, command=self.done, default="active")
        self.ok.grid(row=11, column=0, sticky="w")
        ttk.Button(frame, text="Cancel", command=self.destroy).grid(row=11, column=1, sticky="e")
        self.bind("<Return>", lambda _event: self.done())
        self.bind("<Escape>", lambda _event: self.destroy())
        _place(self, parent)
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


def _place(window, parent):
    """In front of its parent, which gets nothing to do until it is closed."""
    window.withdraw()
    window.update_idletasks()
    window.geometry(f"+{parent.winfo_rootx() + 40}+{parent.winfo_rooty() + 40}")
    if parent.winfo_viewable():
        window.deiconify()
        window.grab_set()


class Window:
    def __init__(self, root):
        self.root = root
        self.lines = queue.SimpleQueue()  # from the icon
        self._busy = None
        self._after_stop = None
        self._alone = False  # the icon is gone
        root.report_callback_exception = self._report
        root.title("SortaPix - Users and passwords")
        root.minsize(520, 420)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", lambda _event: self.close())
        frame = ttk.Frame(root, padding=16)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(2, weight=1)

        self.login = ttk.Label(frame, wraplength=360, justify="left")
        self.login.grid(row=0, column=0, sticky="w")
        self.turn = ttk.Button(frame, command=self.turn_login)
        self.turn.grid(row=0, column=1, sticky="ew", padx=(12, 0))

        self.table = ttk.Treeview(frame, columns=("name", "deletes"), show="headings", selectmode="browse", height=8)
        self.table.heading("name", text="Name", anchor="w")
        self.table.heading("deletes", text="Can delete files", anchor="w")
        self.table.column("deletes", width=130, stretch=False)
        self.table.grid(row=2, column=0, sticky="nsew", pady=12)
        self.table.bind("<<TreeviewSelect>>", lambda _event: self._show_buttons())
        side = ttk.Frame(frame)
        side.grid(row=2, column=1, sticky="n", padx=(12, 0), pady=12)
        self.buttons = {}
        for key, text, command in (
            ("add", "Add a user...", self.add), ("reset", "Reset password...", self.reset),
            ("deletes", "Allow deleting files", self.change_deleting), ("remove", "Remove", self.remove),
            ("back", "Bring back", self.bring_back),
        ):
            self.buttons[key] = ttk.Button(side, text=text, command=command, width=22)
            self.buttons[key].pack(fill="x", pady=(0, 6))

        ttk.Label(frame, text="When SortaPix opens the browser on this computer, sign in:").grid(row=3, column=0, sticky="w")
        self.here = ttk.Combobox(frame, state="readonly", width=20)
        self.here.grid(row=3, column=1, sticky="ew", padx=(12, 0))
        self.here.bind("<<ComboboxSelected>>", lambda _event: self.choose_here())

        ttk.Separator(frame).grid(row=4, columnspan=2, sticky="ew", pady=16)
        last = ttk.Frame(frame)
        last.grid(row=5, columnspan=2, sticky="ew")
        self.erase_button = ttk.Button(last, text="Erase stored data...", command=self.erase)
        self.erase_button.pack(side="left")
        ttk.Button(last, text="Show log", command=self.show_log).pack(side="left", padx=8)
        ttk.Button(last, text="Close", command=self.close).pack(side="right")

        self._known, self._people = None, {}
        self.refresh()

    # What is shown

    def refresh(self):
        """Also called again and again, as users can be added on a page too."""
        if users.is_damaged():
            now = None
        else:
            here = users.signed_in_here()
            now = users.is_on(), users.everyone(), users.removed(), here and here.id
        if now == self._known and now is not None:
            return
        chosen = self.table.selection()
        self._known, self._people = now, {}
        self.table.delete(*self.table.get_children())
        if now is None:
            self.login["text"] = "The file with the users cannot be read, so nobody can sign in."
            self.turn["text"] = "Start over..."
            self.here["values"] = ()
            self._show_buttons()
            return
        on, everyone, removed, here = now
        self.login["text"] = ("The login is on: every device asks for a name and password." if on else
                              "The login is off: anyone on your network who opens SortaPix can see your photos, and "
                              "change their tags, people and albums.")
        self.turn["text"] = "Turn the login off..." if on else "Turn the login on"
        self.turn.state(["!disabled" if on or everyone else "disabled"])
        for user, is_removed in [*((user, False) for user in everyone), *((user, True) for user in removed)]:
            row = str(user.id)
            self._people[row] = user, is_removed
            self.table.insert("", "end", iid=row, values=(
                (f"{user.name} (removed)", "") if is_removed else (user.name, "Yes" if user.may_delete else "No")))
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
        self.buttons["deletes"]["text"] = "Forbid deleting files" if there and user.may_delete else "Allow deleting files"
        self.here.state(["!disabled" if self._known and self._known[1] else "disabled"])

    # What the buttons do

    def _report(self, kind, error, trace):
        """For what nobody expected. Otherwise a button would just do nothing."""
        traceback.print_exception(kind, error, trace)
        messagebox.showwarning("SortaPix", f"This did not work. {kind.__name__}: {error}", parent=self.root)

    def _do(self, action, *arguments):
        try:
            action(*arguments)
        except (users.Problem, OSError) as problem:
            messagebox.showwarning("SortaPix", str(problem), parent=self.root)
        self.refresh()

    def _is_sure(self, question):
        return messagebox.askyesno("SortaPix", question, default="no", icon="warning", parent=self.root)

    def turn_login(self):
        if self._known is None:
            if self._is_sure("Start over without users?\n\nThe old file is kept beside the new one, and your library "
                             "stays as it is. Until you add a user, there is no login."):
                self._do(users.start_over)
        elif not self._known[0]:
            self._do(users.turn, True)
        elif self._is_sure("Turn the login off?\n\nThen anyone who can open SortaPix can see your photos, and change "
                           "their tags, people and albums. The users are kept. Photos that someone hid only for "
                           "themselves stay hidden."):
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
            messagebox.showinfo("SortaPix", f"{user.name} has a new password, and has to sign in again on every device.",
                                parent=self.root)

        return Form(self.root, f"New password for {user.name}", "Save", save, name=user.name)

    def change_deleting(self):
        user, _removed = self._chosen()
        if user.may_delete or self._is_sure(f"Let {user.name} delete files?\n\nThey can then move photos and videos to "
                                            "SortaPix's trash, where they stay for 30 days."):
            self._do(users.allow_deleting, user.id, not user.may_delete)

    def remove(self):
        user, _removed = self._chosen()
        if self._is_sure(f"Remove {user.name}?\n\nThey are signed out everywhere. You can bring them back here, with "
                         "what they had hidden."):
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
        messagebox.showinfo("SortaPix", f"{name} can sign in again, with the same password as before.", parent=self.root)

    def choose_here(self):
        at = self.here.current()
        user = self._known[1][at - 1] if at > 0 else None
        if user is not None and not self._is_sure(f"Sign {user.name} in by itself?\n\nWhoever uses this computer can then "
                                                  "open SortaPix without a password."):
            self._known = None  # shows again what is stored
            self.refresh()
            return
        self._do(users.sign_in_here, user and user.id)

    def show_log(self):
        try:
            os.startfile(os.path.abspath(LOG))
        except OSError as error:
            messagebox.showwarning("SortaPix", f"The log cannot be opened. {error}", parent=self.root)

    # Erasing, which needs a stopped SortaPix

    def erase(self):
        from backend import erase

        chosen, lines = erase.find()
        if not chosen:
            messagebox.showinfo("SortaPix", "There is nothing to erase.\n\nSortaPix only keeps data about photos that "
                                            "are gone when you remove or untick a folder, or when files are missing.",
                                parent=self.root)
            return
        if len(lines) > MOST_LINES:
            lines = [*lines[:MOST_LINES - 1], f"and {len(lines) - MOST_LINES + 1} more lines like these"]
        listed = "\n".join(f"    {line}" for line in lines)
        if not self._is_sure(f"Erase what SortaPix has stored about these photos?\n\n{listed}\n\n{erase.MEANING}\n\n"
                             "SortaPix stops for this, and starts again by itself."):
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
                done.append(("showinfo", erase.outcome(still, erase.erase(still))))
            except Exception as error:
                done.append(("showwarning", f"This did not work. {type(error).__name__}: {error}\n\nYou can try it again."))

        worker = threading.Thread(target=work)
        worker.start()

        def look():
            if worker.is_alive():
                self.root.after(100, look)
                return
            _tell_the_icon("start")
            self._end_busy()
            kind, text = done[0]
            if self._alone:
                text += "\n\nSortaPix is not running any more. Start it again to use it."
            getattr(messagebox, kind)("SortaPix", text, parent=self.root)
            if self._alone:
                self.close()

        look()

    def _show_busy(self, text):
        self._busy = tk.Toplevel(self.root)
        self._busy.title("SortaPix")
        self._busy.transient(self.root)
        self._busy.resizable(False, False)
        self._busy.protocol("WM_DELETE_WINDOW", lambda: None)
        self._busy_text = ttk.Label(self._busy, text=text, padding=24)
        self._busy_text.pack()
        _place(self._busy, self.root)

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
                messagebox.showinfo("SortaPix", "Nothing was erased, because SortaPix is preparing an update. Try it again "
                                                "after the update.", parent=self.root)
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
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # or the text would be blurred
    root = tk.Tk()
    if sys.platform == "win32":
        root.iconbitmap("static/favicon.ico")
    window = Window(root)

    launcher.when_launcher_ends(lambda: window.lines.put(None), window.lines.put)
    window.come_to_front()
    window.look_for_lines()
    window.look_again()
    root.mainloop()
