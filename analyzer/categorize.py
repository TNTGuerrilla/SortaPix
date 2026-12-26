import os
import shutil
import cv2
import torch
import json
import datetime
import mimetypes
import threading
import numpy as np
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Callable
from PIL import Image
from PIL.ExifTags import TAGS
from database import db, folders, photos
from database.db import insert_metadata
from pathlib import Path
from analyzer.tag_scores import collect_detections, merge_scores
from analyzer import embeddings
from analyzer import semantic_tags
from analyzer import activity
from analyzer import graphics_card
from analyzer.media_frames import is_video_path, iter_video_frames
from analyzer.identities import UNNAMED_LABEL_PATTERN, registry as identity_registry
from analyzer.registry import models as model_registry
from analyzer import faces
from analyzer import video_faces
from analyzer.faces import MATCH_THRESHOLD, MIN_RECOVERABLE_CROP_PX
from analyzer.workers import WorkerPool
from torchvision import models, transforms
from utils import face_sources, ocr_extractor, global_features, previews, tag_policy
from utils.fingerprint import describe
from utils.download import download_if_missing
from utils.image import (save_identity, save_identity_reference, iter_identity_crops,
                         read_crop, read_identity_embedding, embedding_path_for, write_embedding,
                         PEOPLE_DIR)
from config import ANALYSIS_THREADS, resolve_analysis_workers, settings

torch.set_num_threads(ANALYSIS_THREADS)
cv2.setNumThreads(ANALYSIS_THREADS)

pool = WorkerPool(resolve_analysis_workers(settings.get("ANALYSIS_WORKERS"), graphics_card=graphics_card.in_use()))
print(f"[PERF] Analyzing {pool.size} at once, each capped at {ANALYSIS_THREADS} threads.")
# One thread each to read videos frame by frame, for the pool to analyze. Apart
# from each other, so an upload does not wait for every video in a scan.
_scanned_videos = ThreadPoolExecutor(1, thread_name_prefix="scanned-video")
_uploaded_videos = ThreadPoolExecutor(1, thread_name_prefix="uploaded-video")
# Files are named and saved one at a time, because who a face belongs to
# depends on the people found before it.
_saving = threading.Lock()
# Held from checking that a name is free in the library until the file is there,
# or two uploads with one name could overwrite each other.
_moving = threading.Lock()
# Ultralytics keeps the photo it is working on inside the model.
_detecting = threading.Lock()
# A photo this large can need several gigabytes, so only one is looked at a time.
HUGE_PHOTO_PIXELS = 50_000_000
_huge_photo = threading.Lock()

# YOLOv8s trained on Open Images. It finds general things in a photo reliably,
# and SigLIP 2 adds what it misses (see semantic_tags.py).
LABELS_PATH = "data/detector_labels.json"
DETECTOR_WEIGHTS = "yolov8s-oiv7.pt"
DETECTOR_URL = "https://github.com/ultralytics/assets/releases/download/v8.4.0/yolov8s-oiv7.pt"
DETECTOR_SHA256 = "4663086e1b8edbc4202a9ec589b03195ed149ef8aa8beeb4b503e0e35ff1731a"
# Lower ones are not worth a row. Must stay below tag_scores.DETECTOR_LINE.
DETECTOR_CONFIDENCE = 0.1
# Stored with every tag, so a later switch can find photos to redo.
DETECTOR_NAME = "yolov8s-oiv7+siglip2"
SCENE_MODEL_NAME = "places365"


def _load_yolo():
    """The detector, and the tag for each of its classes."""
    from ultralytics import YOLO

    with open(LABELS_PATH, "r", encoding="utf-8") as f:
        labels = json.load(f)
    try:
        weights = download_if_missing(DETECTOR_URL, DETECTOR_WEIGHTS, DETECTOR_SHA256)
    except Exception as e:
        raise RuntimeError(
            f"The object detector (23 MB) could not be downloaded: {e}. "
            "Connect to the internet and restart."
        ) from e

    model = YOLO(str(weights))
    # A second copy, because Ultralytics moves a model rather than copying it.
    card_model = YOLO(str(weights)) if graphics_card.in_use() else None

    def detect(image, **options):
        # Told where to run each time: on its own, it uses any card it sees.
        return graphics_card.run(
            lambda: [found.cpu() for found in card_model(image, device=graphics_card.CARD, **options)],
            lambda: model(image, device="cpu", **options))

    # A class whose name does not match would be dropped without a word.
    unknown = sorted(set(labels) - set(model.names.values()))
    if unknown:
        raise RuntimeError(f"{LABELS_PATH} does not fit {DETECTOR_WEIGHTS}: it has no {unknown[:5]}")
    print(f"[YOLO] Loaded {len(labels)} classes.")
    return detect, labels


