"""Which town a place is in, by a list that comes with SortaPix, so that no
other computer learns where a photo was taken."""
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

import numpy as np

FILE = Path(__file__).with_name("towns.npz")
FARTHEST_KM = 100
KM_PER_DEGREE = 111.2
# The list has one point for each town, and a large city reaches far from its
# point. This is how many live on a square kilometer, and how much of the reach
# that follows from it counts. With all of it, a city would swallow the towns
# around it.
PEOPLE_PER_KM2 = 2500
REACH = 0.5


class Town(NamedTuple):
    id: int  # its number at GeoNames
    name: str
    region: str
    country: str

    @property
    def where(self):
        return ", ".join(part for part in (self.region, self.country) if part and part != self.name)


class _Towns:
    def __init__(self):
        with np.load(FILE) as data:
            self.id, self.area = data["id"], data["area"]
            self.lat, self.lng = data["lat"].astype(np.float64), data["lng"].astype(np.float64)  # by latitude
            self.reach = REACH * np.sqrt(data["people"] / PEOPLE_PER_KM2 / np.pi)
            self.names = data["names"].tobytes().decode("utf-8").split("\n")
            self.areas = [area.split("\t") for area in data["areas"].tobytes().decode("utf-8").split("\n")]
        self.at = {int(number): i for i, number in enumerate(self.id)}

    def town(self, i):
        return Town(int(self.id[i]), self.names[i], *self.areas[self.area[i]])


@lru_cache(maxsize=1)
def _towns():
    return _Towns()


def town(number):
    """The town with this number, or None."""
    towns = _towns()
    i = towns.at.get(number)
    return None if i is None else towns.town(i)


def town_at(lat, lng):
    """The town that a place is in or near, or None far from any."""
    # A hundred meters make no difference, and many photos are taken in one place.
    return _town_at(round(lat, 3), round(lng, 3))


@lru_cache(maxsize=100_000)
def _town_at(lat, lng):
    towns = _towns()
    near = FARTHEST_KM / KM_PER_DEGREE
    first, last = np.searchsorted(towns.lat, (lat - near, lat + near))
    if first == last:
        return None
    a, b = np.radians(towns.lat[first:last]), np.radians(lat)
    across = np.radians(towns.lng[first:last] - lng)
    half = np.sin((a - b) / 2) ** 2 + np.cos(a) * np.cos(b) * np.sin(across / 2) ** 2
    km = 12742 * np.arcsin(np.sqrt(half))
    i = int(np.argmin(np.where(km <= FARTHEST_KM, km - towns.reach[first:last], np.inf)))
    return towns.town(first + i) if km[i] <= FARTHEST_KM else None
