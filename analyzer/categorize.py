import os
import re
import shutil
import cv2
import torch
import json
import datetime
import mimetypes
import numpy as np
import onnxruntime as ort
import urllib.request
from PIL import Image
from PIL.ExifTags import TAGS
from database import db
from database.db import insert_metadata
from pathlib import Path
from analyzer import vocab_cache
from analyzer.tag_scores import collect_detections
from analyzer import embeddings
from analyzer import activity
from analyzer.media_frames import iter_video_frames
from analyzer.identities import registry as identity_registry
from analyzer.registry import models as model_registry
from insightface.app import FaceAnalysis
from torchvision import models, transforms
from utils import ocr_extractor, global_features, tag_policy
from utils.image import (save_identity, save_identity_reference, iter_identity_crops,
                         load_identity_embeddings, embedding_path_for, write_embedding,
                         PEOPLE_DIR, PERMANENT_MEDIA_DIR)
from config import ANALYSIS_THREADS

torch.set_num_threads(ANALYSIS_THREADS)
cv2.setNumThreads(ANALYSIS_THREADS)
print(f"[PERF] Inference capped at {ANALYSIS_THREADS} threads.")

# YOLOE-26s with the custom vocabulary. It makes about as few wrong tags as
# the largest size at a sixth of the time, and its cost does not grow with the
# vocabulary. The vocabulary's embeddings are cached, so the text model only
# loads when the vocabulary changes.
VOCAB_PATH = "data/clip_vocabulary.json"
DETECTOR_WEIGHTS = "yoloe-26s-seg.pt"
# Stored with every tag, so a later detector switch can find photos to redo.
DETECTOR_NAME = "yoloe-26s"
SCENE_MODEL_NAME = "places365"
custom_vocab = []


def _load_yolo():
    global custom_vocab
    # No bare-model fallback: a bare YOLOE(DETECTOR_WEIGHTS) has placeholder
    # names "0".."79" and detects nothing, so a broken vocabulary must stop
    # analysis rather than silently produce photos with no object tags.
    if not os.path.exists(VOCAB_PATH):
        raise RuntimeError(
            f"Detector vocabulary not found at {VOCAB_PATH}. It ships with the "
            "app; regenerate it with `python tools/build_vocabulary.py`."
        )

    with open(VOCAB_PATH, "r") as f:
        custom_vocab = json.load(f)
    # "person" is detected here but filtered out later, since faces are
    # handled separately. Keeping it in the vocabulary is the safe default.
    if "person" not in custom_vocab:
        custom_vocab.append("person")

    try:
        model = vocab_cache.load_model_with_vocab(DETECTOR_WEIGHTS, custom_vocab)
    except Exception as e:
        raise RuntimeError(
            "Could not encode the detector vocabulary. This needs YOLOE's text "
            "encoder, a one-time download of about 250 MB that is then cached. "
            "Connect to the internet and restart."
        ) from e

    print(f"[YOLOE] Loaded {len(custom_vocab)} classes from vocabulary.")
    return model


# Cosine similarity floor for calling two faces the same person. Higher is
# stricter. Unrelated faces usually score far below this, but some pairs
# score well above it, so the value is a compromise rather than a clean
# separation between same and different people.
MATCH_THRESHOLD = .35
FACE_CONFIDENCE = 0.5
# Faces smaller than this are mostly interpolation once the recogniser
# resizes them to 112x112, and the embedding is not trustworthy.
MIN_RECOVERABLE_CROP_PX = 50

def embed_face_crop(crop, app=None):
    """Embedding for an already-cropped face.

    A saved crop is too tight to detect a face in on its own: the detector needs
    margin around the face, and these crops have none. Padding restores enough
    context.
    """
    if crop is None or getattr(crop, "size", 0) == 0:
        return None

    height, width = crop.shape[:2]
    if min(height, width) < MIN_RECOVERABLE_CROP_PX:
        return None

    # Flat black padding and no rescaling. The detector needs margin around the
    # face, which a tight crop has none of, but it resizes the input itself, so
    # upscaling first only costs memory and shifts the embedding.
    padded = cv2.copyMakeBorder(crop, height // 2, height // 2, width // 2, width // 2,
                                cv2.BORDER_CONSTANT, value=(0, 0, 0))
    faces = (app or get_face_app()).get(padded)
    if not faces:
        return None
    return max(faces, key=lambda f: f.det_score).normed_embedding


