"""The pages work without the internet: SortaPix brings its own fonts, icons
and scripts."""
import hashlib
import re
from pathlib import Path

import pytest
from fontTools.ttLib import TTFont

from test_tile_markup import parse

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
README = (ROOT / "README.md").read_text(encoding="utf-8")
BASE = (ROOT / "templates/base.html").read_text(encoding="utf-8")
FONTS = STATIC / "fonts"
ICON_FONT = FONTS / "material-symbols-outlined.ttf"
# The Map page has its own test file, tests/test_map_page.py.
PAGES = sorted(path for path in (ROOT / "templates").glob("*.html") if path.name != "map.html")
OWN_SCRIPTS = [STATIC / f"{name}.js" for name in ("dialogs", "folders", "info", "modal", "options", "photo-map", "select", "sheet", "stack", "theme")]


def loaded_files(html):
    """The address of everything a page loads by itself. Links to follow are not."""
    return [(attrs.get("src") or attrs.get("href")).split("?v=")[0] for tag, attrs in parse(html).elements
            if attrs.get("src") or (tag == "link" and attrs.get("href"))]


def icons_in_use():
    """The name of every icon that a page or script can show."""
    text = "\n".join(path.read_text(encoding="utf-8") for path in [*(ROOT / "templates").glob("*.html"), *OWN_SCRIPTS])
    names = re.findall(r"material-symbols-outlined[^<>]*>\s*([a-z0-9_]+)\s*<", text)
    names += re.findall(r'materialIcon\("([a-z0-9_]+)"', text)
    names += re.findall(r'makeTagChip\([^,]+, "([a-z0-9_]+)"', text)
    names += re.findall(r'const (?:dark|light)Icon = "([a-z0-9_]+)"', text)
    for line in re.findall(r'"material-symbols-outlined", (.*)\)', text):
        names += re.findall(r'"([a-z0-9_]+)"', line)
    return set(names)


def icons_in_font():
    """The names that the icon font turns into a picture."""
    font = TTFont(ICON_FONT)
    letters = {glyph: chr(code) for code, glyph in font.getBestCmap().items()}
    names = set()
    for lookup in font["GSUB"].table.LookupList.Lookup:
        for table in lookup.SubTable:
            table = getattr(table, "ExtSubTable", table)
            for first, ligatures in getattr(table, "ligatures", {}).items():
                names |= {"".join(letters[glyph] for glyph in [first, *ligature.Component]) for ligature in ligatures}
    return names


@pytest.mark.parametrize("page", PAGES, ids=lambda path: path.name)
def test_no_page_loads_a_file_from_another_site(page):
    for address in loaded_files(page.read_text(encoding="utf-8")):
        assert not re.match(r"\s*(https?:)?//", address), address


def test_every_script_and_style_of_the_base_page_is_there():
    files = [address for address in loaded_files(BASE) if address.endswith((".js", ".css"))]
    assert files
    for address in files:
        assert (ROOT / address.lstrip("/")).is_file(), address


@pytest.mark.parametrize("name", ["style.css", "fonts.css", "cropper.min.css"])
def test_the_styles_load_nothing_from_another_site(name):
    style = (STATIC / name).read_text(encoding="utf-8")
    assert "@import" not in style
    for address in re.findall(r"url\(\s*['\"]?([^'\")]+)", style):
        assert address.startswith("data:") or (STATIC / address.split("?")[0]).is_file(), address


def test_the_base_page_loads_the_fonts():
    assert "/static/fonts.css" in loaded_files(BASE)


def test_every_font_file_is_in_the_style():
    style = (STATIC / "fonts.css").read_text(encoding="utf-8")
    files = {f"fonts/{path.name}" for path in FONTS.iterdir()}
    assert files and files == {address.split("?")[0] for address in re.findall(r"url\(([^)]+)\)", style)}


@pytest.mark.parametrize("family", ["Roboto", "Google Sans"])
def test_the_text_fonts_come_in_every_weight(family):
    style = (STATIC / "fonts.css").read_text(encoding="utf-8")
    faces = [face for face in re.findall(r"@font-face \{(.*?)\}", style, re.S) if f"font-family: '{family}'" in face]
    assert {re.search(r"font-weight: (\d+)", face)[1] for face in faces} == {"400", "500", "700"}


def test_the_icon_font_is_asked_for_by_its_version():
    """A browser that has the font goes on drawing with it as long as its
    address is the same, even after it was sent a new one."""
    version = hashlib.sha256(ICON_FONT.read_bytes()).hexdigest()[:12]
    address = f"fonts/{ICON_FONT.name}?v={version}"
    assert address in (STATIC / "fonts.css").read_text(encoding="utf-8"), f"static/fonts.css has to name {address}"


def test_the_icon_font_has_every_icon_in_use():
    """The font holds only the icons in use. For a new icon, get a new file, as
    static/fonts.css explains."""
    in_use = icons_in_use()
    assert {"hub", "play_circle", "add", "light_mode", "expand_more"} <= in_use
    assert in_use <= icons_in_font()


def test_the_cropper_script_and_style_belong_together():
    """The script used to come from another site, and the style in static/ was not used."""
    assert {"/static/cropper.min.js", "/static/cropper.min.css"} <= set(loaded_files(BASE))
    versions = {re.search(r"Cropper\.js v([\d.]+)", (STATIC / name).read_text(encoding="utf-8"))[1]
                for name in ("cropper.min.js", "cropper.min.css")}
    assert versions == {"1.6.1"}


@pytest.mark.parametrize("name, files", [
    ("roboto", "static/fonts/roboto-*.woff2"),
    ("google-sans", "static/fonts/google-sans-*.woff2"),
    ("material-symbols", "static/fonts/material-symbols-outlined.ttf"),
    ("cropper", "static/cropper.min.js"),
])
def test_the_shipped_files_come_with_their_license(name, files):
    assert f"`{files}`" in README
    license_file = f"static/licenses/{name}.txt"
    assert f"`{license_file}`" in README
    assert "license" in (ROOT / license_file).read_text(encoding="utf-8").lower()
