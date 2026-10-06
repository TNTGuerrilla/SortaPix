"""Find media that are the same shot and keep their links current.

Copies (resized, re-saved, lightly edited) are found by a perceptual hash at
any time gap. Bursts and crops are found by the SigLIP 2 embeddings, only
between photos taken close together. Videos link only to videos whose every
sampled frame matches.
"""
import os
import threading

import cv2
import numpy as np

from analyzer.media_frames import is_video_path, load_oriented_bgr
from database import db, stack_store

# True copies typically differ by a Hamming distance of 1 or 2, while
# unrelated photos rarely come closer than about 10. True bursts typically
# score a cosine above 0.96, and unrelated photos taken within the time gap
# rarely reach 0.94.
COPY_MAX_DISTANCE = 6        # Hamming distance between 64-bit pHashes
# On a large library, an unrelated pair eventually falls within
# COPY_MAX_DISTANCE by chance. True copies score a cosine of about 0.999, so
# this only guards against pHash collisions.
COPY_MIN_COSINE = 0.98
BURST_MIN_COSINE = 0.95      # SigLIP 2 cosine between two photos
BURST_MAX_SECONDS = 10.0     # taken at most this far apart

HASH_BATCH = 16

# Photos whose hash could not be computed this run; skipped until restart,
# so one unreadable file is not decoded every round.
_failed_hash_ids = set()

# cv2.img_hash.pHash is the stateless free function, used when the installed
# OpenCV has it. Otherwise a PHash instance is kept per thread: the class
# writes member buffers with the GIL released during compute, so one shared
# instance is a data race between the upload analysis workers and the
# indexer worker.
_PHASH_FUNC = getattr(cv2.img_hash, "pHash", None)
_thread_hasher = threading.local()


def current_model():
    """The loaded image tower's name, or None. Never the live setting: a
    Settings change takes effect only after a restart."""
    from analyzer import embeddings
    loaded = embeddings.image_model_if_ready()
    return loaded["name"] if loaded else None


def image_tower_pending():
    """True while description search is on but its image tower has neither
    loaded nor failed. Linking then waits: without embeddings a copy link
    would skip the COPY_MIN_COSINE guard. The indexer links each media once
    it embeds it, and maintenance links the rest once the tower is ready. A
    failed tower never loads this run, so linking falls back to hash only."""
    from analyzer import embeddings
    if embeddings.active_model_name() is None or current_model() is not None:
        return False
    return embeddings.image_model_failure() is None


def phash(image_bgr):
    """64-bit perceptual hash as a signed integer (fits SQLite INTEGER).

    Thread-safe: uses the stateless cv2.img_hash.pHash free function when
    available, otherwise a PHash instance kept per thread.
    """
    if _PHASH_FUNC is not None:
        raw = _PHASH_FUNC(image_bgr)
    else:
        hasher = getattr(_thread_hasher, "instance", None)
        if hasher is None:
            hasher = cv2.img_hash.PHash_create()
            _thread_hasher.instance = hasher
        raw = hasher.compute(image_bgr)
    digest = np.asarray(raw, dtype=np.uint8).reshape(-1)[:8]
    return int.from_bytes(bytes(digest), "big", signed=True)


def hamming_many(value, values):
    values = np.asarray(values, dtype=np.int64)
    return np.bitwise_count((values ^ np.int64(value)).view(np.uint64)).astype(np.int64)


def is_video(path):
    return is_video_path(path)


def _other_first_frame(media_id, model):
    """The first-frame embedding of another media for model, or None when it
    has none."""
    _ids, _secs, theirs = db.load_media_embeddings(media_id, model)
    if theirs is None or not len(theirs):
        return None
    return theirs[0].astype(np.float32)


def find_links(media_id, model):
    """[(other id, kind, score)] for one media, or None when it is gone."""
    info = stack_store.media_info(media_id)
    if info is None:
        return None
    video = is_video(info["path"])
    links = {}

    mine = None
    if model is not None:
        _ids, _secs, mine = db.load_media_embeddings(media_id, model)
        if mine is not None and len(mine):
            mine = mine.astype(np.float32)
        else:
            mine = None

    if not video and info["hash"] is not None:
        ids, hashes = stack_store.photo_hashes()
        if len(ids):
            for other, distance in zip(ids.tolist(), hamming_many(info["hash"], hashes).tolist()):
                if other != media_id and distance <= COPY_MAX_DISTANCE:
                    if mine is not None:
                        theirs = _other_first_frame(other, model)
                        if theirs is not None:
                            cosine = float(theirs @ mine[0])
                            if cosine < COPY_MIN_COSINE:
                                continue
                    links[other] = ("copy", 1.0 - distance / 64.0)

    if mine is not None:
        if video:
            # A short video matches the frame count of every photo, so drop
            # photos by path before loading any frames.
            candidates = [other for other, path in
                          stack_store.videos_with_frame_count(model, len(mine), media_id)
                          if is_video(path)]
            for other, theirs in stack_store.frames_for(candidates, model).items():
                if len(theirs) != len(mine):
                    continue
                worst = float(np.min(np.sum(mine * theirs, axis=1)))
                if worst >= BURST_MIN_COSINE:
                    links.setdefault(other, ("copy", worst))
        else:
            for other, path in stack_store.media_near_time(info["modified"], BURST_MAX_SECONDS, media_id):
                if other in links or is_video(path):
                    continue
                theirs = _other_first_frame(other, model)
                if theirs is None:
                    continue
                cosine = float(theirs @ mine[0])
                if cosine >= BURST_MIN_COSINE:
                    links[other] = ("burst", cosine)
    return [(other, kind, score) for other, (kind, score) in links.items()]


_UNSET = object()


def link_media(media_id, model=_UNSET):
    """Recompute one media's automatic links. False when it is gone, or
    when no model was given and the image tower is still loading (the media
    stays unlinked, so the indexer or maintenance links it later)."""
    if model is _UNSET:
        model = current_model()
        if model is None and image_tower_pending():
            # A media re-analysed while the tower loads may already have
            # been linked before; clear its mark so it is not skipped
            # forever once the tower is ready or has failed.
            stack_store.mark_unlinked(media_id)
            return False
    links = find_links(media_id, model)
    if links is None:
        return False
    return stack_store.replace_auto_links(media_id, links, model)


def maintain(library_ready, batch=HASH_BATCH):
    """One background round. Returns how many media were handled.

    Hashes photos that have none (and links them), links media never
    linked, and after a model change, once the library is re-embedded,
    relinks media under the new model and then drops the old burst links.
    """
    model = current_model()
    if model is None and image_tower_pending():
        return 0
    done = 0
    for media_id, rel_path in stack_store.photos_missing_hash(batch + len(_failed_hash_ids)):
        if done >= batch:
            break
        if media_id in _failed_hash_ids:
            continue
        try:
            value = phash(load_oriented_bgr(os.path.join(db.PERMANENT_MEDIA_DIR, rel_path)))
        except Exception as e:
            print(f"[STACK WARN] Could not hash {rel_path}: {e}")
            _failed_hash_ids.add(media_id)
            link_media(media_id, model)
            done += 1
            continue
        stack_store.set_hash(media_id, value)
        link_media(media_id, model)
        done += 1
    for media_id in stack_store.media_needing_link(model, library_ready, max(0, batch - done)):
        link_media(media_id, model)
        done += 1
    if model is not None and library_ready and not stack_store.media_needing_link(model, True, 1):
        dropped = stack_store.drop_burst_links_except(model)
        if dropped:
            print(f"[STACK] Dropped {dropped} burst link(s) from a previous model.")
    return done
