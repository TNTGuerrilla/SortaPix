"""Photos by where they were taken: in a part of the map, and by town."""
import json
import re

import pytest

from database import db, stack_store

PARIS, LYON, OCEAN = (48.8584, 2.2945), (45.7600, 4.8400), (0.0, -30.0)
DAY = 86400


@pytest.fixture
def client(photo_library):
    from fastapi.testclient import TestClient

    import backend.api as api
    return TestClient(api.app)


@pytest.fixture
def take(photo_library):
    """Takes a photo at a place, so many days after the first."""
    def take(name, place, day=0):
        found = {"objects": {}, "timestamp": 1.7e9 + day * DAY}
        if place:
            found["gps"] = {"latitude": place[0], "longitude": place[1]}
        return db.insert_metadata(photo_library.write(name), found)
    return take


def ids(groups):
    return [tile["id"] for group in groups for tile in group["tiles"]]


def area(client, south, west, north, east, **more):
    return client.get("/api/area", params={"south": south, "west": west, "north": north, "east": east, **more})


def test_an_area_has_the_photos_taken_in_it(client, take):
    paris, lyon, nowhere = take("a.jpg", PARIS), take("b.jpg", LYON, 1), take("c.jpg", None)
    assert ids(area(client, 48, 2, 49, 3).json()) == [paris]
    assert ids(area(client, -90, -180, 90, 180).json()) == [lyon, paris]  # the newest first
    assert ids(area(client, 0, 0, 1, 1).json()) == []


def test_an_area_is_by_day_and_comes_in_parts(client, take):
    photos = [take(f"{day}.jpg", PARIS, day) for day in range(5)]
    first = area(client, 48, 2, 49, 3, limit=2).json()
    assert [len(group["tiles"]) for group in first] == [1, 1]
    rest = area(client, 48, 2, 49, 3, limit=9, offset=2).json()
    assert ids(first) + ids(rest) == photos[::-1]


def test_a_stack_is_one_tile_in_an_area(client, take):
    photos = [take("a.jpg", PARIS), take("b.jpg", PARIS), take("c.jpg", LYON)]
    stack_store.stack_together(photos)
    [group] = area(client, 48, 2, 49, 3).json()
    [tile] = group["tiles"]
    assert [tile["id"], *(one["id"] for one in tile["stack"])] == photos[:2]


@pytest.mark.parametrize("wrong", [{"south": "x"}, {"offset": -1}, {"limit": 0}, {"limit": 100000}, {"offset": 2 ** 70}])
def test_an_area_that_makes_no_sense_is_refused(client, wrong):
    assert area(client, **{"south": 0, "west": 0, "north": 1, "east": 1, **wrong}).status_code == 422


def cards(page):
    return [(int(number), name, int(count)) for number, name, count in re.findall(
        r'href="/places/(\d+)".*?class="place-name">([^<]*)<.*?class="place-count">([\d,]+) ', page, re.S)]


def test_every_town_with_photos_has_a_card(client, take):
    [take(f"p{i}.jpg", PARIS) for i in range(3)]
    take("l.jpg", LYON), take("o.jpg", OCEAN), take("n.jpg", None)
    found = cards(client.get("/places").text)
    assert [(name, count) for _, name, count in found] == [("Paris", 3), ("Lyon", 1), ("Somewhere else", 1)]
    assert found[-1][0] == 0


def test_the_card_shows_the_newest_photo(client, take):
    take("old.jpg", PARIS)
    newest = take("new.jpg", PARIS, 3)
    assert f'/image_thumb?id={newest}"' in client.get("/places").text


def test_a_town_has_its_photos(client, take):
    paris = [take(f"p{day}.jpg", PARIS, day) for day in range(3)]
    ocean = take("o.jpg", OCEAN)
    number = cards(client.get("/places").text)[0][0]
    page = client.get(f"/places/{number}").text
    assert "<h1" in page and "Paris" in page and "Île-de-France, France" in page
    assert [int(found) for found in re.findall(r'class="thumb" data-id="(\d+)"', page)] == paris[::-1]
    assert ids(client.get("/search_lazy", params={"place": number, "offset": 1}).json()) == paris[1::-1]
    assert ids(client.get("/search_lazy", params={"place": 0}).json()) == [ocean]


