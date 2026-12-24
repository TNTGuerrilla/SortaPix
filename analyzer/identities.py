"""The shared face identity registry.

Request handlers mutate this while analysis threads read it, so the state is
private to the class and every operation takes the lock. Exposing a bare dict is
what allowed a mutation during iteration.
"""
import re
import threading

import numpy as np

# Labels given to people nobody has named yet, such as "Person 4".
UNNAMED_LABEL_PATTERN = re.compile(r"^Person (\d+)$")


class IdentityRegistry:
    def __init__(self):
        self._lock = threading.RLock()
        self._entries = {}

    def clear(self):
        with self._lock:
            self._entries.clear()

    def add(self, label, embedding):
        """Record one more reference embedding for a label."""
        with self._lock:
            self._entries.setdefault(label, []).append(embedding)

    def extend(self, label, embeddings):
        """Record several reference embeddings for a label."""
        with self._lock:
            self._entries.setdefault(label, []).extend(embeddings)

    def replace(self, label, embeddings):
        """Set a label's embeddings, discarding anything already stored."""
        with self._lock:
            self._entries[label] = list(embeddings)

    def remove(self, label):
        """Forget a label, so that no new face is matched to it."""
        with self._lock:
            self._entries.pop(label, None)

    def rename(self, old_label, new_label):
        """Move every embedding from one label to another.

        Merges when the destination already exists, which is what happens when a
        user renames an auto-generated identity to someone already known.
        """
        with self._lock:
            embeddings = self._entries.pop(old_label, None)
            if embeddings:
                self._entries.setdefault(new_label, []).extend(embeddings)

    def best_match(self, embedding, threshold, exclude=()):
        """Highest-scoring label above threshold, as (label, score), passing
        over any label in exclude.

        Returns (None, -1.0) when there is nothing to compare against, and
        (None, best_score) when the nearest identity was below threshold, so a
        caller can log how close it came.
        """
        query_norm = np.linalg.norm(embedding)
        if query_norm == 0:
            return None, -1.0

        best_label = None
        best_score = -1.0

        with self._lock:
            for label, embeddings in self._entries.items():
                if label in exclude:
                    continue
                for known in embeddings:
                    known_norm = np.linalg.norm(known)
                    if known_norm == 0:
                        continue
                    score = float(np.dot(embedding, known) / (query_norm * known_norm))
                    if score > best_score:
                        best_score = score
                        if score > threshold:
                            best_label = label

        return best_label, best_score

    def labels(self):
        with self._lock:
            return set(self._entries)

    def count(self):
        with self._lock:
            return len(self._entries)

    def snapshot(self):
        """A copy, so callers cannot mutate the registry by accident."""
        with self._lock:
            return {label: list(values) for label, values in self._entries.items()}


# The instance the application uses. Tests should construct their own.
registry = IdentityRegistry()
