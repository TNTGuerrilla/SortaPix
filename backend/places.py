"""Photos by the town they were taken in."""
from backend import towns
from database import db

ELSEWHERE = 0  # the number for photos that are far from any town


def _photos_by_town():
    """The photos in view that have a location, the newest first."""
    found = {}
    for photo in db.get_all_gps_locations():
        town = towns.town_at(photo["lat"], photo["lng"])
        found.setdefault(town.id if town else ELSEWHERE, []).append(photo)
    return found


def name_of(town_id):
    """The name of a place and what it is a part of, or None."""
    if town_id == ELSEWHERE:
        return "Somewhere else", "Far from any town"
    town = towns.town(town_id)
    return None if town is None else (town.name, town.where)


def everywhere():
    """Every town with photos, the ones with the most first."""
    found = []
    for town_id, photos in _photos_by_town().items():
        name, where = name_of(town_id)
        found.append({"id": town_id, "name": name, "where": where, "count": len(photos), "cover": photos[0]})
    return sorted(found, key=lambda place: (place["id"] == ELSEWHERE, -place["count"], place["name"]))


def photos_in(town_id):
    return [photo["id"] for photo in _photos_by_town().get(town_id, [])]
