"""The detector vocabulary is generated, and the generated file is what ships.

tools/build_vocabulary.py derives data/clip_vocabulary.json from Open Images'
class list. These tests keep the committed file and the script in step, and pin
the rules the vocabulary must follow.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SHIPPED = REPO / "data" / "clip_vocabulary.json"
LABELS = REPO / "data" / "detector_labels.json"
OPEN_AREA_WORDS = {"sky", "clouds", "grass", "water", "snow", "sand", "rock"}


@pytest.fixture(scope="module")
def shipped():
    with open(SHIPPED, "r") as f:
        return json.load(f)


def test_shipped_file_is_exactly_what_the_script_builds(tmp_path, shipped):
    out, labels = tmp_path / "vocab.json", tmp_path / "labels.json"
    subprocess.run([sys.executable, str(REPO / "tools" / "build_vocabulary.py"), "--out", str(out),
                    "--labels", str(labels)],
                   check=True, cwd=REPO)
    with open(out, "r") as f:
        assert json.load(f) == shipped
    assert labels.read_text(encoding="utf-8") == LABELS.read_text(encoding="utf-8")


def test_every_detector_label_is_a_tag_and_none_is_a_person(shipped):
    labels = json.loads(LABELS.read_text(encoding="utf-8"))
    assert set(labels.values()) <= set(shipped)
    assert not {"Person", "Man", "Woman", "Boy", "Girl", "Human face"} & set(labels)


def test_open_area_words_are_gone(shipped):
    """Box detectors almost never find open regions; Places365 covers scenes."""
    assert not OPEN_AREA_WORDS & set(shipped)


def test_discrete_sky_objects_stay(shipped):
    assert {"sun", "moon", "rainbow", "fireworks"} <= set(shipped)


def test_terms_that_fixed_real_misses_are_present(shipped):
    assert {"tractor", "farm equipment", "bottle", "cup", "santa claus"} <= set(shipped)


def test_no_people_duplicates_or_commas(shipped):
    assert "person" not in shipped, "the app appends person itself"
    assert len(shipped) == len(set(shipped))
    # Search splits queries on commas, so a comma would make a tag unsearchable.
    assert not [term for term in shipped if "," in term]
    assert all(isinstance(term, str) and term.strip() == term and term for term in shipped)


def test_sorted_for_readable_diffs(shipped):
    assert shipped == sorted(shipped, key=str.lower)


def test_every_threshold_override_names_a_real_term(shipped):
    with open(REPO / "data" / "tag_thresholds.json", "r") as f:
        overrides = json.load(f)
    assert set(overrides) <= set(shipped)
