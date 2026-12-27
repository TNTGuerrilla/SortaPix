"""Gallery tile markup: user text (file, album, and person names) must stay
data in HTML attributes and inline scripts, never become markup or code."""
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

import jinja2

ROOT = Path(__file__).resolve().parent.parent
NASTY = "O'Brien \"Jr\" </div><script>alert(1)</script> & co"


def env():
    # Starlette's Jinja2Templates uses autoescape=True, as here.
    made = jinja2.Environment(loader=jinja2.FileSystemLoader(str(ROOT / "templates")), autoescape=True)
    made.globals["files_version"] = lambda: "1"
    return made


class Collect(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = []
        self.scripts = []
        self._in_script = False

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))
        self._in_script = tag == "script"

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_script = False

    def handle_data(self, data):
        if self._in_script:
            self.scripts.append(data)


def parse(html):
    parser = Collect()
    parser.feed(html)
    return parser


def tile_options(html):
    """The options object each tile passes to openMedia, parsed as JSON."""
    found = []
    for tag, attrs in parse(html).elements:
        if tag == "div" and "thumb" in (attrs.get("class") or "").split():
            match = re.fullmatch(r"openMedia\((\d+), (true|false), (.*)\)", attrs["onclick"], re.S)
            assert match, attrs["onclick"]
            found.append(json.loads(match.group(3)))
    return found


def tile(name, stack=()):
    return {"id": 7, "name": name, "video": False, "stack": list(stack)}


def request():
    return SimpleNamespace(path="/x", query_params={})


def test_thumb_options_survive_quotes_and_markup():
    template = env().from_string('{% from "_thumb.html" import thumb %}'
                                 '{{ thumb(named, {"album": name}) }}{{ thumb(plain) }}')
    named = tile(NASTY, [{"id": 8, "name": NASTY, "video": False}])
    html = template.render(name=NASTY, named=named, plain=tile("c.jpg"))
    assert "<script>" not in html
    [first, _second] = [attrs for tag, attrs in parse(html).elements if "data-id" in attrs]
    assert first["data-id"] == "7" and first["data-name"] == NASTY
    assert json.loads(first["data-stack"]) == named["stack"]
    assert tile_options(html) == [{"album": NASTY}, {}]


def test_results_page_album_name_is_data():
    html = env().get_template("results.html").render(
        request=request(),
        grouped_results=[{"date": NASTY, "tiles": [tile("a.jpg")], "is_album": True}])
    assert tile_options(html) == [{"album": NASTY}]


def test_results_page_non_album_group_passes_an_empty_album():
    html = env().get_template("results.html").render(
        request=request(),
        grouped_results=[{"date": "2020-01-01", "tiles": [tile("a.jpg")], "is_album": False}])
    assert tile_options(html) == [{"album": ""}]


def test_profile_page_person_name_is_data():
    html = env().get_template("profile.html").render(
        request=request(), person_name=NASTY,
        grouped_results=[{"date": "2020-01-01", "tiles": [tile("a.jpg")]}])
    assert tile_options(html) == [{"person": NASTY}]
    page = parse(html)
    handlers = [attrs["onclick"] for tag, attrs in page.elements
                if tag == "button" and attrs.get("onclick", "").startswith(("renamePerson(", "openMergeModal("))]
    calls = [re.fullmatch(r"(\w+)\((.*)\)", h, re.S).groups() for h in handlers]
    assert [(fn, json.loads(arg)) for fn, arg in calls] == [("renamePerson", NASTY), ("openMergeModal", NASTY)]
    script = next(s for s in page.scripts if "currentPerson" in s)
    literal = re.search(r"const currentPerson = (.*);", script).group(1)
    assert json.loads(literal) == NASTY


def test_lazy_and_live_tiles_build_handlers_without_markup():
    """The lazy-loaded tiles (base.html) and the live upload tiles
    (options.js) must not put a path into an inline handler via innerHTML:
    encodeURIComponent leaves the quote a file name can hold."""
    for name in ("templates/base.html", "static/options.js"):
        source = (ROOT / name).read_text(encoding="utf-8")
        assert not re.search(r'on\w+="[^"]*\$\{', source), name
        assert "addToAlbum('${" not in source, name
    options = (ROOT / "static/options.js").read_text(encoding="utf-8")
    assert "action: () => action(media, tile)" in options


def test_viewer_face_rename_is_not_shadowed():
    """options.js loads after modal.js and defines renamePerson for the
    profile page, so the viewer's face rename needs its own name."""
    modal = (ROOT / "static/modal.js").read_text(encoding="utf-8")
    assert "function renamePerson" not in modal
    assert "function correctFaceName(" in modal and "correctFaceName(label, box)" in modal


def test_stack_strip_moves_off_a_videos_controls():
    modal = (ROOT / "static/modal.js").read_text(encoding="utf-8")
    css = (ROOT / "static/style.css").read_text(encoding="utf-8")
    assert "renderStackStrip(mediaContainer, media)" in modal
    assert '(shown.video ? " over-video" : "")' in (ROOT / "static/stack.js").read_text(encoding="utf-8")
    rule = re.search(r"\.stack-strip\.over-video\s*\{([^}]*)\}", css)
    assert rule and "bottom: auto" in rule.group(1) and "top:" in rule.group(1)


def test_select_button_watches_every_gallery_group():
    """The lazy loader can add the first .gallery after page load, so the
    Select button's observer watches the whole .gallery-container."""
    select = (ROOT / "static/select.js").read_text(encoding="utf-8")
    assert "document.querySelector('.gallery-container')" in select
    assert "observer.observe(container, { childList: true, subtree: true })" in select
