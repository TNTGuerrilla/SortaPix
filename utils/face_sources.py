"""Which photo a saved face came from, in a small file beside it.

`picture` is where the crop was cut from, and `embedding` where the numbers
that recognize the person came from, which can be two photos once a user has
chosen another picture. Photos are named by their fingerprint, which stays
right when they move or the library is started again.
"""
import json
import os

import utils.image

KEYS = ("picture", "embedding")


def _beside(crop_path):
    return os.path.splitext(crop_path)[0] + ".source"


def _read(path):
    try:
        with open(path, encoding="utf-8") as file:
            stored = json.load(file)
        return {key: bytes.fromhex(stored[key]) for key in KEYS if key in stored}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError) as e:
        print(f"[FACE WARN] Could not read {path}: {e}")
        return {}


def _save(path, sources):
    try:
        if not sources:
            if os.path.exists(path):
                os.remove(path)
            return
        partial = f"{path}.{os.getpid()}.tmp"
        with open(partial, "w", encoding="utf-8") as file:
            json.dump({key: value.hex() for key, value in sources.items()}, file)
        os.replace(partial, path)
    except OSError as e:
        print(f"[FACE WARN] Could not write {path}: {e}")


def read(crop_path):
    """The fingerprints that are known, by key."""
    return _read(_beside(crop_path))


def write(crop_path, picture=None, embedding=None):
    """Note where a saved face came from. What is not given stays as it was."""
    given = {key: value for key, value in (("picture", picture), ("embedding", embedding)) if value is not None}
    if given:
        _save(_beside(crop_path), {**read(crop_path), **given})


def drop(crop_path, key):
    """Forget one source, because what came from it is gone."""
    sources = read(crop_path)
    if sources.pop(key, None) is not None:
        _save(_beside(crop_path), sources)


def move(crop_path, new_crop_path, key):
    """Let one source follow a picture or embedding that became another
    person's. Theirs is replaced, even by one that is unknown."""
    value = read(crop_path).get(key)
    drop(crop_path, key)
    drop(new_crop_path, key)
    write(new_crop_path, **{key: value})


def _all():
    for folder, _folders, files in os.walk(utils.image.PEOPLE_DIR):
        for name in files:
            if name.endswith(".source"):
                yield os.path.join(folder, name)


def replace(old, new):
    """Follow a photo whose content has changed."""
    for path in list(_all()):
        sources = _read(path)
        if old in sources.values():
            _save(path, {key: new if value == old else value for key, value in sources.items()})


def erase(fingerprints):
    """Delete every face that came from these photos. A crop goes together
    with its embedding, or one would be made from the other again. Returns
    how many went."""
    erased = 0
    for path in list(_all()):
        if fingerprints.isdisjoint(_read(path).values()):
            continue
        stem = os.path.splitext(path)[0]
        # The source last, so that a crash leaves nothing unnoticed.
        for ending in (".jpg", ".npy", ".source"):
            if os.path.exists(stem + ending):
                os.remove(stem + ending)
        erased += 1
        for folder in (os.path.dirname(path), os.path.dirname(os.path.dirname(path))):
            if os.path.abspath(folder) != os.path.abspath(utils.image.PEOPLE_DIR):
                try:
                    os.rmdir(folder)
                except OSError:
                    break  # other faces are in it
            else:
                break
    return erased