def load_identities(models, registry):
    """Load every saved person into registry for matching.

    Each crop's embedding is stored beside it. One that is missing, or that a
    different face model made (it has the wrong length), is recomputed from
    the crop once and written back, so the cost is paid a single time.
    Returns how many were recomputed.
    """
    pending = []
    for label, crop_path in iter_identity_crops():
        embedding = read_identity_embedding(crop_path, faces.EMBEDDING_DIM)
        if embedding is None:
            pending.append((label, crop_path))
        else:
            registry.add(label, embedding)

    if pending:
        print(f"[FACE] Computing {len(pending)} identity embedding(s) from saved crops. "
              "Analysis waits for this to finish.")

    recovered_count = 0
    for label, crop_path in pending:
        crop = read_crop(crop_path)
        if crop is None:
            print(f"[FACE WARN] Could not read {os.path.basename(crop_path)} for {label}")
            continue
        try:
            embedding = faces.embed_crop(models, crop)
        except Exception as e:
            print(f"[FACE WARN] Failed to recover identity for {label}: {e}")
            continue
        if embedding is None:
            print(f"[FACE WARN] No face recoverable from {os.path.basename(crop_path)} for {label}")
            continue

        # The registry gets the embedding even if the write below fails, so a
        # full or read-only disk means "recompute next start" rather than "no
        # matching at all this session".
        registry.add(label, embedding)
        recovered_count += 1
        if recovered_count % 25 == 0:
            print(f"[FACE] Computed {recovered_count}/{len(pending)} identity embedding(s) so far...")
        try:
            write_embedding(embedding_path_for(crop_path), embedding)
            face_sources.write(crop_path, embedding=face_sources.read(crop_path).get("picture"))
        except Exception as e:
            print(f"[FACE WARN] Could not persist the embedding for {label}: {e}")

    if recovered_count:
        print(f"[FACE] Computed {recovered_count} identity embedding(s) from saved crops.")
    return recovered_count


def _load_faces():
    models = faces.load()
    # Every saved person must be loaded before this returns. Marking the model
    # ready any earlier would let startup analysis run before every known
    # identity is in the registry, and it would mint duplicate "Person N"
    # labels for people who are already known.
    load_identities(models, identity_registry)
    print(f"[FACE] {identity_registry.count()} identities available for matching.")
    return models


# Track which "Person N" numbers are already spoken for so a rescan never
# reuses one and clobbers a known face.
def _scan_taken_person_indices():
    # Runs at import time, before the faces loader has populated the identity
    # registry in the background, so identity_registry.labels() is empty here.
    # Safe anyway: this also scans PEOPLE_DIR on disk, which covers every
    # label the registry could hold once the loader finishes.
    names = identity_registry.labels()
    try:
        names.update(os.path.splitext(entry)[0] for entry in os.listdir(PEOPLE_DIR))
    except FileNotFoundError:
        pass
    return {int(m.group(1)) for m in (UNNAMED_LABEL_PATTERN.match(n) for n in names) if m}


taken_person_indices = _scan_taken_person_indices()
if taken_person_indices:
    print(f"[FACE] {len(taken_person_indices)} auto-named identities already in use.")


def next_unnamed_label():
    """Return the lowest unused "Person N" label and reserve it."""
    index = 1
    while index in taken_person_indices:
        index += 1
    taken_person_indices.add(index)
    return f"Person {index}"

# Places365 setup
PLACES_DIR = Path("places365")
PLACES_DIR.mkdir(exist_ok=True)
PLACES_MODEL = PLACES_DIR / "resnet18_places365.pth.tar"
PLACES_LABELS = PLACES_DIR / "categories_places365.txt"

