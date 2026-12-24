"""The identity registry is shared between request handlers and analysis
threads, so every operation on it has to be atomic.

These tests use their own IdentityRegistry instances. They must never touch the
module-level default, because the session-scoped categorize fixture populates it
and later tests assert on its contents.
"""
import threading

import numpy as np
import pytest

from analyzer.identities import IdentityRegistry


@pytest.fixture
def registry():
    return IdentityRegistry()


def unit(index):
    vector = np.zeros(512, dtype=np.float32)
    vector[index % 512] = 1.0
    return vector


def test_add_then_best_match_finds_it(registry):
    registry.add("Alice", unit(0))
    label, score = registry.best_match(unit(0), 0.35)
    assert label == "Alice"
    assert score == pytest.approx(1.0)


def test_best_match_returns_the_highest_scorer_not_the_first(registry):
    decoy = np.zeros(512, dtype=np.float32)
    decoy[0] = 0.5
    decoy[1] = 0.866
    registry.add("Decoy Listed First", decoy)
    registry.add("Correct Person", unit(0))

    assert registry.best_match(unit(0), 0.35)[0] == "Correct Person"


def test_best_match_rejects_everything_below_the_threshold(registry):
    registry.add("Known", unit(0))
    label, score = registry.best_match(unit(1), 0.35)
    assert label is None
    assert score <= 0.35


def test_best_match_passes_over_excluded_labels(registry):
    close = unit(0) + 0.5 * unit(1)
    registry.add("Alice", unit(0))
    registry.add("Bob", close)

    assert registry.best_match(unit(0), 0.35, exclude={"Alice"})[0] == "Bob"
    assert registry.best_match(unit(0), 0.35, exclude={"Alice", "Bob"}) == (None, -1.0)


def test_best_match_on_an_empty_registry(registry):
    label, score = registry.best_match(unit(0), 0.35)
    assert label is None
    assert score == pytest.approx(-1.0)


def test_best_match_with_a_zero_vector(registry):
    registry.add("Known", unit(0))
    label, score = registry.best_match(np.zeros(512, dtype=np.float32), 0.35)
    assert label is None
    assert score == pytest.approx(-1.0)


def test_zero_norm_stored_embeddings_are_skipped_not_nan(registry):
    registry.add("Broken", np.zeros(512, dtype=np.float32))
    registry.add("Good", unit(0))
    assert registry.best_match(unit(0), 0.35)[0] == "Good"


def test_rename_moves_the_embeddings_and_drops_the_old_label(registry):
    registry.add("Person 21", unit(0))
    registry.rename("Person 21", "Bob")

    assert "Person 21" not in registry.labels()
    assert registry.best_match(unit(0), 0.35)[0] == "Bob"


def test_rename_merges_into_an_existing_label(registry):
    registry.add("Bob", unit(0))
    registry.add("Person 21", unit(1))
    registry.rename("Person 21", "Bob")

    assert registry.labels() == {"Bob"}
    assert len(registry.snapshot()["Bob"]) == 2


def test_rename_of_an_unknown_label_is_a_no_op(registry):
    registry.add("Bob", unit(0))
    registry.rename("Nobody", "Someone")
    assert registry.labels() == {"Bob"}


def test_replace_overwrites_rather_than_appending(registry):
    registry.add("Person 5", unit(0))
    registry.replace("Person 5", [unit(1)])
    assert len(registry.snapshot()["Person 5"]) == 1


def test_snapshot_does_not_expose_the_live_state(registry):
    registry.add("Alice", unit(0))
    snapshot = registry.snapshot()
    snapshot["Injected"] = []
    snapshot["Alice"].append(unit(1))

    assert registry.labels() == {"Alice"}
    assert len(registry.snapshot()["Alice"]) == 1


def test_matching_while_another_thread_adds_does_not_raise(registry):
    """The exact failure this class exists to prevent: mutation during
    iteration. Without the lock this raises RuntimeError."""
    for i in range(50):
        registry.add(f"Person {i}", unit(i))

    errors = []
    stop = threading.Event()

    def matcher():
        try:
            while not stop.is_set():
                registry.best_match(unit(3), 0.35)
        except Exception as exc:      # noqa: BLE001 - the test is about this
            errors.append(exc)

    def mutator():
        try:
            for i in range(2000):
                registry.add(f"Added {i}", unit(i))
        except Exception as exc:      # noqa: BLE001
            errors.append(exc)

    reader = threading.Thread(target=matcher)
    writer = threading.Thread(target=mutator)
    reader.start()
    writer.start()
    writer.join(timeout=30)
    assert not writer.is_alive(), "writer thread did not finish within 30s"
    stop.set()
    reader.join(timeout=30)
    assert not reader.is_alive(), "reader thread did not finish within 30s"

    assert not errors, f"concurrent access raised: {errors!r}"
