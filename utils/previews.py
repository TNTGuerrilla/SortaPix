"""The small pictures that pages show. They are named by content, so copies of
a photo share one, and a photo that moved or was renamed keeps its own."""
import hashlib
import os
import re
import threading

import cv2
import numpy as np

import config
from utils.image import read_photo, write_crop

HEIGHT = 240
# A panorama of any length still gives a small file.
MAX_WIDTH = 1000
# The width and height of the picture for an album without a cover.
COLLAGE = 400
# Where in a video its preview is taken from.
VIDEO_SECOND = 2


def location(fingerprint, video):
    """Where the preview for this content is kept, whether it exists or not."""
    return os.path.join(config.THUMBNAIL_DIR, "videos" if video else "images", f"{fingerprint.hex()}.jpg")


def cover(album_id, media_id):
    """Where the part of a photo is kept that someone chose for an album."""
    return os.path.join(_albums(), f"{album_id}-{media_id}.jpg")


def _albums():
    return os.path.join(config.THUMBNAIL_DIR, "albums")


def forget_covers(unwanted, collages=False):
    """Remove the chosen covers for which unwanted(album_id, media_id) is
    true, and all collages if asked. Those are made again when needed."""
    if not os.path.isdir(_albums()):
        return
    for name in os.listdir(_albums()):
        numbers = re.fullmatch(r"(\d+)-(\d+)\.jpg", name)
        if unwanted(*map(int, numbers.groups())) if numbers else collages:
            os.remove(os.path.join(_albums(), name))


def shrink(image):
    """A preview-sized copy of a BGR image."""
    height, width = image.shape[:2]
    scale = min(HEIGHT / height, MAX_WIDTH / width)
    return cv2.resize(image, (max(1, int(width * scale)), max(1, int(height * scale))),
                      interpolation=cv2.INTER_AREA)


def forget(fingerprint, video):
    """Remove the preview of content that is no longer in the library."""
    try:
        os.remove(location(fingerprint, video))
    except FileNotFoundError:
        pass
    except OSError as e:
        print(f"[PREVIEW] Could not remove an old one: {e}")


def collage(previews):
    """One square picture of up to four previews. Returns where it is kept, or
    None when none of them can be read."""
    name = hashlib.sha256("\n".join(os.path.basename(path) for path in previews).encode()).hexdigest()[:32]
    kept = os.path.join(_albums(), f"{name}.jpg")
    if os.path.exists(kept):
        return kept
    pictures = [picture for picture in map(read_photo, previews) if picture is not None]
    if not pictures:
        return None
    side = COLLAGE if len(pictures) == 1 else COLLAGE // 2
    whole = np.zeros((COLLAGE, COLLAGE, 3), dtype=np.uint8)
    for place, picture in enumerate(pictures[:4]):
        # The middle of the picture, as pages show their tiles.
        edge = min(picture.shape[:2])
        top, left = (picture.shape[0] - edge) // 2, (picture.shape[1] - edge) // 2
        square = cv2.resize(picture[top:top + edge, left:left + edge], (side, side), interpolation=cv2.INTER_AREA)
        y, x = place // 2 * side, place % 2 * side
        whole[y:y + side, x:x + side] = square
    return _store(whole, kept)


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
    return _store(small, location(fingerprint, video))


def _store(picture, kept):
    os.makedirs(os.path.dirname(kept), exist_ok=True)
    # Two copies of a photo can be asked for at once, so a preview appears
    # under its own name only when it is complete.
    partial = f"{kept[:-4]}.{os.getpid()}.{threading.get_ident()}.jpg"
    if not write_crop(partial, picture):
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