def learn_face(label, image, box, source=None):
    """Learn the face the user boxed in a photo as one more reference for label.

    image is the full photo and box its (x1, y1, x2, y2), already clamped to
    the photo. The embedding comes from the photo itself when the detector
    finds the face there, and from the padded crop otherwise. The crop is
    saved with its embedding, so the correction survives a restart. source is
    the photo's fingerprint.
    """
    try:
        x1, y1, x2, y2 = box
        crop = image[y1:y2, x1:x2]
        height, width = crop.shape[:2]
        if min(height, width) < MIN_RECOVERABLE_CROP_PX:
            print(f"[LEARN] Crop for {label} is {width}x{height}, below the "
                  f"{MIN_RECOVERABLE_CROP_PX}px floor, so it was not learned")
            return False

        models = get_faces()
        embedding = faces.embed_boxed_face(models, image, box)
        if embedding is None:
            embedding = faces.embed_crop(models, crop)
        if embedding is None:
            print(f"[LEARN] No face detected for {label} in the boxed area")
            return False

        identity_registry.add(label, embedding)
        # Written to disk as well, or the correction is lost on restart.
        saved_path = save_identity_reference(label, crop, embedding=embedding, source=source)
        if saved_path is None:
            # The in-memory learning still succeeded and the caller's correction
            # already persisted to the database; only the reference crop write
            # failed, so this stays a success rather than a failed learn.
            print(f"[LEARN WARN] Learned new face variation for {label} for this "
                  "session, but could not save the reference crop to disk.")
        else:
            print(f"[LEARN] Learned new face variation for {label}")
        return True
    except Exception as e:
        print(f"[LEARN ERROR] {e}")
        return False


def _load_scene():
    download_if_missing("https://places2.csail.mit.edu/models_places365/resnet18_places365.pth.tar", PLACES_MODEL)
    download_if_missing("https://raw.githubusercontent.com/csailvision/places365/master/categories_places365.txt", PLACES_LABELS)

    scene_model = models.resnet18(weights=None, num_classes=365)
    checkpoint = torch.load(str(PLACES_MODEL), map_location="cpu", weights_only=True)
    scene_model.load_state_dict({k.replace("module.", ""): v for k, v in checkpoint["state_dict"].items()}, strict=False)
    scene_model = graphics_card.place(scene_model.eval())

    with open(PLACES_LABELS, "r") as f:
        scene_classes = [line.strip().split(" ")[0][3:] for line in f]

    scene_transform = transforms.Compose([
        transforms.Resize((256, 256)),
        transforms.CenterCrop(224),
        transforms.ToTensor(),
        transforms.Normalize(mean=[0.485, 0.456, 0.406], std=[0.229, 0.224, 0.225])
    ])
    return scene_model, scene_classes, scene_transform


model_registry.register("yolo", _load_yolo)
model_registry.register("faces", _load_faces)
model_registry.register("scene", _load_scene)


def get_yolo():
    return model_registry.get("yolo")


def detect_objects(image):
    """{tag: confidence} for the things the detector finds in one image."""
    model, labels = get_yolo()
    with _detecting:
        found = model(image, verbose=False, conf=DETECTOR_CONFIDENCE)
    return collect_detections(found, labels)


def get_tagger():
    return model_registry.get(semantic_tags.REGISTRY_NAME)


def get_faces():
    return model_registry.get("faces")


def get_scene():
    return model_registry.get("scene")


@dataclass
class Look:
    """Everything about one file that does not depend on other files."""
    metadata: dict
    # Names the people in it: takes the boxes the user marked as not a face and
    # the fingerprint of the file, and returns the face records.
    name_people: Callable
    # The preview, when looking gave one.
    small: np.ndarray | None = None


def look_at_file(file_path, frame_interval=5):
    """The Look at a file, or None when there is nothing to save for it."""
    if not os.path.exists(file_path) or os.path.getsize(file_path) < 1024:
        return None

    mime_type, _ = mimetypes.guess_type(file_path)
    if not mime_type:
        return None

    if db.has_been_processed(file_path):
        return None

    # Before anything else is read. If the file changes meanwhile, the next
    # scan sees another date than this one and looks again.
    file = describe(file_path)
    look = _look_at(file_path, mime_type, frame_interval)
    if look is not None:
        look.metadata["file"] = file
        _keep_preview(file_path, file["fingerprint"], look)
    return look


