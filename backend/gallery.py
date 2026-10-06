"""Gallery pages as the lazy loader's group format, with stacks folded.
Each view is one SQL select yielding Media_ID, Path, Modified,
Score; stack_store folds it and pages it by tile."""
from datetime import datetime

from database import stack_store

HOME_VIEW = "SELECT ID AS Media_ID, Path, Modified, 0.0 AS Score FROM Media"
PERSON_VIEW = """
    SELECT DISTINCT Media.ID AS Media_ID, Media.Path AS Path, Media.Modified AS Modified, 0.0 AS Score
    FROM Media
    JOIN MediaXREFPerson X ON Media.ID = X.Media_ID_FKey
    JOIN Person ON Person.ID = X.Person_ID_FKey
    WHERE Person.Description = ?
"""
ALBUM_VIEW = """
    SELECT DISTINCT Media.ID AS Media_ID, Media.Path AS Path, Media.Modified AS Modified, 0.0 AS Score
    FROM AlbumXREFMedia A JOIN Media ON Media.ID = A.Media_ID_FKey
    WHERE A.Album_ID_FKey = ?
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
        path = tile["path"].replace("\\", "/")
        if groups and groups[-1]["date"] == name:
            group = groups[-1]
        else:
            group = {"date": name, "paths": [], "stacks": {}, **extra}
            groups.append(group)
        group["paths"].append(path)
        if tile["stack"]:
            group["stacks"][path] = [p.replace("\\", "/") for p in tile["stack"]]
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
        {"date": album_name, "paths": [], "stacks": {}, "is_album": True}]


def nearby_groups(paths):
    return group_tiles(stack_store.fold_paths(paths), "Nearby")
