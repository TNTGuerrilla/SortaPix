"""Pure custom-tag math with synthetic vectors."""
import numpy as np
import pytest

from analyzer import custom_tag_scoring as s


def unit(*values):
    v = np.array(values, dtype=np.float32)
    return v / np.linalg.norm(v)


def test_best_per_media_takes_the_best_frame_and_the_best_vector():
    ids = np.array([1, 1, 2], np.int64)
    matrix = np.stack([unit(1, 0), unit(0, 1), unit(1, 1)]).astype(np.float16)
    media, best = s.best_per_media(ids, matrix, np.stack([unit(0, 1), unit(1, 0)]))
    assert media.tolist() == [1, 2]
    assert best.tolist() == pytest.approx([1.0, 0.7071], abs=1e-3)


def test_best_per_media_accepts_one_vector_and_empty_input():
    media, best = s.best_per_media(np.array([3], np.int64), unit(1, 0)[None].astype(np.float16), unit(1, 0))
    assert media.tolist() == [3] and best.tolist() == pytest.approx([1.0], abs=1e-3)
    empty_media, empty_best = s.best_per_media(np.zeros(0, np.int64), None, unit(1, 0))
    assert empty_media.tolist() == [] and empty_best.tolist() == []


def test_fit_and_standardize():
    mean, std = s.fit([1.0, 2.0, 3.0])
    assert mean == pytest.approx(2.0) and std == pytest.approx(0.8165, abs=1e-3)
    assert s.standardize([2.0, 2.8165], mean, std).tolist() == pytest.approx([0.0, 1.0], abs=1e-3)


def test_fit_never_returns_a_zero_std():
    mean, std = s.fit([0.5, 0.5])
    assert std == s.MIN_STD
    assert s.fit([]) == (0.0, 1.0)


def test_combine_takes_the_higher_source():
    assert s.combine(np.array([1.0, -1.0]), np.array([0.0, 2.0])).tolist() == [1.0, 2.0]
    assert s.combine(np.array([1.0]), None).tolist() == [1.0]
    assert s.combine(None, np.array([2.0])).tolist() == [2.0]


def test_line_lands_exactly_on_the_display_threshold():
    conf = s.to_confidence(np.array([1.5, 2.5, 0.5]), line=1.5, display_threshold=0.7)
    assert conf[0] == pytest.approx(0.7, abs=1e-6)
    assert conf[1] > 0.7 > conf[2]


def test_to_confidence_clamps_a_display_threshold_of_zero_or_one():
    z = np.array([0.5, 1.5, 2.5])
    low = s.to_confidence(z, line=1.5, display_threshold=0.0)
    high = s.to_confidence(z, line=1.5, display_threshold=1.0)
    assert np.all(np.isfinite(low)) and np.all(np.isfinite(high))
    assert low[0] < low[1] < low[2]
    assert high[0] < high[1] < high[2]