def _load_faces():
    # Load face analysis model
    # Only detection and recognition are used. extract_faces reads bbox, det_score,
    # and normed_embedding; the landmark and genderage models would add about 700ms
    # per face for output that is never read.
    face_app = FaceAnalysis(
        name="buffalo_l",
        providers=["CPUExecutionProvider"],
        allowed_modules=["detection", "recognition"],
    )
    face_app.prepare(ctx_id=0)

    # ONNX Runtime defaults intra_op to 0, meaning "use every core", which
    # oversubscribes and is measurably slower than a cap. InsightFace 0.7.3 drops a
    # sess_options kwarg silently, so the sessions are rebuilt here instead. Safe
    # because the wrappers cache input and output names in __init__ and those names
    # are identical for the same model file.
    _session_options = ort.SessionOptions()
    _session_options.intra_op_num_threads = ANALYSIS_THREADS
    _session_options.inter_op_num_threads = 1
    _session_options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    # Idle workers busy-wait by default. With torch's and OpenBLAS's pools in
    # the same process that can peg every core and freeze the desktop. Thread
    # counts stay as set above; only the spinning is turned off.
    _session_options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    _session_options.add_session_config_entry("session.inter_op.allow_spinning", "0")
    for _face_model in face_app.models.values():
        _face_model.session = ort.InferenceSession(
            _face_model.model_file,
            sess_options=_session_options,
            providers=["CPUExecutionProvider"],
        )

    # Load existing people for matching. Embeddings are stored beside their crops;
    # anything saved before that are recovered once and written out, so the cost is
    # paid a single time rather than on every start.
    for label, embeddings in load_identity_embeddings().items():
        identity_registry.extend(label, embeddings)

    # This backfill must finish before _load_faces returns, even though it can
    # take a while on a library with many legacy crops (roughly half a second
    # each). Marking the model ready any earlier would let startup analysis
    # run before every known identity is loaded, and it would mint duplicate
    # "Person N" labels for people who are already known.
    pending = [(label, path) for label, path in iter_identity_crops()
               if not os.path.exists(embedding_path_for(path))]
    if pending:
        print(f"[FACE] Recovering {len(pending)} identity embedding(s) from existing crops. "
              "Analysis waits for this to finish.")

    recovered_count = 0
    for label, crop_path in pending:
        try:
            # app=face_app is load-bearing: without it, embed_face_crop would
            # resolve the face model through the registry, and since this is
            # the loader for that very model, it would deadlock against
            # itself. At least one crop needs this backfill on every startup,
            # so a missing app= here hangs at boot every time.
            embedding = embed_face_crop(cv2.imread(crop_path), app=face_app)
            if embedding is None:
                print(f"[FACE WARN] No face recoverable from {os.path.basename(crop_path)} for {label}")
                continue
        except Exception as e:
            print(f"[FACE WARN] Failed to recover identity for {label}: {e}")
            continue

        # The registry gets the embedding regardless of whether the write below
        # succeeds, so a full or read-only disk degrades to "recompute next
        # start" rather than "no matching at all for this session".
        identity_registry.add(label, embedding)
        recovered_count += 1
        if recovered_count % 25 == 0:
            print(f"[FACE] Recovered {recovered_count}/{len(pending)} identity embedding(s) so far...")
        try:
            write_embedding(embedding_path_for(crop_path), embedding)
        except Exception as e:
            print(f"[FACE WARN] Could not persist recovered embedding for {label}: {e}")

    if recovered_count:
        print(f"[FACE] Recovered {recovered_count} identity embedding(s) from existing crops.")
    print(f"[FACE] {identity_registry.count()} identities available for matching.")

    return face_app


# Auto-generated identity labels look like "Person 4". Track which numbers are
# already spoken for so a rescan never reuses one and clobbers a known face.
UNNAMED_LABEL_PATTERN = re.compile(r"^Person (\d+)$")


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

def learn_face(label, image_array):
    """
    Updates the in-memory face registry with a new reference image.
    """
    try:
        embedding = embed_face_crop(image_array)
        if embedding is None:
            height, width = image_array.shape[:2]
            if min(height, width) < MIN_RECOVERABLE_CROP_PX:
                print(f"[LEARN] Crop for {label} is {width}x{height}, below the "
                      f"{MIN_RECOVERABLE_CROP_PX}px floor, so it was not learned")
            else:
                print(f"[LEARN] No face detected in the training crop for {label}")
            return False

        identity_registry.add(label, embedding)
        # Written to disk as well, or the correction is lost on restart.
        saved_path = save_identity_reference(label, image_array, embedding=embedding)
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


def download_if_missing(url, dest_path):
    if dest_path.exists():
        return
    print(f"[DL] Downloading {dest_path.name}...")
    # Download to a temporary name and rename on success, so an interrupted
    # download does not leave a truncated file that looks complete forever.
    partial = dest_path.with_suffix(dest_path.suffix + ".part")
    try:
        with urllib.request.urlopen(url, timeout=60) as response, open(partial, "wb") as handle:
            shutil.copyfileobj(response, handle)
        os.replace(partial, dest_path)
    except Exception:
        if partial.exists():
            try:
                os.remove(partial)
            except OSError:
                pass
        raise


