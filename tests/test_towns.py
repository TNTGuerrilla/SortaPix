"""Which town a photo was taken in, looked up on this computer."""
import re
from pathlib import Path

import numpy as np
import pytest

from backend import towns

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("lat, lng, name, region, country", [
    (48.8584, 2.2945, "Paris", "Île-de-France", "France"),          # the Eiffel Tower
    (48.8049, 2.1204, "Versailles", "Île-de-France", "France"),     # a town next to a large city
    (37.7694, -122.4862, "San Francisco", "California", "United States"),
    (52.4042, 13.0385, "Potsdam", "Brandenburg", "Germany"),
    (-33.8568, 151.2153, "Sydney", "New South Wales", "Australia"),
    (46.0207, 7.7491, "Zermatt", "Valais", "Switzerland"),
])
def test_a_place_is_in_its_town(lat, lng, name, region, country):
    town = towns.town_at(lat, lng)
    assert (town.name, town.region, town.country) == (name, region, country)
    assert towns.town(town.id) == town


@pytest.mark.parametrize("lat, lng", [(0.0, -30.0), (-80.0, 0.0), (90.0, 0.0), (-90.0, 180.0)])
def test_the_middle_of_nowhere_is_in_no_town(lat, lng):
    assert towns.town_at(lat, lng) is None


def test_a_town_is_found_across_the_date_line():
    """Both sides of 180 degrees are the same place."""
    near = towns.town_at(-16.78, 179.99), towns.town_at(-16.78, -179.99)
    assert near[0] is not None and near[0] == near[1]


def test_an_unknown_number_is_no_town():
    assert towns.town(-1) is None
    assert towns.town(2 ** 70) is None


def test_towns_with_the_same_name_can_be_told_apart():
    paris, texas = towns.town_at(48.8584, 2.2945), towns.town_at(33.6609, -95.5555)
    assert paris.name == texas.name == "Paris"
    assert paris.id != texas.id and paris.where != texas.where
    assert texas.where == "Texas, United States"


def test_the_list_of_towns_comes_with_its_license():
    assert "`backend/towns.npz`" in README and "`static/licenses/geonames.txt`" in README
    text = (ROOT / "static/licenses/geonames.txt").read_text(encoding="utf-8")
    assert "Creative Commons Attribution 4.0" in text and "geonames.org" in text


def test_nothing_is_asked_of_the_internet():
    source = (ROOT / "backend/towns.py").read_text(encoding="utf-8")
    assert not re.search(r"requests|urllib|http", source)


def test_looking_only_at_the_towns_around_finds_the_same_town():
    known, random = towns._towns(), np.random.default_rng(1)
    some = random.integers(len(known.id), size=300)
    places = [(known.lat[i] + north, known.lng[i] + east) for i, (north, east) in zip(some, random.uniform(-1, 1, (300, 2)))]
    places += list(zip(random.uniform(-90, 90, 100), random.uniform(-180, 180, 100)))
    places += [(89.9, 10.0), (-89.9, 0.0), (78.22, 15.65), (-16.78, 180.0), (-16.78, -180.0), (65.0, -179.999)]
    for lat, lng in places:
        lat, lng = round(min(90, max(-90, lat)), 3), round(lng, 3)
        a, b = np.radians(known.lat), np.radians(lat)
        half = np.sin((a - b) / 2) ** 2 + np.cos(a) * np.cos(b) * np.sin(np.radians(known.lng - lng) / 2) ** 2
        km = 12742 * np.arcsin(np.sqrt(half))
        best = int(np.argmin(np.where(km <= towns.FARTHEST_KM, km - known.reach, np.inf)))
        found = towns.town_at(lat, lng)
        assert (found and found.id) == (int(known.id[best]) if km[best] <= towns.FARTHEST_KM else None), (lat, lng)
