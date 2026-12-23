import os
import re
import threading
import cv2
import numpy as np
from PIL import Image
from config import PEOPLE_DIR, PERMANENT_MEDIA_DIR

def get_media_paths(directory):
    supported = (".jpg", ".jpeg", ".png", ".mp4", ".mov", ".avi", ".mkv")
    for root, _, files in os.walk(directory):
        for file in files:
            if file.lower().endswith(supported):
                yield os.path.join(root, file)

def load_image(image_path):
    return cv2.imread(image_path)

def ensure_people_folder():
    os.makedirs(PEOPLE_DIR, exist_ok=True)

def read_crop(path):
    """The face crop at path as a BGR image, or None when it is missing, empty
    or not an image. Unlike cv2.imread on Windows, this opens any file name."""
    try:
        return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    except (OSError, cv2.error):
        return None


def write_crop(path, image):
    """Write a face crop in the format its extension names, and return whether
    it worked. Unlike cv2.imwrite on Windows, this accepts any file name."""
    try:
        encoded, data = cv2.imencode(os.path.splitext(path)[1], image)
        if not encoded:
            return False
        with open(path, "wb") as handle:
            handle.write(data.tobytes())
    except (OSError, cv2.error) as e:
        print(f"[ERROR] Could not write face crop {path}: {e}")
        return False
    return True


def embedding_path_for(image_path):
    """Embeddings live beside their crop, same stem, .npy extension."""
    return os.path.splitext(image_path)[0] + ".npy"