def _load_scene():
    download_if_missing("https://places2.csail.mit.edu/models_places365/resnet18_places365.pth.tar", PLACES_MODEL)
    download_if_missing("https://raw.githubusercontent.com/csailvision/places365/master/categories_places365.txt", PLACES_LABELS)

    scene_model = models.resnet18(weights=None, num_classes=365)
    checkpoint = torch.load(str(PLACES_MODEL), map_location="cpu", weights_only=True)
    scene_model.load_state_dict({k.replace("module.", ""): v for k, v in checkpoint["state_dict"].items()}, strict=False)
    scene_model.eval()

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


def get_face_app():
    return model_registry.get("faces")


def get_scene():
    return model_registry.get("scene")


def analyze_file(file_path, frame_interval=5):
    if not os.path.exists(file_path) or os.path.getsize(file_path) < 1024:
        return {}

    mime_type, _ = mimetypes.guess_type(file_path)
    if not mime_type:
        return {}
        
    if mime_type.startswith("image"):
        try:
            with Image.open(file_path) as test_img:
                test_img.verify()
        except Exception:
            return {}

    if db.has_been_processed(file_path):
        return {}

    metadata = {}
    if mime_type.startswith("image"):
        metadata = analyze_image(file_path)
    elif mime_type.startswith("video"):
        metadata = analyze_video(file_path, frame_interval)
    else:
        return {}

    if metadata:
        db.insert_metadata(file_path, metadata)

    return metadata

from PIL import Image, ImageOps
from database.db import insert_metadata, extract_gps

def analyze_image(image_path):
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
        # Convert to BGR for OpenCV/InsightFace
        image = cv2.cvtColor(np.array(pil_image), cv2.COLOR_RGB2BGR)
    except Exception as e:
        print(f"[WARN] Failed to load/rotate image {image_path}: {e}")
        return {}

    if image is None:
        return {}

    seen_labels = {}
    scene_scores = {}
    face_data = []

    # Pass 1: Global Features (Colors + Attributes)
    global_feats = global_features.analyze(image)
    colors = global_feats["colors"]
    # Blur, dark and similar are measured, not guessed, so they count as certain.
    object_scores = {attribute: 1.0 for attribute in global_feats["attributes"]}

    # Pass 2: YOLO Objects
    yolo = get_yolo()
    collect_detections(yolo(image, verbose=False, conf=0.1), object_scores)

    # Description-search embedding. Optional: never waits for the model, and
    # a failure here must not cost the photo its tags.
    embedding_record = None
    loaded_embedder = embeddings.image_model_if_ready()
    if loaded_embedder is not None:
        try:
            vector = embeddings.embed_image(image, loaded_embedder)
            embedding_record = {"model": loaded_embedder["name"], "frames": [(0.0, vector)]}
        except Exception as e:
            print(f"[EMBED WARN] Embedding failed for {os.path.basename(image_path)}: {e}")

    # Perceptual hash for stacking copies. Optional, like the embedding.
    perceptual_hash = None
    try:
        from analyzer import stacking
        perceptual_hash = stacking.phash(image)
    except Exception as e:
        print(f"[STACK WARN] Hash failed for {os.path.basename(image_path)}: {e}")

    # Faces
    face_results = extract_faces(image)
    for face_crop, embedding, bbox, det_score in face_results:
        identity = identify_face(face_crop, seen_labels, embedding)
        if identity:
            face_data.append({
                "label": identity,
                "box": bbox.tolist(),
                "confidence": float(det_score)
            })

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
        "faces": face_data,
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
    return metadata

