"""Confidence rules for object and scene tags.

The database stores every detection at or above STORE_FLOOR. Whether a tag is
shown, and how strongly it ranks in search, is decided here so no threshold is
hard-coded in the database or API layers.
"""
import json
import math
import unicodedata

# Below this a detection is not worth a row. The detector itself runs at 0.1.
STORE_FLOOR = 0.15

# Scenes are stored from STORE_FLOOR, same as objects. Places365 spreads its
# softmax over 365 classes, so scene scores rarely reach the object display
# threshold, hence the lower display bar here.
DISPLAY_THRESHOLDS = {"object": 0.5, "scene": 0.2}

# Rows written before confidences were stored. They were shown before, so they
# stay shown, and they rank mid-table until the photo is re-analyzed.
LEGACY_SCORE = 0.5

# A tag the user added or confirmed outranks anything the model is unsure of.
USER_SCORE = 2.0

MAX_USER_TAG_LENGTH = 64

# Unicode general categories stripped from user tags: control, format
# (includes zero-width and bidi-override characters), surrogate, private use,
# and unassigned.
_DISALLOWED_CATEGORIES = {"Cc", "Cf", "Cs", "Co", "Cn"}

# Per-tag display thresholds for classes that produce confident false positives.
# The tags stay in the vocabulary and stay searchable; they just need stronger
# evidence before the sidebar presents them as fact. The shipped ones are for
# photos tagged before the switch to yolov8s-oiv7; newer confidences are scaled
# to each tag's threshold when they are stored (see analyzer/tag_scores.py).
OVERRIDES_PATH = "data/tag_thresholds.json"

_overrides = None


def _valid_override(value):
    """A threshold must be a real number in [0, 1]. bool is a subclass of int,
    so it is excluded explicitly rather than accepted as 0.0 or 1.0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value) and 0.0 <= value <= 1.0


def _load_overrides():
    global _overrides
    if _overrides is None:
        try:
            with open(OVERRIDES_PATH, "r") as f:
                raw = json.load(f)
            # Assigned only once complete, because other threads may be asking.
            loaded = {}
            for tag, value in raw.items():
                if _valid_override(value):
                    loaded[str(tag)] = float(value)
                else:
                    print(f"[TAGS WARN] Ignoring invalid threshold for {tag!r} in {OVERRIDES_PATH}: {value!r}")
            _overrides = loaded
        except FileNotFoundError:
            _overrides = {}
        except (OSError, RecursionError, ValueError, TypeError, AttributeError) as exc:
            print(f"[TAGS WARN] Ignoring {OVERRIDES_PATH}: {exc}")
            _overrides = {}
    return _overrides


def reload_overrides():
    """Forget the cached override file, so the next lookup reads it again."""
    global _overrides
    _overrides = None


def display_threshold(tag, kind="object"):
    override = _load_overrides().get(tag)
    if override is not None:
        return override
    return DISPLAY_THRESHOLDS[kind]


def is_displayed(tag, confidence, source, kind="object"):
    if source == "user":
        return True
    if source == "rejected":
        return False
    if confidence is None:
        return True
    return confidence >= display_threshold(tag, kind)


def search_score(confidence, source):
    """Ranking weight for one matching row, or None to exclude it."""
    if source == "user":
        return USER_SCORE
    if source == "rejected":
        return None
    if confidence is None:
        return LEGACY_SCORE
    return confidence


def normalize_user_tag(text):
    """Collapse whitespace and trim. Case is kept, since "RV" is a real tag.

    A comma is rejected outright: it is the separator search and View Similar
    use to split a multi-tag query, so a tag containing one could never be
    searched for or matched. Control, zero-width, and bidi-override characters
    are stripped as well, since they render as empty or misleading chips.
    """
    if not isinstance(text, str):
        return None
    if "," in text:
        return None
    stripped = "".join(ch for ch in text if unicodedata.category(ch) not in _DISALLOWED_CATEGORIES)
    cleaned = " ".join(stripped.split())
    if not cleaned or len(cleaned) > MAX_USER_TAG_LENGTH:
        return None
    return cleaned
