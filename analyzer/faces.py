"""Face detection and recognition with OpenCV Zoo's YuNet detector and SFace
recognizer, run through OpenCV's own FaceDetectorYN and FaceRecognizerSF.

YuNet looks at the photo shrunk to a 640 px long side, and its boxes and
landmarks are scaled back to full size. SFace aligns each face on YuNet's five
landmarks in the full-size photo and returns 128 values, normalised here so
cosine similarity is a dot product.
"""
import threading
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from utils.download import download_if_missing

MODEL_DIR = Path("face_models")
_ZOO = "https://github.com/opencv/opencv_zoo/raw"
# Pinned to the commits that added each file and checked against its SHA-256,
# so a changed upstream file cannot silently change the models.
DETECTOR_FILE = MODEL_DIR / "face_detection_yunet_2023mar.onnx"
DETECTOR_URL = (f"{_ZOO}/f12e12798e8314f7c074a6656816c048dcc95b7a/models/"
                "face_detection_yunet/face_detection_yunet_2023mar.onnx")
DETECTOR_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
RECOGNIZER_FILE = MODEL_DIR / "face_recognition_sface_2021dec.onnx"
RECOGNIZER_URL = (f"{_ZOO}/ba91a3b91d00d76e86540d4013f944bd6b514e39/models/"
                  "face_recognition_sface/face_recognition_sface_2021dec.onnx")
RECOGNIZER_SHA256 = "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"

EMBEDDING_DIM = 128
DETECT_LONG_SIDE = 640
# On an image about 32 px or less on its short side, YuNet returns garbage
# boxes with a score of 1.0, so narrower images are padded to this.
MIN_DETECT_SIDE = 64
# YuNet's own default of 0.9 missed about a quarter of the faces in a
# hand-labelled set of 159; 0.75 found 92% of them at 97% precision.
FACE_CONFIDENCE = 0.75
# When the user has said where a face is, a weaker detection is still taken.
BOXED_FACE_CONFIDENCE = 0.5
# Cosine similarity floor for calling two faces the same person. OpenCV
# documents 0.363 for SFace. On the hand-labelled set, 0.40 kept 93% of
# same-person pairs and wrongly matched 2 of 9,496 different-person pairs,
# against 96% and 5 at 0.363. A missed match only creates a new person to
# merge; a false one files a stranger under someone already known.
MATCH_THRESHOLD = 0.40
# Faces smaller than this are mostly interpolation once SFace resizes them to
# 112x112, and the embedding is not trustworthy.
MIN_RECOVERABLE_CROP_PX = 50
# Two boxes are the same face when most of the smaller one lies inside the
# larger and their areas are within 4x of each other.
SAME_FACE_OVERLAP = 0.5
MAX_AREA_RATIO = 4


@dataclass
class Face:
    box: np.ndarray  # x1, y1, x2, y2 as ints, in full-image pixels
    score: float
    # YuNet's 15 values (box, five landmarks, score) in full-image pixels,
    # which SFace aligns the face from.
    row: np.ndarray


