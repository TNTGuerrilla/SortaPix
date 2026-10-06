"""Ranking over synthetic vectors, so no model is needed."""
import numpy as np

from analyzer.semantic_index import SemanticIndex


def unit(*values):
    v = np.array(values, dtype=np.float32)
    return v / np.linalg.norm(v)


class FakeStore:
    def __init__(self, rows):
        self.rows = rows  # list of (media_id, frame_sec, vector)
        self.generation = 0
        self.loads = 0

    def load(self, model):
        self.loads += 1
        if not self.rows:
            return np.zeros(0, np.int64), np.zeros(0, np.float32), None
        ids = np.array([r[0] for r in self.rows], np.int64)
        secs = np.array([r[1] for r in self.rows], np.float32)
        return ids, secs, np.stack([r[2] for r in self.rows]).astype(np.float16)

    def index(self):
        return SemanticIndex(loader=self.load, generation=lambda: self.generation)


def identity(cosines):
    """Treat the cosine itself as the probability, to keep the tests readable."""
    return np.asarray(cosines, np.float32)


def test_ranks_by_similarity():
    store = FakeStore([(1, 0, unit(1, 0)), (2, 0, unit(1, 1)), (3, 0, unit(0, 1))])
    assert store.index().search("m", unit(1, 0), identity, relative_floor=0.0) == [1, 2, 3]


def test_video_scores_by_its_best_frame():
    store = FakeStore([(1, 0, unit(0, 1)), (1, 5, unit(1, 0)), (2, 0, unit(1, 1))])
    assert store.index().search("m", unit(1, 0), identity, relative_floor=0.0) == [1, 2]


def test_excluded_media_never_appear():
    store = FakeStore([(1, 0, unit(1, 0)), (2, 0, unit(1, 1))])
    assert store.index().search("m", unit(1, 0), identity, exclude_ids={1}, relative_floor=0.0) == [2]


def test_relative_floor_is_measured_from_the_best_remaining_match():
    store = FakeStore([(1, 0, unit(1, 0)), (2, 0, unit(0.2, 1)), (3, 0, unit(0, 1))])
    # cosines with (1, 0): 1.0, about 0.196, 0.0
    assert store.index().search("m", unit(1, 0), identity, relative_floor=0.5) == [1]
    assert store.index().search("m", unit(1, 0), identity, relative_floor=0.1) == [1, 2]


def test_cap_limits_results():
    store = FakeStore([(i, 0, unit(1, i / 100)) for i in range(1, 11)])
    assert len(store.index().search("m", unit(1, 0), identity, cap=3, relative_floor=0.0)) == 3


def test_empty_index_returns_nothing():
    assert FakeStore([]).index().search("m", unit(1, 0), identity) == []


def test_reloads_only_when_the_generation_changes():
    from analyzer.semantic_index import RELOAD_INTERVAL_SEC

    store = FakeStore([(1, 0, unit(1, 0))])
    clock = FakeClock()
    index = SemanticIndex(loader=store.load, generation=lambda: store.generation, clock=clock)
    index.search("m", unit(1, 0), identity)
    clock.now += RELOAD_INTERVAL_SEC
    index.search("m", unit(1, 0), identity)
    assert store.loads == 1
    store.rows.append((2, 0, unit(1, 1)))
    store.generation += 1
    assert index.search("m", unit(1, 0), identity, relative_floor=0.0) == [1, 2]
    assert store.loads == 2


def test_default_keeps_weak_matches_with_no_relative_floor():
    """No floor: a correct match can score only a few percent of its query's
    best match, so any floor would hide real results."""
    from analyzer import semantic_index

    assert semantic_index.RELATIVE_FLOOR == 0.0
    store = FakeStore([(1, 0, unit(1, 0)), (2, 0, unit(0.03, 1))])
    assert store.index().search("m", unit(1, 0), identity) == [1, 2]


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_generation_reloads_are_throttled():
    """During a back-fill every write bumps the generation; reloading the whole
    matrix on each page request would cost seconds per page on a slow PC."""
    from analyzer.semantic_index import RELOAD_INTERVAL_SEC

    store = FakeStore([(1, 0, unit(1, 0))])
    clock = FakeClock()
    index = SemanticIndex(loader=store.load, generation=lambda: store.generation, clock=clock)
    index.search("m", unit(1, 0), identity)
    store.rows.append((2, 0, unit(1, 1)))
    store.generation += 1
    clock.now += RELOAD_INTERVAL_SEC - 1
    assert index.search("m", unit(1, 0), identity, relative_floor=0.0) == [1]
    assert store.loads == 1
    clock.now += 1
    assert index.search("m", unit(1, 0), identity, relative_floor=0.0) == [1, 2]
    assert store.loads == 2


def test_a_model_change_or_an_empty_index_reloads_at_once():
    store = FakeStore([])
    clock = FakeClock()
    index = SemanticIndex(loader=store.load, generation=lambda: store.generation, clock=clock)
    assert index.search("m", unit(1, 0), identity) == []
    store.rows.append((1, 0, unit(1, 0)))
    store.generation += 1
    assert index.search("m", unit(1, 0), identity) == [1]  # was empty
    store.rows.append((2, 0, unit(1, 1)))
    assert index.search("other", unit(1, 0), identity, relative_floor=0.0) == [1, 2]  # new model
    assert store.loads == 3


def test_similar_ranks_by_best_frame_pair_and_excludes():
    ids = np.array([1, 2, 2, 3], dtype=np.int64)
    secs = np.zeros(4, dtype=np.float32)
    matrix = np.stack([unit(1, 0, 0), unit(0, 1, 0), unit(0.9, 0.1, 0), unit(0, 0, 1)]).astype(np.float16)
    index = SemanticIndex(loader=lambda model: (ids, secs, matrix), generation=lambda: 0)
    query = np.stack([unit(1, 0, 0)])
    assert index.similar("m", query, exclude_ids={1}) == [2, 3]


def test_scores_are_computed_in_chunks(monkeypatch):
    from analyzer import semantic_index

    monkeypatch.setattr(semantic_index, "CHUNK_ROWS", 2)
    rows = [(i, 0, unit(1, i / 3)) for i in range(1, 8)]
    assert FakeStore(rows).index().search("m", unit(1, 0), identity, relative_floor=0.0) == list(range(1, 8))
    rows = [(i, 0, unit(i / 3, 1)) for i in range(1, 8)]
    assert FakeStore(rows).index().search("m", unit(1, 0), identity, relative_floor=0.0) == list(range(7, 0, -1))
