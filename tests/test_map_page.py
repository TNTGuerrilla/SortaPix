"""The Map page: it brings its own scripts, and names who made the map."""
import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from test_tile_markup import parse

ROOT = Path(__file__).resolve().parent.parent
PAGE = (ROOT / "templates/map.html").read_text(encoding="utf-8")
GROUND = (ROOT / "static/ground.js").read_text(encoding="utf-8")
SCRIPT = (ROOT / "static/photo-map.js").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
MAP_PARTS = ("maplibre-gl", "leaflet-maplibre-gl", "leaflet-heat")


def loaded_files():
    """The address of every script and style the Map page itself loads."""
    return [(attrs.get("src") or attrs.get("href")).split("?v=")[0] for tag, attrs in parse(PAGE).elements
            if (tag == "script" and "src" in attrs) or (tag == "link" and attrs.get("rel") == "stylesheet")]


def test_every_script_and_style_comes_from_sortapix():
    assert loaded_files()
    for address in loaded_files():
        assert address.startswith("/static/"), address
        assert (ROOT / address.lstrip("/")).is_file(), address


def test_the_map_is_asked_only_of_openfreemap():
    asked = {urlsplit(address).netloc for address in re.findall(r"(?<!href=\")https?://[^\s'\"`<>]+", PAGE + GROUND + SCRIPT)}
    assert asked == {"tiles.openfreemap.org"}


@pytest.mark.parametrize("name", MAP_PARTS)
def test_the_map_scripts_load_as_plain_scripts(name):
    """leaflet.heat 1.x and MapLibre 6 are modules, which a plain script tag
    cannot load."""
    assert f"/static/{name}.js" in loaded_files()
    script = (ROOT / f"static/{name}.js").read_text(encoding="utf-8")
    assert not re.search(r"^\s*(import\s*[\w{*'\"]|export\s*[{*]|export\s+(default|const|class|function)\b)",
                         script, re.M)


@pytest.mark.parametrize("name", MAP_PARTS)
def test_the_map_scripts_come_with_their_license(name):
    assert f"`static/{name}.js`" in README
    license_file = f"static/licenses/{name}.txt"
    assert license_file in README
    assert "Copyright" in (ROOT / license_file).read_text(encoding="utf-8")


@pytest.mark.parametrize("source", ["https://openfreemap.org", "https://www.openmaptiles.org/",
                                    "https://www.openstreetmap.org/copyright"])
def test_the_page_names_who_made_the_map(source):
    assert f'href="{source}"' in GROUND


def test_the_map_follows_both_themes():
    assert "https://tiles.openfreemap.org/styles/" in GROUND
    assert "'dark'" in GROUND and "'positron'" in GROUND


def test_there_are_no_pins():
    assert not [address for address in loaded_files() if "cluster" in address.lower()]
    assert not list((ROOT / "static").glob("*luster*")) and "markercluster" not in README
    assert "L.marker" not in SCRIPT


def test_the_page_has_what_its_script_looks_for():
    frame = (ROOT / "templates/base.html").read_text(encoding="utf-8")
    ids = {attrs.get("id") for page in (PAGE, frame) for _, attrs in parse(page).elements}
    assert set(re.findall(r'getElementById\("([\w-]+)"\)', SCRIPT)) <= ids


def test_the_map_has_a_way_back_that_works_without_a_script():
    back = [attrs for tag, attrs in parse(PAGE).elements if attrs.get("id") == "map-back"]
    assert [(attrs["href"], attrs["aria-label"]) for attrs in back] == [("/", "Back")]


def test_a_new_photo_is_only_put_first_in_the_gallery():
    """Not on the map or in a place, where it may not belong."""
    script = (ROOT / "static/options.js").read_text(encoding="utf-8")
    arrives = script[script.index('data.type === "new_media"'):]
    assert arrives.index('location.pathname !== "/"') < arrives.index("prepend")


def test_the_page_can_say_that_the_map_is_missing():
    notes = [attrs for _, attrs in parse(PAGE).elements if attrs.get("id") == "map-note"]
    assert len(notes) == 1
    assert "hidden" in notes[0] and notes[0]["role"] == "status"