def _keep_preview(file_path, fingerprint, look):
    """Best effort: a page that finds no preview makes one."""
    video = is_video_path(file_path)
    try:
        if os.path.exists(previews.location(fingerprint, video)):
            return
        if look.small is not None:
            previews.keep(look.small, fingerprint, video)
        else:
            previews.make(file_path, fingerprint, video)
    except Exception as e:
        print(f"[PREVIEW] Could not make one for {os.path.basename(file_path)}: {e}")


def _look_at(file_path, mime_type, frame_interval):
    if mime_type.startswith("image"):
        try:
            with Image.open(file_path) as test_img:
                width, height = test_img.size
                test_img.verify()
        except Exception:
            return None
        with _huge_photo if width * height > HUGE_PHOTO_PIXELS else nullcontext():
            return look_at_image(file_path)
    if mime_type.startswith("video"):
        return look_at_video(file_path, frame_interval)
    return None


def save_look(file_path, look):
    """Name the people in a file and store it. Returns its metadata, or {} when
    it was stored in the meantime. One file at a time, under _saving."""
    if db.has_been_processed(file_path):
        return {}
    metadata = {**look.metadata, "faces": look.name_people(
        db.rejected_face_boxes(file_path), look.metadata.get("file", {}).get("fingerprint"))}
    before = photos.content_at(file_path)
    media_id = db.insert_metadata(file_path, metadata)
    if media_id is None:
        return {}
    if before is not None and not photos.has_content(before):
        previews.forget(before, is_video_path(file_path))
        face_sources.replace(before, photos.content_at(file_path))
    metadata["media_id"] = media_id
    return metadata

from PIL import Image, ImageOps
from database.db import insert_metadata, extract_gps

def analyze_image(image_path, rejected_faces=()):
    """Tags for one photo. rejected_faces are the boxes the user marked as not
    a face in it; a detection there is ignored rather than named again."""
    look = look_at_image(image_path)
    if look is None:
        return {}
    with _saving:
        return {**look.metadata, "faces": look.name_people(rejected_faces, None)}

