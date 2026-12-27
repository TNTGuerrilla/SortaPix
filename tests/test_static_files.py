"""Scripts and styles: a browser may keep them, but never mixes old and new ones."""
import os
import re
import shutil
import textwrap
from pathlib import Path

import pytest
from PIL import Image

from backend import pages
from test_login import visitor  # noqa: F401 - a fixture

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = sorted((ROOT / "templates").glob("*.html"))


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda path: path.name)
def test_every_script_and_style_is_asked_for_by_version(template):
    text = template.read_text(encoding="utf-8")
    for address in re.findall(r'"(/static/[^"]+\.(?:js|css)[^"]*)"', text):
        assert address.endswith("?v={{ files_version() }}"), address


@pytest.mark.parametrize("name", ["base.html", "login.html"])
def test_a_browser_tab_has_the_icon_of_sortapix(visitor, name):  # noqa: F811
    text = (ROOT / "templates" / name).read_text(encoding="utf-8")
    address = re.search(r'<link rel="icon"[^>]*href="([^"?]+)', text).group(1)
    answer = visitor().get(address)  # also before anyone signed in
    assert answer.status_code == 200
    with Image.open(ROOT / address.lstrip("/")) as icon:
        assert {(16, 16), (32, 32), (48, 48)} <= icon.info["sizes"]


def test_the_version_changes_with_any_script_or_style(tmp_path):
    folder = tmp_path / "static"
    shutil.copytree(ROOT / "static", folder, ignore=shutil.ignore_patterns("thumbs", "fonts", "licenses"))
    before = pages.files_version(folder)
    assert re.fullmatch(r"[0-9a-f]{12}", before) and pages.files_version(folder) == before
    script = folder / "modal.js"
    script.write_text(script.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    after = pages.files_version(folder)
    assert after != before
    # The same size, at another time.
    os.utime(script, (1, 1))
    assert pages.files_version(folder) not in (before, after)


@pytest.mark.slow
def test_a_named_version_is_kept_and_anything_else_is_asked_for_each_time(visitor):  # noqa: F811
    client = visitor()
    page = client.get("/").text
    named = re.search(r'"(/static/modal\.js\?v=[0-9a-f]{12})"', page).group(1)
    assert "max-age=31536000" in client.get(named).headers["cache-control"]
    for address in ("/static/modal.js", "/static/fonts.css?w=1"):
        kept = client.get(address).headers["cache-control"]
        assert "no-cache" in kept and "max-age" not in kept
    assert "max-age" not in client.get("/static/missing.js?v=1").headers.get("cache-control", "")


# These show something that is not there otherwise, so a tap may bring it.
SHOWN_BY_A_TAP = {".thumb:hover .thumb-overlay", ".thumb:hover .options-btn-mini", ".media-view:hover .face-box",
                  ".face-box:hover", ".face-box:hover .face-label"}


def test_only_a_mouse_lights_up_what_it_is_over():
    """A phone takes the last thing that was tapped for the one under the mouse,
    also when Back brings the page again: two pages looked chosen then."""
    style = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    style = re.sub(r"/\*.*?\*/", "", style, flags=re.S)
    without_mouse_rules = re.sub(r"@media \(hover: hover\) \{(?:[^{}]*\{[^{}]*\})*\s*\}", "", style)
    names = {part.strip() for rule in re.findall(r"([^{};]*:hover[^{;]*)\{", without_mouse_rules) for part in rule.split(",")}
    assert {name for name in names if ":hover" in name} == SHOWN_BY_A_TAP


def test_the_menu_of_a_stack_can_fill_the_width_of_a_phone():
    """A menu is fixed to the screen there, but not inside of something that
    is moved by a transform."""
    css = (ROOT / "static/style.css").read_text(encoding="utf-8")
    rule = re.search(r"^\.stack-strip\s*\{([^}]*)\}", css, re.M).group(1)
    assert not re.search(r"\b(transform|translate|filter)\s*:", rule)


def test_only_a_panel_beside_the_photo_takes_room_from_the_bar():
    """On a phone the details come up from below."""
    css = (ROOT / "static/style.css").read_text(encoding="utf-8")
    rules = re.findall(r"([^{}]+)\{[^{}]*right:\s*var\(--info-width\)", css)
    assert rules and all(":not(.mobile)" in rule for rule in rules)


def scripts_of(template):
    """The text of every script of SortaPix that a page has, by name."""
    text = template.read_text(encoding="utf-8")
    found = {}
    for number, (attributes, code) in enumerate(re.findall(r"<script([^>]*)>(.*?)</script>", text, re.S)):
        address = re.search(r'src="/(static/[^"?]+\.js)', attributes)
        if not address:
            found[f"{template.name} {number}"] = textwrap.dedent(code.strip("\n"))
        else:
            found[address.group(1)] = (ROOT / address.group(1)).read_text(encoding="utf-8")
    return found


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda path: path.name)
def test_no_two_scripts_of_a_page_use_the_same_name(template):
    """Then the browser would not run the second script at all."""
    scripts = scripts_of(template)
    if "{% extends" in template.read_text(encoding="utf-8"):
        scripts |= scripts_of(ROOT / "templates/base.html")
    owner = {}
    for name, code in scripts.items():
        for word in set(re.findall(r"^(?:async )?(?:function|const|let|class) (\w+)", code, re.M)):
            assert owner.setdefault(word, name) == name, f"{word} is in {owner[word]} and in {name}"
