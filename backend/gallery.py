"""Gallery pages as the lazy loader's group format, with stacks folded.
Each view is one SQL select yielding Media_ID, Modified, Score;
stack_store folds it and pages it by tile."""
import json
import math
from datetime import datetime

from backend import places
from database import stack_store

HOME_VIEW = "SELECT ID AS Media_ID, Modified, 0.0 AS Score FROM Media"
PERSON_VIEW = """
    SELECT DISTINCT Media.ID AS Media_ID, Media.Modified AS Modified, 0.0 AS Score
    FROM Media
    JOIN MediaXREFPerson X ON Media.ID = X.Media_ID_FKey
    JOIN Person ON Person.ID = X.Person_ID_FKey
    WHERE Person.Description = ?
"""
ALBUM_VIEW = """
    SELECT DISTINCT Media.ID AS Media_ID, Media.Modified AS Modified, 0.0 AS Score
    FROM AlbumXREFMedia A JOIN Media ON Media.ID = A.Media_ID_FKey
    WHERE A.Album_ID_FKey = ?
"""
AREA_VIEW = """
    SELECT Media.ID AS Media_ID, Media.Modified AS Modified, 0.0 AS Score
    FROM Media JOIN GPS ON Media.ID = GPS.Media_ID_FKey
    WHERE GPS.Latitude BETWEEN ? AND ?
      AND (GPS.Longitude BETWEEN ?3 AND ?4 OR GPS.Longitude + 360 BETWEEN ?3 AND ?4)
"""
CHOSEN_VIEW = """
    SELECT ID AS Media_ID, Modified, 0.0 AS Score FROM Media WHERE ID IN (SELECT value FROM json_each(?))
"""


def day_label(modified):
    try:
        return datetime.fromtimestamp(modified).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError, TypeError):
        return "Unknown"


def group_tiles(tiles, label, **extra):
    """Consecutive tiles with the same label share a group. `label` is a
    string, or a function of a tile."""
    groups = []
    for tile in tiles:
        name = label(tile) if callable(label) else label
        if not groups or groups[-1]["date"] != name:
            groups.append({"date": name, "tiles": [], **extra})
        groups[-1]["tiles"].append(tile)
    return groups


def _by_day(tile):
    return day_label(tile["modified"])


def home_groups(limit, offset):
    return group_tiles(stack_store.fold_page(HOME_VIEW, [], "gallery", limit, offset), _by_day)


def person_groups(name, limit, offset):
    tiles = stack_store.fold_page(PERSON_VIEW, [name], "gallery", limit, offset)
    return group_tiles(tiles, _by_day, person_name=name)


def album_groups(album_id, album_name):
    tiles = stack_store.fold_page(ALBUM_VIEW, [album_id], "gallery")
    # An empty album still shows its heading.
    return group_tiles(tiles, album_name, is_album=True) or [
        {"date": album_name, "tiles": [], "is_album": True}]


def area_groups(south, west, north, east, limit, offset):
    """What was taken in a part of the map, which can go across the date line."""
    turns = 360 * math.floor((west + 180) / 360)
    return group_tiles(stack_store.fold_page(AREA_VIEW, [south, north, west - turns, east - turns], "gallery", limit, offset), _by_day)


def place_groups(town_id, limit, offset):
    ids = json.dumps(places.photos_in(town_id))
    return group_tiles(stack_store.fold_page(CHOSEN_VIEW, [ids], "gallery", limit, offset), _by_day)


def nearby_groups(ids):
    return group_tiles(stack_store.fold_ids(ids), "Nearby")