def look_at_image(image_path):
    """The Look at one photo, or None when it cannot be read."""
    # Load with PIL to handle EXIF orientation
    try:
        pil_image = Image.open(image_path)
        
        exif_data = pil_image._getexif()
        gps_raw = None
        exif_timestamp = None

        if exif_data:
            # GPS
            gps_raw = exif_data.get(34853)
            if gps_raw:
                print(f"[DEBUG GPS] Found raw GPS data in {os.path.basename(image_path)}: {gps_raw}")
            
            # Date
            for tag_id, value in exif_data.items():
                tag = TAGS.get(tag_id, tag_id)
                if tag == "DateTimeOriginal":
                    try:
                        exif_timestamp = datetime.datetime.strptime(str(value), "%Y:%m:%d %H:%M:%S").timestamp()
                    except Exception as e:
                        print(f"[EXIF] Date parse error: {e}")
                    break

        gps_coords = extract_gps(gps_raw)
        if gps_coords:
            print(f"[DEBUG GPS] Extracted coords: {gps_coords}")
        else:
            if gps_raw:
                print(f"[DEBUG GPS] Failed to extract coords from: {gps_raw}")

        pil_image = ImageOps.exif_transpose(pil_image)
        # Convert to BGR for OpenCV
        image = cv2.cvtColor(np.array(pil_image), cv2.COLOR_RGB2BGR)
    except Exception as e:
        print(f"[WARN] Failed to load/rotate image {image_path}: {e}")
        return None

    if image is None:
        return None

    scene_scores = {}

    # Pass 1: Global Features (Colors + Attributes)
    global_feats = global_features.analyze(image)
    colors = global_feats["colors"]
    # Blur, dark and similar are measured, not guessed, so they count as certain.
    object_scores = {attribute: 1.0 for attribute in global_feats["attributes"]}

    # Pass 2: Objects, from the detector and from SigLIP 2
    detected = detect_objects(image)
    merge_scores(object_scores, detected)

    # The same embedding serves description search, when that is on. A failure
    # here must not cost the photo its other tags.
    embedding_record = None
    tagger = get_tagger()
    try:
        vector = embeddings.embed_image(image, tagger["image_model"])
        # SigLIP 2 always names something. On a blur in which the detector sees
        # nothing either, that is a guess.
        seen_something = any(tag_policy.is_displayed(tag, score, "ai") for tag, score in detected.items())
        if seen_something or "blurry" not in global_feats["attributes"]:
            merge_scores(object_scores, semantic_tags.suggest(tagger["table"], [vector]))
        if embeddings.image_model_if_ready() is not None:
            embedding_record = {"model": tagger["image_model"]["name"], "frames": [(0.0, vector)]}
    except Exception as e:
        print(f"[EMBED WARN] Embedding failed for {os.path.basename(image_path)}: {e}")

    # Perceptual hash for stacking copies. Optional, like the embedding.
    perceptual_hash = None
    try:
        from analyzer import stacking
        perceptual_hash = stacking.phash(image)
    except Exception as e:
        print(f"[STACK WARN] Hash failed for {os.path.basename(image_path)}: {e}")

    # Faces. Copied, because a slice would keep the whole photo in memory
    # until its turn to be saved.
    found_faces = [(face_crop.copy(), embedding, face) for face_crop, embedding, face in extract_faces(image)]

    # Scene
    try:
        scene_model, scene_classes, scene_transform = get_scene()
    except Exception as e:
        print(f"[SCENE ERROR] Scene model unavailable, skipping scene tags: {e.__cause__ or e}")
        scene_model = None

    if scene_model is not None:
        try:
            pil_img = Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
            input_tensor = scene_transform(pil_img).unsqueeze(0)
            with torch.no_grad():
                scene_logits = scene_model(input_tensor)
                scene_probs = torch.nn.functional.softmax(scene_logits, dim=1)[0]
                for i, prob in enumerate(scene_probs):
                    if prob.item() >= tag_policy.STORE_FLOOR:
                        scene_scores[scene_classes[i]] = prob.item()
        except Exception as e:
            print(f"[SCENE WARN] Scene tagging failed for {os.path.basename(image_path)}: {e}")

    # Pass 3: OCR (Always Run)
    ocr_tags = ocr_extractor.classify(image=image)

    # A label the scene model also produced is stored once, as a scene.
    objects = {tag: score for tag, score in object_scores.items() if tag not in scene_scores}

    metadata = {
        "objects": objects,
        "object_model": DETECTOR_NAME,
        "scenes": scene_scores,
        "scene_model": SCENE_MODEL_NAME,
        "colors": colors,
        "text": ocr_tags,
        "gps": gps_coords,
        "timestamp": exif_timestamp
    }
    if embedding_record is not None:
        metadata["embeddings"] = embedding_record
    if perceptual_hash is not None:
        metadata["perceptual_hash"] = perceptual_hash
    return Look(metadata, lambda rejected_faces, source: identify_photo_faces(found_faces, rejected_faces, source),
                previews.shrink(image))

def analyze_video(video_path, frame_interval=5):
    look = look_at_video(video_path, frame_interval)
    if look is None:
        return {}
    with _saving:
        return {**look.metadata, "faces": look.name_people((), None)}

def look_at_frame(sampled, tagger):
    """What one frame, given as (second, image), adds to its video."""
    second, frame = sampled
    vector = None
    try:
        vector = embeddings.embed_image(frame, tagger["image_model"])
    except Exception as e:
        print(f"[EMBED WARN] Embedding failed for a video frame at {second} s: {e}")
    features = global_features.analyze(frame)
    detected = detect_objects(frame)
    # Copied, because a slice would keep its whole frame in memory.
    found_faces = [(face_crop.copy(), embedding, face)
                   for face_crop, embedding, face in extract_faces(frame, video_faces.MIN_FACE_PX)]
    return second, vector, features, detected, found_faces, ocr_extractor.classify(image=frame)

