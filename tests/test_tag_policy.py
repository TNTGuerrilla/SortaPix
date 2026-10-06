"""Display and search rules for scored tags.

Every threshold lives in utils.tag_policy so the database and API never
hard-code one. These tests pin those rules.
"""
import json

import pytest

from utils import tag_policy


@pytest.fixture
def overrides(tmp_path, monkeypatch):
    """Point the policy at a scratch override file and clear its cache."""
    path = tmp_path / "tag_thresholds.json"
    monkeypatch.setattr(tag_policy, "OVERRIDES_PATH", str(path))
    tag_policy.reload_overrides()
    yield path
    tag_policy.reload_overrides()


def write(path, data):
    path.write_text(json.dumps(data))
    tag_policy.reload_overrides()


def test_default_thresholds_differ_by_kind(overrides):
    assert tag_policy.display_threshold("cat", "object") == 0.5
    assert tag_policy.display_threshold("kitchen", "scene") == 0.2


def test_override_raises_one_tag_only(overrides):
    write(overrides, {"hamster": 0.7})
    assert tag_policy.display_threshold("hamster") == 0.7
    assert tag_policy.display_threshold("cat") == 0.5


def test_missing_override_file_means_defaults(overrides):
    assert tag_policy.display_threshold("hamster") == 0.5


def test_malformed_override_file_is_ignored(overrides):
    overrides.write_text("{not json")
    tag_policy.reload_overrides()
    assert tag_policy.display_threshold("hamster") == 0.5


def test_user_tags_always_show_and_rejected_never_show(overrides):
    assert tag_policy.is_displayed("cat", 0.01, "user")
    assert not tag_policy.is_displayed("cat", 0.99, "rejected")


def test_legacy_rows_without_confidence_show(overrides):
    assert tag_policy.is_displayed("cat", None, "ai")


def test_ai_rows_show_at_or_above_their_threshold(overrides):
    write(overrides, {"hamster": 0.7})
    assert tag_policy.is_displayed("cat", 0.5, "ai")
    assert not tag_policy.is_displayed("cat", 0.49, "ai")
    assert not tag_policy.is_displayed("hamster", 0.69, "ai")
    assert tag_policy.is_displayed("kitchen", 0.2, "ai", kind="scene")


def test_search_scores_rank_user_above_any_ai_and_drop_rejected():
    assert tag_policy.search_score(0.3, "user") == tag_policy.USER_SCORE
    assert tag_policy.search_score(0.99, "ai") < tag_policy.USER_SCORE
    assert tag_policy.search_score(0.9, "rejected") is None
    assert tag_policy.search_score(None, "ai") == tag_policy.LEGACY_SCORE
    assert tag_policy.search_score(0.42, "ai") == 0.42


@pytest.mark.parametrize("raw, expected", [
    ("  pet   hamster ", "pet hamster"),
    ("RV", "RV"),
    ("", None),
    ("   ", None),
    (None, None),
    (42, None),
    ("x" * 65, None),
    ("red, white", None),
    ("Smith, John", None),
    ("a,b", None),
    ("\x00\x00", None),
    ("cat​", "cat"),
    ("‮evil", "evil"),
])
def test_normalize_user_tag(raw, expected):
    assert tag_policy.normalize_user_tag(raw) == expected


def test_override_out_of_range_or_non_numeric_values_are_ignored(overrides):
    write(overrides, {"nan": float("nan"), "inf": float("inf"), "neg": -1,
                       "high": 1.5, "flag": True, "ok": 0.7})
    assert tag_policy.display_threshold("nan") == 0.5
    assert tag_policy.display_threshold("inf") == 0.5
    assert tag_policy.display_threshold("neg") == 0.5
    assert tag_policy.display_threshold("high") == 0.5
    assert tag_policy.display_threshold("flag") == 0.5
    assert tag_policy.display_threshold("ok") == 0.7


def test_override_file_as_a_directory_is_ignored(overrides):
    overrides.mkdir()
    tag_policy.reload_overrides()
    assert tag_policy.display_threshold("hamster") == 0.5


def test_deeply_nested_override_file_is_ignored(overrides):
    nested = "[" * 100000 + "]" * 100000
    overrides.write_text(nested)
    tag_policy.reload_overrides()
    assert tag_policy.display_threshold("hamster") == 0.5


def test_shipped_override_file_is_valid_and_strict():
    """The real file must parse, and every entry must be stricter than default."""
    with open("data/tag_thresholds.json", "r") as f:
        data = json.load(f)
    assert data, "shipped overrides are empty"
    for tag, threshold in data.items():
        assert isinstance(tag, str) and tag
        assert 0.5 < float(threshold) <= 1.0, tag
