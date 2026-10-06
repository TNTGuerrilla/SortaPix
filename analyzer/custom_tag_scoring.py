"""Custom tag scoring math: no database, no model.

A tag scores each media item twice, against its phrase and against its boxed
examples. The two are on different scales, so each is standardized against the
library (a z-score) and the higher one counts.
"""
import math

import numpy as np

MIN_STD = 1e-6
CHUNK_ROWS = 8192


def best_per_media(ids, matrix, vectors):
    """Best cosine per media item against any of `vectors`.

    `ids` and `matrix` are in load_embedding_matrix's format (one row per
    photo or video frame); a video counts by its best frame.
    """
    vectors = np.atleast_2d(np.asarray(vectors, dtype=np.float32))
    if matrix is None or not len(ids) or not len(vectors):
        return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.float32)
    best_rows = np.empty(len(ids), dtype=np.float32)
    for start in range(0, len(ids), CHUNK_ROWS):
        chunk = np.asarray(matrix[start:start + CHUNK_ROWS], dtype=np.float32)
        best_rows[start:start + len(chunk)] = (chunk @ vectors.T).max(axis=1)
    media, inverse = np.unique(ids, return_inverse=True)
    best = np.full(len(media), -np.inf, dtype=np.float32)
    np.maximum.at(best, inverse, best_rows)
    return media, best


def fit(values):
    values = np.asarray(values, dtype=np.float64)
    if not len(values):
        return 0.0, 1.0
    return float(values.mean()), float(max(values.std(), MIN_STD))


def standardize(values, mean, std):
    return (np.asarray(values, dtype=np.float32) - mean) / max(std, MIN_STD)


def combine(text_z, example_z):
    if example_z is None:
        return np.asarray(text_z, dtype=np.float32)
    if text_z is None:
        return np.asarray(example_z, dtype=np.float32)
    return np.maximum(text_z, example_z)


def logit(p):
    return math.log(p / (1.0 - p))


MIN_DISPLAY_THRESHOLD = 1e-6
MAX_DISPLAY_THRESHOLD = 1 - 1e-6


def to_confidence(z, line, display_threshold):
    """Scored-tag confidence, placed so a score exactly on the line equals the
    tag's display threshold: at the line it shows, below it it becomes a
    suggestion, and further below it is not stored.

    display_threshold is clamped away from 0.0 and 1.0: a config override at
    either edge would otherwise send logit() to a domain error or a division
    by zero.
    """
    clamped = min(max(display_threshold, MIN_DISPLAY_THRESHOLD), MAX_DISPLAY_THRESHOLD)
    shifted = np.asarray(z, dtype=np.float64) - line + logit(clamped)
    return 1.0 / (1.0 + np.exp(-shifted))
