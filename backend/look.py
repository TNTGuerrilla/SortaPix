"""How the windows of the icon next to the clock look: like the pages, in their
dark colors. tkinter has no round corners, so the shapes are drawn here.

python main_web.py --message shows one question or message for tray.py. This
uses only Python's own library, because the packages may be exchanged while a
message is open.
"""
import base64
import contextlib
import json
import struct
import sys
import tkinter as tk
import zlib
from tkinter import ttk

BACKGROUND, PANEL, LINE = "#060F1F", "#0B1E3A", "#1F4F73"
TEXT, QUIET, ACCENT, ON_ACCENT, DANGER = "#E6F1FF", "#AFC7DC", "#19CFFF", "#060F1F", "#FF8A80"
FONT, STRONG = "Segoe UI", "Segoe UI Semibold"
YES, NO = 10, 11  # what the program for a message ends with
RING = 3  # around a button is room for one, so other things need the same room to line up


def mixed(color, other, part):
    """`part` of `color` on top of `other`."""
    pairs = zip(_channels(color), _channels(other))
    return "#" + "".join(f"{round(one * part + two * (1 - part)):02X}" for one, two in pairs)


def _channels(color):
    return [int(color[at:at + 2], 16) for at in (1, 3, 5)]


CHOSEN, HOVER = mixed(ACCENT, PANEL, 0.18), mixed(ACCENT, PANEL, 0.08)


def _png(width, height, color_at):
    """A picture file. color_at(x, y) gives red, green, blue and how solid."""
    rows = b"".join(b"\0" + b"".join(bytes(color_at(x + 0.5, y + 0.5)) for x in range(width)) for y in range(height))

    def part(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + part(b"IDAT", zlib.compress(rows)) + part(b"IEND", b""))


def _round(size, radius, fill, edge, thick, behind, ring=None, gap=0):
    """A square with round corners, of which ttk stretches the middle. `ring` is
    drawn around it, `gap` away, where otherwise is nothing."""
    middle = size / 2

    def covered(distance):
        return max(0.0, min(1.0, 0.5 - distance))

    def color_at(x, y):
        inner = middle - gap - radius
        across, down = max(abs(x - middle) - inner, 0), max(abs(y - middle) - inner, 0)
        distance = (across ** 2 + down ** 2) ** 0.5 - radius
        layers = [(edge, covered(distance)), (fill, covered(distance + thick))]
        if ring:
            layers = [(ring, covered(distance - gap)), (behind, covered(distance - gap + thick * 2)), *layers]
        color = _channels(behind)
        for paint, part in layers:
            color = [one * part + two * (1 - part) for one, two in zip(_channels(paint), color)]
        return *(round(channel) for channel in color), 255

    return _png(size, size, color_at)


def _arrow(size, color, behind):
    """Points down, like that of a list on a page."""
    def color_at(x, y):
        across, down = abs(x - size / 2), y - size * 0.4
        part = max(0.0, min(1.0, 1.0 - abs(across + down - size * 0.2) * 0.7)) if across < size * 0.2 else 0
        return *(round(one * part + two * (1 - part)) for one, two in zip(_channels(color), _channels(behind))), 255

    return _png(size, size, color_at)