@pytest.mark.parametrize("number", ["1", "999999999999999999999999"])
def test_a_number_that_is_no_town_leads_to_the_list(client, number):
    answer = client.get(f"/places/{number}", follow_redirects=False)
    assert (answer.status_code, answer.headers["location"]) == (303, "/places")


def test_without_locations_the_page_says_so(client, take):
    take("n.jpg", None)
    assert "location" in client.get("/places").text and not cards(client.get("/places").text)


def test_albums_shows_the_first_places(client, take, monkeypatch):
    import backend.api as api
    take("p1.jpg", PARIS), take("p2.jpg", PARIS), take("l.jpg", LYON)
    assert [name for _, name, _ in cards(client.get("/albums").text)] == ["Paris", "Lyon"]
    monkeypatch.setattr(api, "PLACES_ON_ALBUMS", 1)
    page = client.get("/albums").text
    assert [name for _, name, _ in cards(page)] == ["Paris"] and 'href="/places"' in page


def test_the_places_page_names_who_made_the_list(client, take):
    take("p.jpg", PARIS)
    assert 'href="https://www.geonames.org/"' in client.get("/places").text


@pytest.mark.parametrize("sent, kept", [("40", 40), ("10", 10), ("100", 100), ("5", 70), ("101", 70), ("", 70)])
def test_the_strength_of_the_heat_is_a_setting(client, monkeypatch, sent, kept):
    import backend.api as api
    saved = {}
    monkeypatch.setattr(api, "settings", {})
    monkeypatch.setattr(api, "save_settings", saved.update)
    client.post("/settings", data={"map_heat": sent}, follow_redirects=False)
    monkeypatch.setattr(api, "settings", saved)
    assert re.search(r'id="heat"[^>]*value="(\d+)"', client.get("/map").text)[1] == str(kept)
    assert re.search(r'id="map_heat"[^>]*value="(\d+)"', client.get("/settings").text)[1] == str(kept)


def test_the_menu_of_an_album_works_with_any_name(client):
    """The name is inside a script inside an attribute."""
    from test_tile_markup import parse

    name = """Anna's "best" <b> \\\\ trip"""
    db.create_album(name)
    actions = [attrs["onclick"] for tag, attrs in parse(client.get("/albums").text).elements
               if tag == "button" and "Album" in attrs.get("onclick", "")]
    assert len(actions) == 4
    for action in actions:
        text = re.search(r'\((?:\d+, )?(".*")\)$', action)
        assert text and json.loads(text[1]) == name, action


def test_no_page_has_an_emoji():
    from pathlib import Path

    for page in (Path(__file__).parent.parent / "templates").glob("*.html"):
        assert not re.search("[\u2600-\u27bf\U0001f000-\U0001faff]", page.read_text(encoding="utf-8")), page.name


@pytest.mark.parametrize("address", ["/places", "/places/0", "/albums"])
def test_places_belong_to_albums_in_the_menu(client, address):
    from test_tile_markup import parse

    here = [attrs["href"] for tag, attrs in parse(client.get(address).text).elements if attrs.get("aria-current") == "page"]
    assert here and set(here) == {"/albums"}


@pytest.mark.parametrize("west, east", [(179, 181), (-181, -179), (539, 541), (-200, 200)])
def test_an_area_can_go_across_the_date_line(client, take, west, east):
    fiji = [take("a.jpg", (-16.8, 179.95)), take("b.jpg", (-16.8, -179.95), 1)]
    take("c.jpg", (-16.8, 170.0) if east - west < 100 else None)
    assert ids(area(client, -20, west, -10, east).json()) == fiji[::-1]