def look_at_video(video_path, frame_interval=5):
    """The Look at one video, or None when it cannot be read. Its frames are
    looked at on the pool, so this must not run on the pool itself."""
    # No size or length cap. A skipped video gets no database row, so it would
    # vanish from the library entirely, and frames are read one at a time, so
    # memory does not grow with file size. Long videos just take longer.
    if not os.path.exists(video_path):
        return None

    # Resolved before the try below, so a model that failed to load propagates
    # exactly as it does for images instead of being swallowed by the except
    # that also catches genuine per-video decode problems.
    get_yolo()
    tagger = get_tagger()

    try:
        agg_objects = {}  # label -> best confidence across frames
        agg_colors = set()
        agg_text = set()
        agg_attributes = set()
        seen_faces = video_faces.VideoFaces()

        embedded_frames = []
        frame_count = 0

        looks = pool.in_order(lambda sampled: look_at_frame(sampled, tagger),
                              iter_video_frames(video_path, frame_interval))
        for sec, vector, features, detected, found_faces, text in looks:
            frame_count += 1
            if vector is not None:
                embedded_frames.append((float(sec), vector))
            agg_colors.update(features["colors"])
            merge_scores(agg_objects, {attribute: 1.0 for attribute in features["attributes"]})
            merge_scores(agg_objects, detected)
            # Named after the last frame, once they are grouped.
            for face_crop, embedding, face in found_faces:
                seen_faces.add(sec, face, embedding, face_crop)
            agg_text.update(text)

        # Judged over the whole video, or every scene would add tags of its own.
        merge_scores(agg_objects, semantic_tags.suggest(tagger["table"], [vector for _, vector in embedded_frames]))

        groups = seen_faces.groups()
        metadata = {
            "objects": agg_objects,
            "object_model": DETECTOR_NAME,
            "scenes": [],
            "colors": list(agg_colors),
            "text": list(agg_text),
        }
        if embedded_frames and embeddings.image_model_if_ready() is not None:
            metadata["embeddings"] = {"model": tagger["image_model"]["name"], "frames": embedded_frames}
        return Look(metadata, lambda rejected_faces, source: identify_video_faces(groups, frame_count, source))
    except Exception as e:
        print(f"[ERROR] Video analysis failed: {e}")
        return None

def identify_face(face_img, seen_labels=None, embedding=None, source=None):
    if embedding is None: return None

    # Best match across the whole registry, not the first one over the line.
    # Returning the first match assigns whichever identity happens to be
    # earliest in iteration order, which is arbitrary.
    best_name, _ = identity_registry.best_match(embedding, MATCH_THRESHOLD)
    if best_name is not None:
        return best_name

    if seen_labels is not None:
        for existing in seen_labels.values():
            similarity = np.dot(embedding, existing) / (np.linalg.norm(embedding) * np.linalg.norm(existing))
            if similarity > MATCH_THRESHOLD - 0.05:
                return None

    label = create_person(face_img, embedding, source)
    if seen_labels is not None:
        seen_labels[label] = embedding
    return label

def identify_photo_faces(found_faces, rejected_faces, source=None):
    """Face records for the faces of one photo, given as extract_faces does."""
    seen_labels = {}
    records = []
    for face_crop, embedding, face in found_faces:
        if any(db.boxes_overlap(face.box.tolist(), box) for box in rejected_faces):
            continue
        identity = identify_face(face_crop, seen_labels, embedding, source)
        if identity:
            records.append(face_record(identity, face))
    return records

def create_person(face_img, embedding, source=None):
    """Start a new "Person N" known by this face, and return the label. source
    is the fingerprint of the photo or video it was found in."""
    label = next_unnamed_label()
    identity_registry.replace(label, [embedding])
    save_identity(label, face_img, embedding=embedding, source=source)
    return label

def identify_video_faces(groups, frame_count, source=None):
    """Face records for the people in a video of frame_count sampled frames,
    one per person.

    Each group is matched by its clearest face. A group that matches nobody
    becomes a new person only when it was seen in enough of the frames.
    """
    needed = min(video_faces.MIN_FRAMES, frame_count)
    records = {}
    present = {}  # second -> labels already seen in that frame
    for group in groups:
        # Nobody is in a frame twice, so a name taken in one of this group's
        # frames belongs to someone else.
        taken = set().union(*(present.get(second, ()) for second in group.seconds))
        best = group.best
        label, _ = identity_registry.best_match(best.embedding, MATCH_THRESHOLD, exclude=taken)
        if label is None:
            if len(group.seconds) < needed:
                continue
            label = create_person(best.crop, best.embedding, source)
        for second in group.seconds:
            present.setdefault(second, set()).add(label)
        if label not in records or best.face.score > records[label]["confidence"]:
            records[label] = face_record(label, best.face)
    return list(records.values())

def face_record(label, face):
    return {"label": label, "box": face.box.tolist(), "confidence": float(face.score)}

