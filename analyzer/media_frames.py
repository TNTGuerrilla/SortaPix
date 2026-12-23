"""Frame sampling and image loading shared by analysis and the embedding indexer."""
import mimetypes
import os

import cv2
import numpy as np
from PIL import Image, ImageOps

# Extensions treated as video even when the OS mimetypes registry does not
# know them (mkv is missing from some Windows registries).
VIDEO_EXTENSIONS = (".mp4", ".mov", ".avi", ".mkv", ".m4v", ".webm", ".wmv", ".3gp")


def is_video_path(path):
    """True when `path` looks like a video, by mimetypes or by extension."""
    mime, _ = mimetypes.guess_type(path)
    if mime and mime.startswith("video"):
        return True
    return os.path.splitext(path)[1].lower() in VIDEO_EXTENSIONS


def is_supported_media(path):
    """True when files with this extension can be analyzed."""
    name = "media" + os.path.splitext(path)[1].lower()
    mime, _ = mimetypes.guess_type(name)
    if mime and mime.startswith("image"):
        return os.path.splitext(name)[1] in Image.registered_extensions()
    return is_video_path(name)


def iter_video_frames(path, interval):
    """Yield (second, BGR frame) every `interval` seconds, the same sampling the
    analyzer has always used, so stored video embeddings line up with tags."""
    cap = cv2.VideoCapture(path)
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 30
        duration = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) / fps
        for sec in range(0, int(duration), interval):
            cap.set(cv2.CAP_PROP_POS_MSEC, sec * 1000)
            success, frame = cap.read()
            if success:
                yield sec, frame
    finally:
        cap.release()


def load_oriented_bgr(path):
    """A photo as BGR, rotated by its EXIF orientation like analyze_image does."""
    with Image.open(path) as image:
        image = ImageOps.exif_transpose(image).convert("RGB")
        return cv2.cvtColor(np.array(image), cv2.COLOR_RGB2BGR)
