"""The small pictures that pages show. They are named by content, so copies of
a photo share one, and a photo that moved or was renamed keeps its own."""
import os
import threading

import cv2

import config
from utils.image import read_photo, write_crop

HEIGHT = 240
# A panorama of any length still gives a small file.
MAX_WIDTH = 1000
# Where in a video its preview is taken from.
VIDEO_SECOND = 2


def location(fingerprint, video):
    """Where the preview for this content is kept, whether it exists or not."""
    return os.path.join(config.THUMBNAIL_DIR, "videos" if video else "images", f"{fingerprint.hex()}.jpg")


def shrink(image):
    """A preview-sized copy of a BGR image."""
    height, width = image.shape[:2]
    scale = min(HEIGHT / height, MAX_WIDTH / width)
    return cv2.resize(image, (max(1, int(width * scale)), max(1, int(height * scale))),
                      interpolation=cv2.INTER_AREA)


def make(path, fingerprint, video):
    """Make the preview of the file at path and return where it is kept, or
    None when the file cannot be opened."""
    image = _video_frame(path) if video else read_photo(path)
    if image is None:
        print(f"[PREVIEW] Could not open {path}")
        return None
    return keep(shrink(image), fingerprint, video)


def keep(small, fingerprint, video):
    """Store a preview and return where, or None when that failed."""
    kept = location(fingerprint, video)
    os.makedirs(os.path.dirname(kept), exist_ok=True)
    # Two copies of a photo can be asked for at once, so a preview appears
    # under its own name only when it is complete.
    partial = f"{kept[:-4]}.{os.getpid()}.{threading.get_ident()}.jpg"
    if not write_crop(partial, small):
        return None
    try:
        os.replace(partial, kept)
    except OSError:
        os.remove(partial)
        if not os.path.exists(kept):  # otherwise it is being shown right now
            return None
    return kept


def _video_frame(path):
    video = cv2.VideoCapture(path)
    try:
        if not video.isOpened():
            return None
        video.set(cv2.CAP_PROP_POS_FRAMES, int(video.get(cv2.CAP_PROP_FPS) * VIDEO_SECOND))
        found, frame = video.read()
        if not found:  # shorter than that
            video.set(cv2.CAP_PROP_POS_FRAMES, 0)
            found, frame = video.read()
        return frame if found else None
    finally:
        video.release()