class Look:
    """Prepares one Tk program. Kept as root.look, with the pictures."""

    def __init__(self, root):
        self.root, self._pictures = root, []
        self.middles = {}  # how large the part of each shape is that is repeated
        self.scale = root.winfo_fpixels("1i") / 96
        root.configure(background=BACKGROUND)
        style = self.style = ttk.Style(root)
        style.theme_use("clam")  # that of Windows ignores colors
        px = self.px
        for name, fill, text, edge, behind in (
            ("Plain", BACKGROUND, TEXT, LINE, PANEL), ("Main", ACCENT, ON_ACCENT, ACCENT, PANEL),
            ("Danger", DANGER, ON_ACCENT, DANGER, PANEL), ("Outside", PANEL, TEXT, LINE, BACKGROUND),
        ):
            self._button(name, fill, text, edge, behind)
        self._shape("Card.border", px(34), px(16), PANEL, LINE, BACKGROUND)
        style.layout("Card.TFrame", [("Card.border", {"sticky": "nsew"})])
        style.configure("Card.TFrame", background=BACKGROUND)
        field = {"fill": BACKGROUND, "edge": LINE, "behind": PANEL}
        self._shape("Round.field", px(24), px(8), **field, states=[("focus", {**field, "edge": ACCENT})], padding=px(2))
        style.layout("Round.TEntry", [("Round.field", {"sticky": "nsew", "children": [
            ("Entry.padding", {"sticky": "nsew", "children": [("Entry.textarea", {"sticky": "nsew"})]})]})])
        colors = {"foreground": TEXT, "insertcolor": TEXT, "selectbackground": ACCENT, "selectforeground": ON_ACCENT,
                  "fieldbackground": BACKGROUND, "background": PANEL}
        style.configure("Round.TEntry", padding=(px(10), px(7)), **colors)
        style.element_create("Round.arrow", "image", self.picture(_arrow(px(24), QUIET, BACKGROUND)), sticky="")
        style.layout("Round.TCombobox", [("Round.field", {"sticky": "nsew", "children": [
            ("Round.arrow", {"side": "right", "sticky": ""}),
            ("Combobox.padding", {"sticky": "nsew", "children": [("Combobox.textarea", {"sticky": "nsew"})]})]})])
        style.configure("Round.TCombobox", padding=(px(10), px(6)), **colors)
        plain = [("readonly", TEXT)]
        style.map("Round.TCombobox", foreground=[("disabled", LINE), *plain], selectforeground=plain,
                  selectbackground=[("readonly", BACKGROUND)], fieldbackground=[("readonly", BACKGROUND)])
        for option, value in (("background", BACKGROUND), ("foreground", TEXT), ("selectBackground", CHOSEN),
                              ("selectForeground", TEXT), ("font", (FONT, 10)), ("borderWidth", 0),
                              ("highlightThickness", 0)):
            root.option_add(f"*TCombobox*Listbox.{option}", value)
        style.layout("Users.Treeview", [("Treeview.treearea", {"sticky": "nsew"})])
        # Without the room for a sign that opens a row.
        style.layout("Users.Treeview.Item", [("Treeitem.padding", {"sticky": "nsew", "children": [
            ("Treeitem.image", {"side": "left", "sticky": ""})]})])
        style.configure("Users.Treeview", background=PANEL, fieldbackground=PANEL, foreground=TEXT, borderwidth=0,
                        rowheight=px(48), font=(FONT, 10))
        style.map("Users.Treeview", background=[("selected", CHOSEN)], foreground=[("selected", TEXT)])
        style.configure("Users.Treeview.Heading", background=PANEL, foreground=QUIET, relief="flat", borderwidth=0,
                        font=(FONT, 9), padding=(px(4), px(4)))
        style.map("Users.Treeview.Heading", background=[("active", PANEL)])
        style.layout("Users.Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
            ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nsew"})]})])
        style.configure("Users.Vertical.TScrollbar", background=LINE, troughcolor=PANEL, borderwidth=0, relief="flat",
                        bordercolor=PANEL, lightcolor=LINE, darkcolor=LINE, arrowsize=px(8), gripcount=0)
        style.map("Users.Vertical.TScrollbar", background=[("active", ACCENT)])

    def px(self, pixels):
        return round(pixels * self.scale)

    def picture(self, png=None):
        made = tk.PhotoImage(master=self.root, **({"data": base64.b64encode(png)} if png else {}))
        self._pictures.append(made)  # Tk itself does not keep it
        return made

    def _shape(self, name, size, radius, fill, edge, behind, states=(), gap=0, **options):
        border, middle = size // 2 - 1, 200
        self.middles[name] = middle

        def drawn(fill, edge, behind, ring=None):
            small = self.picture(_round(size, radius, fill, edge, max(1, self.scale), behind, ring, gap))
            return self._widened(small, size, border, middle)

        self.style.element_create(name, "image", drawn(fill, edge, behind),
                                  *((*state.split(), drawn(**look)) for state, look in states),
                                  border=border, width=size, height=size, sticky="nsew", **options)

    def _widened(self, small, size, border, middle):
        """The same shape with a larger middle. ttk fills a shape by repeating
        that, which takes a second for a whole card when it is only a few dots."""
        large = self.picture()
        parts = ((0, border, 0, border), (border, size - border, border, border + middle),
                 (size - border, size, border + middle, 2 * border + middle))
        for top, bottom, to_top, to_bottom in parts:
            for left, right, to_left, to_right in parts:
                self.root.tk.call(large, "copy", small, "-from", left, top, right, bottom,
                                  "-to", to_left, to_top, to_right, to_bottom)
        return large

    def _button(self, name, fill, text, edge, behind):
        """As on the pages: a pill, with a ring when the keyboard is on it."""
        px, usual = self.px, {"fill": fill, "edge": edge, "behind": behind}
        bright = {**usual, "fill": mixed("#FFFFFF", fill, 0.25), "edge": mixed("#FFFFFF", fill, 0.25)}
        over = {**usual, "edge": ACCENT} if fill in (BACKGROUND, PANEL) else bright
        faint = {**usual, "fill": mixed(fill, behind, 0.45), "edge": mixed(edge, behind, 0.45)}
        size, gap = px(42), px(RING)
        self._shape(f"{name}.pill", size, size / 2 - gap, **usual, gap=gap, states=[
            ("disabled", faint), ("focus", {**usual, "ring": ACCENT if fill != ACCENT else TEXT}),
            ("active", over)], padding=0)
        style = f"{name}.TButton"
        self.style.layout(style, [(f"{name}.pill", {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": ""})]})]})])
        self.style.configure(style, background=behind, foreground=text, font=(STRONG, 10), anchor="center",
                             padding=(px(18), px(9)))
        self.style.map(style, foreground=[("disabled", mixed(text, behind, 0.45))], background=[("active", behind)])

    def button(self, parent, text, command, kind="Plain"):
        made = ttk.Button(parent, text=text, command=command, style=f"{kind}.TButton", cursor="hand2")
        made.bind("<Return>", lambda _event: made.invoke() and None or "break")
        return made

    def card(self, parent):
        return ttk.Frame(parent, style="Card.TFrame", padding=self.px(18))

    def label(self, parent, text="", kind="usual", behind=PANEL):
        """Text that wraps at the width it is given."""
        font, color = {"usual": ((FONT, 10), TEXT), "quiet": ((FONT, 10), QUIET), "title": ((STRONG, 12), TEXT),
                       "problem": ((FONT, 10), DANGER)}[kind]
        return tk.Label(parent, text=text, font=font, foreground=color, background=behind, justify="left", anchor="w",
                        borderwidth=0, padx=0)

    def wraps(self, label):
        label.bind("<Configure>", lambda event: label.configure(wraplength=event.width))
        return label


def look_of(widget):
    root = widget._root()
    if not hasattr(root, "look"):
        root.look = Look(root)
    return root.look


def dark_frame(window, color):
    """Windows draws the title bar. It takes any color since Windows 11, and is
    at least dark before that."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    window.update_idletasks()
    red, green, blue = _channels(color)
    set_attribute = ctypes.WinDLL("dwmapi").DwmSetWindowAttribute
    set_attribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    DARK, CAPTION = 20, 35
    for attribute, value in ((DARK, 1), (CAPTION, red | green << 8 | blue << 16)):
        value = ctypes.c_int(value)
        set_attribute(int(window.wm_frame(), 16), attribute, ctypes.byref(value), 4)


def sharp_text():
    """To be called before the first window, or the text would be blurred."""
    if sys.platform == "win32":
        import ctypes

        with contextlib.suppress(OSError, AttributeError):
            ctypes.windll.shcore.SetProcessDpiAwareness(1)


def place(window, parent=None):
    """Show a window that was made withdrawn: over its parent, which gets
    nothing to do until it is closed, or in the middle of the screen."""
    window.update_idletasks()
    width, height = window.winfo_reqwidth(), window.winfo_reqheight()
    if parent is not None:
        left = parent.winfo_rootx() + (parent.winfo_width() - width) // 2
        top = parent.winfo_rooty() + (parent.winfo_height() - height) // 3
    else:
        left, top = (window.winfo_screenwidth() - width) // 2, (window.winfo_screenheight() - height) // 3
    window.geometry(f"+{max(left, 0)}+{max(top, 0)}")
    dark_frame(window, PANEL)
    if parent is None or parent.winfo_viewable():
        window.deiconify()
        if parent is not None:
            window.grab_set()


class Box(tk.Toplevel):
    """A message, or a question when there is a text for `no`. The first
    paragraph of the text is its title. `answer` is True for `yes`."""

    def __init__(self, parent, text, yes="OK", no=None, safe="yes", danger=False):
        super().__init__(parent, background=PANEL)
        self.withdraw()
        self.title("SortaPix")
        self.resizable(False, False)
        self.answer = False
        look = look_of(self)
        px = look.px
        frame = tk.Frame(self, background=PANEL, padx=px(24), pady=px(20))
        frame.pack()
        title, _, rest = text.partition("\n\n")
        for part, kind, space in ((title, "title" if rest else "usual", 0), (rest, "quiet", px(8))):
            if part:
                label = look.label(frame, part, kind)
                label.configure(wraplength=px(400))
                label.pack(anchor="w", pady=(space, 0))
        tk.Frame(frame, background=PANEL, width=px(400), height=px(18)).pack()
        buttons = tk.Frame(frame, background=PANEL)
        buttons.pack(anchor="e")
        self.no = no and look.button(buttons, no, self.destroy)
        if self.no:
            self.no.pack(side="left", padx=(0, px(4)))
        self.yes = look.button(buttons, yes, self._agree, "Danger" if danger else "Main")
        self.yes.pack(side="left")
        self.first = self.no if self.no and safe == "no" else self.yes
        self.bind("<Escape>", lambda _event: self.destroy())

    def _agree(self):
        self.answer = True
        self.destroy()

    def wait(self, parent=None):
        """Show it, and return the answer once there is one."""
        if parent is not None:
            self.transient(parent)
        place(self, parent)
        self.first.focus_set()
        self.wait_window()
        return self.answer


def tell(parent, text):
    Box(parent, text).wait(parent)


def ask(parent, text, yes, danger=False):
    """Enter answers no, as this is for what is hard to take back."""
    return Box(parent, text, yes, "Cancel", safe="no", danger=danger).wait(parent)


def message(described):
    """Show what tray.py asks for, and return YES or NO."""
    sharp_text()
    root = tk.Tk()
    root.withdraw()
    if sys.platform == "win32":
        root.iconbitmap(default="static/favicon.ico")
    box = Box(root, **json.loads(described))
    box.attributes("-topmost", True)
    box.after(50, box.focus_force)
    box.after(100, box.first.focus_set)
    return YES if box.wait() else NO