def analyze_video(video_path, frame_interval=5):
    # No size or length cap. A skipped video gets no database row, so it would
    # vanish from the library entirely, and frames are read one at a time, so
    # memory does not grow with file size. Long videos just take longer.
    if not os.path.exists(video_path):
        return {}

    # Resolved once, before the try below, so a detector failure propagates
    # exactly as it does for images instead of being swallowed by the except
    # that also catches genuine per-video decode problems. This also stops
    # calling the registry once per frame.
    yolo = get_yolo()

    try:
        agg_objects = {}  # label -> best confidence across frames
        agg_colors = set()
        agg_text = set()
        agg_attributes = set()
        agg_faces = {} # label -> {box, confidence} (keep most confident per label)
        seen_labels = {}

        loaded_embedder = embeddings.image_model_if_ready()
        embedded_frames = []

        for sec, frame in iter_video_frames(video_path, frame_interval):
            if loaded_embedder is not None:
                try:
                    embedded_frames.append((float(sec), embeddings.embed_image(frame, loaded_embedder)))
                except Exception as e:
                    print(f"[EMBED WARN] Embedding failed for a frame of {os.path.basename(video_path)}: {e}")

            # Pass 1: Global Features
            feats = global_features.analyze(frame)
            agg_colors.update(feats["colors"])
            for attribute in feats["attributes"]:
                agg_objects[attribute] = 1.0

            # Pass 2: Objects
            collect_detections(yolo(frame, verbose=False, conf=0.1), agg_objects)

            # Faces
            face_results = extract_faces(frame)
            for face_crop, embedding, bbox, det_score in face_results:
                identity = identify_face(face_crop, seen_labels, embedding)
                if identity:
                    # For video, we take the best detection of a person
                    if identity not in agg_faces or det_score > agg_faces[identity]["confidence"]:
                        agg_faces[identity] = {
                            "label": identity,
                            "box": bbox.tolist(),
                            "confidence": float(det_score)
                        }

            # Pass 3: OCR
            agg_text.update(ocr_extractor.classify(image=frame))

        metadata = {
            "faces": list(agg_faces.values()),
            "objects": agg_objects,
            "object_model": DETECTOR_NAME,
            "scenes": [],
            "colors": list(agg_colors),
            "text": list(agg_text),
        }
        if embedded_frames:
            metadata["embeddings"] = {"model": loaded_embedder["name"], "frames": embedded_frames}
        return metadata
    except Exception as e:
        print(f"[ERROR] Video analysis failed: {e}")
        return {}

def identify_face(face_img, seen_labels=None, embedding=None):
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

    label = next_unnamed_label()
    identity_registry.replace(label, [embedding])
    if seen_labels is not None:
        seen_labels[label] = embedding
    save_identity(label, face_img, embedding=embedding)
    return label

def extract_faces(image):
    results = []
    detections = get_face_app().get(image)
    for face in detections:
        if face.det_score < FACE_CONFIDENCE: continue
        bbox = face.bbox.astype(int)
        x1, y1, x2, y2 = bbox
        face_crop = image[max(y1,0):y2, max(x1,0):x2]
        if face_crop.size == 0: continue
        results.append((face_crop, face.normed_embedding, bbox, face.det_score))
    return results

def process_file(file_path, move_to_permanent=False):
    abs_path = os.path.abspath(file_path)
    media_root = os.path.abspath(PERMANENT_MEDIA_DIR)
    moved_from = None

    if not abs_path.startswith(media_root):
        filename = os.path.basename(abs_path)
        rebased_path = os.path.join(media_root, filename)
        if os.path.exists(rebased_path):
            # Never overwrite something already in the library. Index what is
            # there and leave the incoming copy in staging for the user.
            if move_to_permanent:
                print(f"[SKIP] {filename} is already in the library; not overwriting.")
            abs_path = rebased_path
        elif move_to_permanent:
            # shutil.move rather than os.rename, because the staging directory
            # and the library can sit on different drives, where rename raises.
            shutil.move(abs_path, rebased_path)
            moved_from = abs_path
            abs_path = rebased_path
        else:
            print(f"[SKIP] Outside the media directory, not indexed: {abs_path}")
            return {}

    try:
        with activity.analysis_running():
            result = analyze_file(abs_path)
    except Exception:
        # Put the file back, or a model that failed to load would leave it in
        # the library with no database row and nothing to retry it.
        if moved_from is not None:
            try:
                shutil.move(abs_path, moved_from)
                print(f"[SKIP] Analysis failed, returned {os.path.basename(abs_path)} to staging.")
            except Exception as move_error:
                print(f"[ERROR] Could not return {abs_path} to staging: {move_error}")
        raise

    if result:
        # Custom tags for this photo. Best effort: a failure here
        # must never cost the photo its analysis.
        try:
            from analyzer import custom_tags
            media_id = db.media_id_for_path(abs_path)
            if media_id is not None:
                custom_tags.score_media(media_id)
        except Exception as e:
            print(f"[CUSTOM TAG WARN] Could not apply custom tags to {os.path.basename(abs_path)}: {e}")

        # Stacks. Best effort, like custom tags.
        try:
            from analyzer import stacking
            media_id = db.media_id_for_path(abs_path)
            if media_id is not None:
                stacking.link_media(media_id)
        except Exception as e:
            print(f"[STACK WARN] Could not link {os.path.basename(abs_path)}: {e}")

    if result:
        result["indexed_path"] = abs_path
    return result