def extract_faces(image, min_size=0):
    """(crop, embedding, face) for each face at least min_size pixels across."""
    models = get_faces()
    results = []
    for face in models.detect(image):
        if video_faces.face_size(face) < min_size:
            continue
        x1, y1, x2, y2 = face.box
        face_crop = image[max(y1, 0):y2, max(x1, 0):x2]
        if face_crop.size == 0:
            continue
        results.append((face_crop, models.embed(image, face), face))
    return results

@dataclass
class Prepared:
    """A file that has been looked at and is waiting to be saved."""
    path: str
    moved_from: str | None  # where it was staged, if it was moved here
    look: Look


def _return_to_staging(path, moved_from):
    """Put a file back whose analysis failed, or it would sit in the library
    with no database row and nothing to retry it."""
    if moved_from is None:
        return
    try:
        shutil.move(path, moved_from)
        print(f"[SKIP] Analysis failed, returned {os.path.basename(path)} to staging.")
    except Exception as move_error:
        print(f"[ERROR] Could not return {path} to staging: {move_error}")


def _prepare_file(file_path, move_to_permanent=False):
    """Move a file into the library if asked to, and look at it. None when
    there is nothing to save. Any number of these can run at once."""
    abs_path = db.full_path(file_path)
    moved_from = None

    if move_to_permanent:
        listed = folders.listed()
        if not listed:
            print(f"[SKIP] No folder is listed, so {os.path.basename(abs_path)} stays in staging.")
            return None
        target = os.path.join(listed[0].path, os.path.basename(abs_path))
        with _moving:
            if os.path.exists(target):
                # Never overwrite something already in the library. Index what is
                # there and leave the incoming copy in staging for the user.
                print(f"[SKIP] {os.path.basename(abs_path)} is already in the library; not overwriting.")
            else:
                # shutil.move rather than os.rename, because the staging directory
                # and the library can sit on different drives, where rename raises.
                shutil.move(abs_path, target)
                moved_from = abs_path
        abs_path = target
    elif not folders.rules().included(abs_path):
        print(f"[SKIP] Not in a folder of the library, not indexed: {abs_path}")
        return None

    try:
        with activity.analysis_running():
            look = look_at_file(abs_path)
    except Exception:
        _return_to_staging(abs_path, moved_from)
        raise
    return Prepared(abs_path, moved_from, look) if look is not None else None


def _save_file(prepared):
    """Store a prepared file, with its custom tags and stack. Returns its
    metadata, or {} when there was nothing to save."""
    if prepared is None:
        return {}
    path = prepared.path
    with _saving, activity.analysis_running():
        try:
            result = save_look(path, prepared.look)
        except Exception:
            _return_to_staging(path, prepared.moved_from)
            raise
        if not result:
            return {}

        # Custom tags for this photo. Best effort: a failure here
        # must never cost the photo its analysis.
        try:
            from analyzer import custom_tags
            custom_tags.score_media(result["media_id"])
        except Exception as e:
            print(f"[CUSTOM TAG WARN] Could not apply custom tags to {os.path.basename(path)}: {e}")

        # Stacks. Best effort, like custom tags.
        try:
            from analyzer import stacking
            stacking.link_media(result["media_id"])
        except Exception as e:
            print(f"[STACK WARN] Could not link {os.path.basename(path)}: {e}")

    return result


def process_file(file_path, move_to_permanent=False):
    """Analyze one file and store it. Returns its metadata, or {} when it was
    already stored or is not media."""
    threads = _uploaded_videos if is_video_path(file_path) else pool
    return _save_file(threads.submit(_prepare_file, file_path, move_to_permanent).result())


def process_files(paths):
    """Analyze files several at once, and store them in the order given, so the
    result is the same as calling process_file on each in turn.

    Yields (path, metadata, error) for each, where error is the exception that
    stopped it, or None. Closing the generator drops the files not started.
    """
    waiting = deque()

    def save_next():
        path, prepared = waiting.popleft()
        try:
            return path, _save_file(prepared.result()), None
        except Exception as e:
            return path, {}, e

    try:
        for path in paths:
            threads = _scanned_videos if is_video_path(path) else pool
            waiting.append((path, threads.submit(_prepare_file, path)))
            # Looking further ahead helps while a long video is first in line.
            while waiting and (waiting[0][1].done() or len(waiting) >= 2 * pool.size):
                yield save_next()
        while waiting:
            yield save_next()
    finally:
        for _, prepared in waiting:
            prepared.cancel()
