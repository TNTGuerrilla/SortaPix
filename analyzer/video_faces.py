"""Group the faces of one video by person, before anyone is named.

A video shows the same person many times, often small, blurred or turned away.
Naming each face on its own makes a new person out of every bad view. Grouping
first lets the clearest view stand for all of them.
"""
from dataclasses import dataclass

import numpy as np

from analyzer.faces import Face

# Smaller faces in a video are ignored. Two people in one frame are never the
# same person, so frames show how often strangers match by mistake: 14% of
# pairs under 50 px and 7% from 50 to 80 px, but 0.8% from 80 px up.
MIN_FACE_PX = 80
# A stranger must be seen in this many sampled frames to become a person, or
# in the only one when a clip is too short to have more.
MIN_FRAMES = 2
# Average similarity at which two groups are joined. It can be lower than
# MATCH_THRESHOLD because it is an average over every pair of faces, within
# one video, that never joins two faces from the same frame.
GROUP_THRESHOLD = 0.35
# How many faces to collect before grouping them and keeping only the
# clearest crop of each group, so memory does not grow with the video.
GROUP_EVERY = 500

# Beyond this size a larger face is not a clearer one: SFace works at 112 px.
FULL_DETAIL_PX = 150
# Distance of the nose from the middle of the eyes, in eye distances, beyond
# which a face is turned away.
TURNED_AWAY = 0.35


def face_size(face):
    """The shorter side of a face's box, in pixels."""
    x1, y1, x2, y2 = face.box
    return min(x2 - x1, y2 - y1)


def _is_turned_away(face):
    right_eye, left_eye, nose = face.row[4:10].reshape(3, 2)
    across = left_eye - right_eye
    offset = np.dot(nose - (right_eye + left_eye) / 2, across)
    return abs(offset) > TURNED_AWAY * np.dot(across, across)


def _clarity(face):
    clarity = face.score * min(face_size(face), FULL_DETAIL_PX)
    return clarity / 2 if _is_turned_away(face) else clarity


@dataclass
class Sighting:
    face: Face
    embedding: np.ndarray
    crop: np.ndarray
    clarity: float


@dataclass
class FaceGroup:
    best: Sighting
    seconds: set  # the sampled frames it was seen in
    total: np.ndarray  # sum of the embeddings; one face per frame

    def absorb(self, other):
        self.best = max(self.best, other.best, key=lambda sighting: sighting.clarity)
        self.seconds |= other.seconds
        self.total = self.total + other.total


class VideoFaces:
    def __init__(self, group_every=GROUP_EVERY):
        self._groups = []
        self._group_every = group_every
        self._ungrouped = 0

    def __len__(self):
        return len(self._groups)

    def add(self, second, face, embedding, crop):
        """Record a face seen in the frame sampled at this second."""
        # Copied, because a slice would keep its whole frame in memory.
        sighting = Sighting(face, embedding, crop.copy(), _clarity(face))
        self._groups.append(FaceGroup(sighting, {second}, embedding))
        self._ungrouped += 1
        if self._ungrouped >= self._group_every:
            self._join()

    def groups(self):
        """One FaceGroup per person, the most often seen first."""
        self._join()
        return sorted(self._groups, key=lambda group: len(group.seconds), reverse=True)

    def _join(self):
        """Join the two most similar groups until none are similar enough."""
        self._ungrouped = 0
        groups = self._groups
        if len(groups) < 2:
            return
        # The dot product of two groups' mean embeddings is the average
        # similarity over every pair of their faces.
        means = np.array([group.total / len(group.seconds) for group in groups])
        columns = {second: i for i, second in enumerate(set().union(*(g.seconds for g in groups)))}
        present = np.zeros((len(groups), len(columns)), dtype=np.float32)
        for row, group in enumerate(groups):
            present[row, [columns[second] for second in group.seconds]] = 1

        similarity = means @ means.T
        # Includes the diagonal, since every group shares its own frames.
        similarity[present @ present.T > 0] = -np.inf
        while True:
            a, b = np.unravel_index(similarity.argmax(), similarity.shape)
            if similarity[a, b] <= GROUP_THRESHOLD:
                break
            groups[a].absorb(groups[b])
            groups[b] = None
            present[a] += present[b]
            present[b] = 0
            means[a] = groups[a].total / len(groups[a].seconds)
            means[b] = 0  # similar to nothing from now on
            row = means @ means[a]
            row[present @ present[a] > 0] = -np.inf
            similarity[a] = similarity[:, a] = row
            similarity[b] = similarity[:, b] = -np.inf
        self._groups = [group for group in groups if group is not None]
