"""In-memory description-search index.

The current model's vectors are held as one float16 array and compared with a
query in a single multiplication. At 100,000 photos with 768-wide vectors that
is about 150 MB and tens of milliseconds, so no vector database is needed.
"""
import threading
import time

import numpy as np

from database import db

# Wrapping a query as "a photo of ..." scores matches much higher than the
# bare phrase does.
QUERY_TEMPLATE = "a photo of {query}."
# Keep results scoring at least this fraction of the best remaining match
# (relative, because absolute scores are not comparable across queries). The
# default is no floor: correct matches can score only a few percent of the
# best match, so any useful floor would drop right answers. Results are
# bounded by RESULT_CAP instead.
RELATIVE_FLOOR = 0.0
RESULT_CAP = 200
# While a back-fill or scan writes embeddings, reload the matrix at most this
# often; a model change or an empty index reloads at once.
RELOAD_INTERVAL_SEC = 30
# Rows converted to float32 at a time when scoring, so a search never copies
# the whole float16 matrix (about 300 MB at 100,000 photos).
CHUNK_ROWS = 8192


class SemanticIndex:
    def __init__(self, loader=db.load_embedding_matrix, generation=db.embedding_generation,
                 clock=time.monotonic):
        self._loader = loader
        self._generation = generation
        self._clock = clock
        self._lock = threading.Lock()
        self._model = None
        self._loaded_generation = None
        self._loaded_at = None
        self._ids = None
        self._matrix = None

    def _refresh(self, model):
        generation = self._generation()
        if model == self._model:
            if generation == self._loaded_generation:
                return
            empty = self._ids is None or not len(self._ids)
            if not empty and self._clock() - self._loaded_at < RELOAD_INTERVAL_SEC:
                return
        ids, _secs, matrix = self._loader(model)
        self._model, self._loaded_generation = model, generation
        self._loaded_at = self._clock()
        self._ids, self._matrix = ids, matrix

    @staticmethod
    def _cosines(matrix, query_vector):
        query = np.asarray(query_vector, dtype=np.float32)
        cosines = np.empty(len(matrix), dtype=np.float32)
        for start in range(0, len(matrix), CHUNK_ROWS):
            chunk = matrix[start:start + CHUNK_ROWS]
            cosines[start:start + len(chunk)] = chunk.astype(np.float32) @ query
        return cosines

    @staticmethod
    def _best_per_media(ids, cosines):
        media, inverse = np.unique(ids, return_inverse=True)
        best = np.full(len(media), -np.inf, dtype=np.float32)
        np.maximum.at(best, inverse, cosines)
        return media, best

    def search(self, model, query_vector, probability, exclude_ids=(),
               cap=RESULT_CAP, relative_floor=RELATIVE_FLOOR):
        """Media ids, best match first.

        probability maps an array of cosine similarities to match
        probabilities. A video's score is its best frame.
        """
        with self._lock:
            self._refresh(model)
            ids, matrix = self._ids, self._matrix
        if matrix is None or not len(ids):
            return []

        cosines = self._cosines(matrix, query_vector)
        media, best = self._best_per_media(ids, cosines)

        keep = ~np.isin(media, np.array(sorted(exclude_ids), dtype=np.int64))
        if not keep.any():
            return []
        scores = np.asarray(probability(best), dtype=np.float32)
        keep &= scores >= scores[keep].max() * relative_floor

        chosen, chosen_scores = media[keep], scores[keep]
        order = np.argsort(-chosen_scores, kind="stable")[:cap]
        return [int(chosen[i]) for i in order]

    def similar(self, model, query_matrix, exclude_ids=(), cap=RESULT_CAP):
        """Media ids that look most like the query, best first.

        query_matrix holds one or more query frames. A media's score is its
        best frame against the best query frame. No floor.
        """
        with self._lock:
            self._refresh(model)
            ids, matrix = self._ids, self._matrix
        if matrix is None or not len(ids):
            return []
        cosines = np.full(len(matrix), -np.inf, dtype=np.float32)
        for query in np.asarray(query_matrix, dtype=np.float32):
            cosines = np.maximum(cosines, self._cosines(matrix, query))
        media, best = self._best_per_media(ids, cosines)
        keep = ~np.isin(media, np.array(sorted(exclude_ids), dtype=np.int64))
        chosen, scores = media[keep], best[keep]
        order = np.argsort(-scores, kind="stable")[:cap]
        return [int(chosen[i]) for i in order]


index = SemanticIndex()
