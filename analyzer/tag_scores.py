"""Reduce detector output to one confidence per label.

Kept separate from categorize.py, which loads models on import, so it can be
tested on its own.
"""


def collect_detections(results, into=None):
    """Highest confidence per label across every box, with "person" left out.

    Pass the same `into` dict for several results (for example, one per video
    frame) to keep the best score seen across all of them.
    """
    scores = {} if into is None else into
    for result in results:
        for box in result.boxes:
            label = result.names[int(box.cls)]
            if label == "person":
                continue
            confidence = float(box.conf)
            if confidence > scores.get(label, 0.0):
                scores[label] = confidence
    return scores