class FaceModels:
    def __init__(self, detector_file, recognizer_file):
        self._detector = cv2.FaceDetectorYN.create(
            str(detector_file), "", (320, 320),
            score_threshold=BOXED_FACE_CONFIDENCE, nms_threshold=0.3, top_k=5000)
        self._recognizer = cv2.FaceRecognizerSF.create(str(recognizer_file), "")
        # Analysis and face corrections run on different threads. Setting the
        # input size and detecting must happen together, and OpenCV's networks
        # are not safe to run from two threads at once.
        self._lock = threading.Lock()

    def detect(self, image, min_score=FACE_CONFIDENCE):
        """Faces scoring at least min_score, in the image's own pixels."""
        height, width = image.shape[:2]
        scale = min(1.0, DETECT_LONG_SIDE / max(height, width))
        small = image if scale == 1.0 else cv2.resize(
            image, (max(1, round(width * scale)), max(1, round(height * scale))),
            interpolation=cv2.INTER_AREA)
        # Padding only the bottom and right leaves every coordinate unchanged.
        pad_bottom = max(0, MIN_DETECT_SIDE - small.shape[0])
        pad_right = max(0, MIN_DETECT_SIDE - small.shape[1])
        if pad_bottom or pad_right:
            small = cv2.copyMakeBorder(small, 0, pad_bottom, 0, pad_right,
                                       cv2.BORDER_CONSTANT, value=(0, 0, 0))
        with self._lock:
            self._detector.setInputSize((small.shape[1], small.shape[0]))
            _, rows = self._detector.detect(small)

        found = []
        for row in rows if rows is not None else []:
            if row[14] < min_score or not np.isfinite(row).all():
                continue
            row = row.astype(np.float32)
            row[:14] /= scale
            x, y, w, h = row[:4]
            box = np.array([x, y, x + w, y + h]).round().astype(int)
            found.append(Face(box=box, score=float(row[14]), row=row))
        return found

    def embed(self, image, face):
        """Unit-length embedding for a face detected in this same image."""
        with self._lock:
            vector = self._recognizer.feature(self._recognizer.alignCrop(image, face.row)).flatten()
        return vector / np.linalg.norm(vector)


def load():
    """Download the models if they are missing, then load them."""
    detector = download_if_missing(DETECTOR_URL, DETECTOR_FILE, sha256=DETECTOR_SHA256)
    recognizer = download_if_missing(RECOGNIZER_URL, RECOGNIZER_FILE, sha256=RECOGNIZER_SHA256)
    return FaceModels(detector, recognizer)


def _area(box):
    return (box[2] - box[0]) * (box[3] - box[1])


def _shared_area(a, b):
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    return width * height if width > 0 and height > 0 else 0


def overlap(a, b):
    """How much two boxes cover the same face: the share of the smaller box
    inside the larger, or 0 when their areas differ by more than 4x."""
    shared = _shared_area(a, b)
    smaller, larger = sorted((_area(a), _area(b)))
    if not shared or larger > MAX_AREA_RATIO * smaller:
        return 0.0
    return float(shared / smaller)


def _fit(a, b):
    """Intersection over union: 1 only when the two boxes are identical."""
    shared = _shared_area(a, b)
    return float(shared / (_area(a) + _area(b) - shared)) if shared else 0.0


def embed_boxed_face(models, image, box):
    """Embedding for the face the user boxed in a full photo, or None.

    The whole photo is searched again and the detection that best fits the
    box is embedded from the photo itself, which gives the same embedding
    analysis does. Searching a padded crop or a region around the box instead
    loses the landmarks' precision.
    """
    candidates = [face for face in models.detect(image, BOXED_FACE_CONFIDENCE)
                  if overlap(face.box, box) >= SAME_FACE_OVERLAP]
    if not candidates:
        return None
    # Ranked by fit rather than overlap, which is 1 for any smaller face that
    # lies wholly inside the box.
    best = max(candidates, key=lambda face: (_fit(face.box, box), face.score))
    return models.embed(image, best)


def embed_crop(models, crop):
    """Embedding for a saved face crop on its own, or None.

    Saved crops are tight and YuNet needs margin around a face to find it, so
    the crop is padded with black on every side. There is no rescaling: the
    detector resizes its input itself. Most crops recover closely, but a
    single face can come back much less similar to its original embedding.
    """
    if crop is None or getattr(crop, "size", 0) == 0:
        return None
    height, width = crop.shape[:2]
    if min(height, width) < MIN_RECOVERABLE_CROP_PX:
        return None
    padded = cv2.copyMakeBorder(crop, height // 2, height // 2, width // 2, width // 2,
                                cv2.BORDER_CONSTANT, value=(0, 0, 0))
    found = models.detect(padded, BOXED_FACE_CONFIDENCE)
    if not found:
        return None
    return models.embed(padded, max(found, key=lambda face: face.score))
