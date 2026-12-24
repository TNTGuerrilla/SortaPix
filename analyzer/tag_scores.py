"""Reduce detector output to one confidence per tag.

Kept separate from categorize.py, which loads models on import, so it can be
tested on its own.
"""
from utils import tag_policy

# Detections at or above this are right more often than the previous
# detector's were at 0.5. A tag exactly here gets its display threshold.
DETECTOR_LINE = 0.15


def to_confidence(tag, detected):
    """The detector's own confidence on the scale the rest of the app uses,
    where a tag is shown from its display threshold up."""
    threshold = tag_policy.display_threshold(tag)
    if detected < DETECTOR_LINE:
        return threshold * detected / DETECTOR_LINE
    return threshold + (1 - threshold) * (detected - DETECTOR_LINE) / (1 - DETECTOR_LINE)


def collect_detections(results, labels, into=None):
    """Highest confidence per tag across every box. labels maps the detector's
    class names to tags, and classes that are not in it are left out.

    Pass the same `into` dict for several results (for example, one per video
    frame) to keep the best score seen across all of them.
    """
    scores = {} if into is None else into
    for result in results:
        for box in result.boxes:
            tag = labels.get(result.names[int(box.cls)])
            if tag is not None:
                merge_scores(scores, {tag: to_confidence(tag, float(box.conf))})
    return scores


def merge_scores(into, scores):
    """Keep the higher confidence of each tag."""
    for tag, confidence in scores.items():
        if confidence > into.get(tag, 0.0):
            into[tag] = confidence