# What Windows does not allow in a file name. Refused everywhere, so that a
# library can be moved to another system.
UNSTORABLE_CHARACTERS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
# Names Windows keeps for devices, with or without an extension.
DEVICE_NAME = re.compile(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?", re.IGNORECASE)
# File systems allow 255 bytes, and saved files add a suffix to the label.
MAX_LABEL_BYTES = 200


def path_inside(folder, name):
    """The absolute path of name within folder, or None when it is not text or
    leads anywhere else, the folder itself included."""
    if not isinstance(name, str) or "\0" in name:
        return None
    root = os.path.abspath(folder)
    path = os.path.abspath(os.path.join(root, name))
    try:
        inside = path != root and os.path.commonpath([path, root]) == root
    except ValueError:
        inside = False  # another drive on Windows
    return path if inside else None


def bare_label(label):
    """The label without surrounding spaces. Raises ValueError when it would
    escape PEOPLE_DIR. It may still be one no new file should be given."""
    if not label or not isinstance(label, str):
        raise ValueError("identity label must be a non-empty string")
    cleaned = label.strip()
    if not cleaned.strip(". "):  # Windows drops trailing dots and spaces
        raise ValueError(f"unusable identity label: {label!r}")
    if os.path.sep in cleaned or (os.path.altsep and os.path.altsep in cleaned):
        raise ValueError(f"identity label must not contain a path separator: {label!r}")
    if os.path.splitdrive(cleaned)[0] or cleaned.startswith(("/", "\\")):
        raise ValueError(f"identity label must be a bare name: {label!r}")
    if os.name == "nt" and ":" in cleaned:
        raise ValueError(f"identity label would name a stream of another file: {label!r}")
    return cleaned


def safe_label(label):
    """The label as files are saved under it. Raises ValueError when it would
    escape PEOPLE_DIR or cannot be part of a file name."""
    cleaned = bare_label(label)
    # Encoding raises a ValueError too, for text that is not valid Unicode.
    if (UNSTORABLE_CHARACTERS.search(cleaned) or DEVICE_NAME.fullmatch(cleaned)
            or len(cleaned.encode()) > MAX_LABEL_BYTES):
        raise ValueError(f"identity label cannot be a file name: {label!r}")
    return cleaned


def write_embedding(path, embedding):
    """Write via a temporary file so a reader never sees a partial array.

    The temp name includes the pid and thread id, since learn_face runs on
    worker threads: two threads writing the same label at once would otherwise
    share one temp filename and clobber each other's write.
    """
    temp_path = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    # np.save always appends ".npy" when the given name does not already end
    # with it, and temp_path never does (it ends in ".tmp"), so the file that
    # actually lands on disk is temp_path + ".npy".
    saved_path = temp_path + ".npy"
    try:
        np.save(temp_path, np.asarray(embedding, dtype=np.float32))
        os.replace(saved_path, path)
    except Exception:
        # Do not leave a "*.tmp.npy" orphan behind on a failed save.
        if os.path.exists(saved_path):
            try:
                os.remove(saved_path)
            except OSError:
                pass
        raise


def _read_embedding(path, dim):
    """The array at path, or None when it is unreadable or not dim values long.

    A wrong length is expected after the face model changes, so only an
    unreadable file is reported.
    """
    try:
        embedding = np.load(path)
    except Exception as e:
        print(f"[FACE WARN] Could not read embedding {path}: {e}")
        return None

    if embedding.ndim != 1 or embedding.shape[0] != dim:
        return None

    return embedding


def read_identity_embedding(crop_path, dim):
    """The embedding stored beside a saved crop, or None when there is none or
    it came from a face model with a different length."""
    embedding_path = embedding_path_for(crop_path)
    if not os.path.exists(embedding_path):
        return None
    return _read_embedding(embedding_path, dim)


def save_identity(label, image_array, embedding=None):
    label = safe_label(label)
    os.makedirs(PEOPLE_DIR, exist_ok=True)

    if image_array.shape[-1] == 4:
        image_array = image_array[:, :, :3]

    if image_array.dtype != np.uint8 or image_array.max() <= 1.0:
        image_array = np.clip(image_array, 0, 1)
        image_array = (image_array * 255).astype(np.uint8)

    # If coming from PIL or RGB source, you might need conversion, but our main pipeline uses cv2 (BGR).
    # Assuming input is BGR, as categorize.py passes it
    # if image_array.shape[-1] == 3:
    #     image_array = cv2.cvtColor(image_array, cv2.COLOR_RGB2BGR)

    path = os.path.join(PEOPLE_DIR, f"{label}.jpg")
    success = write_crop(path, image_array)

    if not success:
        print(f"[ERROR] Failed to save {label} to {path}")
        return path

    print(f"[SAVED] Face saved: {path}")

    # The crop alone is not enough. It is too tight to re-detect a face in, so
    # the embedding is stored alongside it rather than re-derived at startup.
    if embedding is not None:
        write_embedding(embedding_path_for(path), embedding)

    return path


def save_identity_reference(label, image_array, embedding=None):
    """Store an extra reference crop for a label without replacing its profile."""
    label = safe_label(label)
    refs_dir = os.path.join(PEOPLE_DIR, label, "refs")
    os.makedirs(refs_dir, exist_ok=True)

    index = 0
    for name in os.listdir(refs_dir):
        stem, extension = os.path.splitext(name)
        if extension.lower() in (".jpg", ".jpeg", ".png") and stem.isdigit():
            index = max(index, int(stem) + 1)

    # Claim the filename atomically. Two corrections for the same label can
    # run on different worker threads, and listing then writing would let one
    # silently overwrite the other.
    while True:
        path = os.path.join(refs_dir, f"{index:03d}.jpg")
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            index += 1
            continue
        os.close(handle)
        break

    if not write_crop(path, image_array):
        # Remove the placeholder claimed by os.open, or it becomes a zero-byte
        # crop that warns on every startup and can never be recovered from.
        try:
            os.remove(path)
        except OSError:
            pass
        return None

    if embedding is not None:
        write_embedding(embedding_path_for(path), embedding)

    return path


def iter_identity_crops():
    """Yield (label, image_path) for every stored identity crop."""
    ensure_people_folder()

    for file in sorted(os.listdir(PEOPLE_DIR)):
        path = os.path.join(PEOPLE_DIR, file)
        if os.path.isfile(path) and file.lower().endswith((".jpg", ".jpeg", ".png")):
            yield os.path.splitext(file)[0], path

    for entry in sorted(os.listdir(PEOPLE_DIR)):
        refs_dir = os.path.join(PEOPLE_DIR, entry, "refs")
        if os.path.isdir(refs_dir):
            for file in sorted(os.listdir(refs_dir)):
                if file.lower().endswith((".jpg", ".jpeg", ".png")):
                    yield entry, os.path.join(refs_dir, file)


def load_identity_images():
    ensure_people_folder()
    embeddings = {}
    
    # 1. Root level images (Legacy/Profile)
    for file in os.listdir(PEOPLE_DIR):
        path = os.path.join(PEOPLE_DIR, file)
        if os.path.isfile(path) and file.lower().endswith((".jpg", ".jpeg", ".png")):
            label = os.path.splitext(file)[0]
            image = cv2.imread(path)
            if image is not None:
                embeddings.setdefault(label, []).append(image)

    # 2. Subdirectories (New Training Data)
    for entry in os.listdir(PEOPLE_DIR):
        entry_path = os.path.join(PEOPLE_DIR, entry)
        if os.path.isdir(entry_path):
            label = entry # Folder name is the person label
            refs_dir = os.path.join(entry_path, "refs")
            if os.path.exists(refs_dir):
                for file in os.listdir(refs_dir):
                    if file.lower().endswith((".jpg", ".jpeg", ".png")):
                        image = cv2.imread(os.path.join(refs_dir, file))
                        if image is not None:
                             embeddings.setdefault(label, []).append(image)
    return embeddings

def extract_video_thumbnail(video_path, output_path=None, timestamp_sec=2):
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        print(f"[ERROR] Cannot open video: {video_path}")
        return None

    fps = cap.get(cv2.CAP_PROP_FPS)
    frame_number = int(fps * timestamp_sec)
    cap.set(cv2.CAP_PROP_POS_FRAMES, frame_number)

    success, frame = cap.read()
    cap.release()

    if not success or frame is None:
        print(f"[ERROR] Failed to extract thumbnail from: {video_path}")
        return None

    # Resize for thumbnail size while preserving aspect ratio
    h, w = frame.shape[:2]
    target_h = 240
    aspect_ratio = w / h
    target_w = int(target_h * aspect_ratio)
    
    thumb = cv2.resize(frame, (target_w, target_h), interpolation=cv2.INTER_AREA)

    # Save
    if output_path:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        cv2.imwrite(output_path, thumb)
        print(f"[THUMB] Saved thumbnail: {output_path}")
        return output_path

    return thumb  # If you just want the image array

def generate_image_thumbnail(image_path, output_path=None, size=(320, 240)):
    try:
        # Fast fail if path doesn't exist
        if not os.path.exists(image_path):
            return None

        # Load image
        image = cv2.imread(image_path)
        if image is None:
            print(f"[THUMB] Failed to load image: {image_path}")
            return None
            
        # Resize maintaining aspect ratio based on height
        h, w = image.shape[:2]
        target_h = size[1]
        aspect_ratio = w / h
        target_w = int(target_h * aspect_ratio)
        
        thumb = cv2.resize(image, (target_w, target_h), interpolation=cv2.INTER_AREA)
        
        # Save if output path provided
        if output_path:
            os.makedirs(os.path.dirname(output_path), exist_ok=True)
            cv2.imwrite(output_path, thumb)
            
        return thumb
    except Exception as e:
        print(f"[THUMB ERROR] Could not generate thumbnail for {image_path}: {e}")
        return None

def generate_album_preview(paths, output_path, thumb_dir="./static/thumbs", size=(200, 200)):
    images = []
    for path in paths[:4]:
        full_path = os.path.join(PERMANENT_MEDIA_DIR, path)
        if os.path.exists(full_path):
            try:
                img = Image.open(full_path)
                img.thumbnail(size)
                images.append(img)
            except:
                continue

    if not images:
        return None

    grid_size = (2, 2)
    thumb_w, thumb_h = size
    collage = Image.new("RGB", (thumb_w * grid_size[0], thumb_h * grid_size[1]), color=(20, 20, 20))

    for idx, img in enumerate(images):
        x = (idx % 2) * thumb_w
        y = (idx // 2) * thumb_h
        collage.paste(img, (x, y))

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    collage.save(output_path)
    return output_path

def normalize_rel_path(p: str) -> str:
    return os.path.normpath(p).replace("\\", "/").lstrip("/").lstrip(".")\
    
