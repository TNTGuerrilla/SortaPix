"""Embed media that has no embedding for the current model, in the background.

Only the embedding runs: no faces, detector, or OCR. A round is skipped while a
scan or upload is being analyzed, so the indexer never competes with indexing.
"""
import asyncio
import mimetypes
import os
import sqlite3
import threading

import config
from analyzer import activity, embeddings
from analyzer.media_frames import iter_video_frames, load_oriented_bgr
from database import db

INTERVAL_SEC = 30      # idle poll when nothing is waiting
BUSY_PAUSE_SEC = 1     # pause between batches while work remains
BATCH_SIZE = 8
VIDEO_FRAME_INTERVAL = 5  # matches analyze_video's default sampling

# Media that failed to embed this run. Skipped until restart, so one bad file
# cannot make every round retry it.
_failed_ids = set()


class Interrupted(Exception):
    """Shutdown or a new analysis arrived while a video was being embedded."""


def frames_for(path, embed, should_stop=lambda: False):
    """[(second, vector)] for one media file, sampled like analysis samples it.

    A long video can take minutes, so should_stop() is checked between frames
    and raises Interrupted when it returns True.
    """
    mime, _ = mimetypes.guess_type(path)
    if mime and mime.startswith("video"):
        frames = []
        for sec, frame in iter_video_frames(path, VIDEO_FRAME_INTERVAL):
            if should_stop():
                raise Interrupted
            frames.append((float(sec), embed(frame)))
        return frames
    return [(0.0, embed(load_oriented_bgr(path)))]


def index_batch(limit=BATCH_SIZE, media_root=None, stop=None):
    """Embed up to `limit` media items. Returns how many were embedded.

    Stops early, between items or between video frames, once `stop` (a
    threading.Event) is set or an analysis starts. An item interrupted
    mid-video is neither stored nor marked failed, so it is retried later.

    Uses the loaded image tower's own name as the model, never the live
    setting: a Settings change takes effect only after a restart, so storing
    under the new name while still embedding with the old model would mislabel
    the vectors.
    """
    if embeddings.active_model_name() is None or activity.is_busy():
        return 0
    loaded = embeddings.image_model_if_ready()
    if loaded is None:
        return 0
    model = loaded["name"]

    def should_stop():
        return (stop is not None and stop.is_set()) or activity.is_busy()

    root = media_root or config.PERMANENT_MEDIA_DIR
    embedded = 0
    for media_id, rel_path in db.media_missing_embeddings(model, limit + len(_failed_ids)):
        if embedded >= limit or should_stop():
            break
        if media_id in _failed_ids:
            continue
        try:
            frames = frames_for(os.path.join(root, rel_path),
                                lambda frame: embeddings.embed_image(frame, loaded), should_stop)
        except Interrupted:
            break
        except Exception as e:
            print(f"[EMBED WARN] Could not embed {rel_path}: {e}")
            _failed_ids.add(media_id)
            continue
        if not frames:
            print(f"[EMBED WARN] No readable frames in {rel_path}")
            _failed_ids.add(media_id)
            continue
        try:
            db.store_embeddings_by_id(media_id, model, frames)
        except sqlite3.IntegrityError:
            # Deleted while it was being embedded: nothing to store, and not
            # a failure worth reporting.
            continue
        except sqlite3.OperationalError as e:
            # Likely a write lock held by a scan or upload in progress. Not the
            # media's fault, so it stays eligible for the next round rather
            # than going into _failed_ids; stop this batch and try again soon.
            print(f"[EMBED WARN] Database busy while storing {rel_path}: {e}")
            break
        embedded += 1
        try:
            from analyzer import custom_tags
            custom_tags.score_media(media_id)
        except Exception as e:
            print(f"[CUSTOM TAG WARN] Could not apply custom tags to {rel_path}: {e}")
        try:
            from analyzer import stacking
            stacking.link_media(media_id, model)
        except Exception as e:
            print(f"[STACK WARN] Could not link {rel_path}: {e}")
    return embedded


async def _drop_other_models():
    """Delete rows from a previous model. True once done; False to retry later.

    Keeps the loaded model's rows, never the live setting's: a retry can run
    after a Settings change that takes effect only at the next restart.
    """
    try:
        removed = await asyncio.to_thread(db.delete_embeddings_except, embeddings.active_model_name())
    except Exception as e:
        print(f"[EMBED WARN] Could not remove embeddings from a previous model; will retry: {e}")
        return False
    if removed:
        print(f"[EMBED] Removed {removed} embedding row(s) from a previous model.")
    return True


async def run_indexer():
    # Set when this task is cancelled (lifespan shutdown), so a worker thread
    # in the middle of a long video stops at its next frame instead of holding
    # up Ctrl-C.
    stop = threading.Event()
    try:
        cleaned = False
        while True:
            stacked = 0
            if not cleaned:
                cleaned = await _drop_other_models()
            try:
                done = await asyncio.to_thread(index_batch, stop=stop)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"[EMBED ERROR] Indexer round failed: {e}")
                done = 0
            if not activity.is_busy():
                try:
                    ready = await asyncio.to_thread(fully_indexed)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    print(f"[EMBED WARN] Could not check indexing progress: {e}")
                    ready = False
                try:
                    from analyzer import custom_tags
                    await asyncio.to_thread(custom_tags.maintain, ready)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    print(f"[CUSTOM TAG WARN] Custom tag maintenance failed: {e}")
                try:
                    from analyzer import stacking
                    stacked = await asyncio.to_thread(stacking.maintain, ready)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    print(f"[STACK WARN] Stack maintenance failed: {e}")
            await asyncio.sleep(BUSY_PAUSE_SEC if (done or stacked) else INTERVAL_SEC)
    finally:
        stop.set()


def _progress(model):
    """(embedded, embeddable) media counts for `model`.

    Media that failed to embed this run (unreadable, or a video too short to
    sample) will not be indexed before a restart, so they are not counted as
    waiting; otherwise the status line would never go away. list() takes a
    snapshot in one step, since the indexer thread may be adding to the set.
    """
    indexed, total = db.embedding_counts(model)
    unembeddable = len(db.media_paths_by_id(list(_failed_ids)))
    return indexed, max(indexed, total - unembeddable)


def fully_indexed():
    """True when every media item that can be embedded has been, for the
    loaded model. Custom tag maintenance waits for this after a model change."""
    model = embeddings.active_model_name()
    if model is None:
        return False
    indexed, total = _progress(model)
    return indexed >= total


def status():
    model = embeddings.active_model_name()
    if model is None:
        return {"enabled": False}
    indexed, total = _progress(model)
    error = embeddings.image_model_failure() or embeddings.text_model_error()
    return {"enabled": True, "model": model, "indexed": indexed, "total": total,
            "error": str(error) if error else None,
            "starting": embeddings.text_model_loading()}
