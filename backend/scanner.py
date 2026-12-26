### backend/scanner.py
import os
import asyncio
import datetime
from database import folders

# How long to wait after startup before the first automatic sweep, and how
# often to repeat it afterwards.
SCAN_INITIAL_DELAY_SEC = 3600
SCAN_INTERVAL_SEC = 3600


def format_elapsed(elapsed):
    total_seconds = elapsed.total_seconds()
    hours = int(total_seconds // 3600)
    minutes = int((total_seconds % 3600) // 60)
    seconds = int(total_seconds % 60)
    milliseconds = elapsed.microseconds // 1000
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}:{milliseconds:03d}"


async def wait_for_models():
    """Wait until the models that analysis needs have loaded, or one failed.

    The first start downloads more than a gigabyte. A file tried before that is
    done would fail, and an upload would then stay in staging unindexed.
    """
    from analyzer.registry import models
    waiting = models.analysis_loading()
    if waiting:
        print(f"[SCAN] Waiting for the models to load: {', '.join(waiting)}")
    while models.analysis_loading() and models.analysis_failure() is None:
        await asyncio.sleep(1)


def _files_in(folder):
    rules = folders.rules()
    for root, _, files in os.walk(folder):
        for file in files:
            path = os.path.join(root, file)
            if rules.included(path) and os.path.isfile(path):
                yield path


def _until_a_model_fails(paths):
    from analyzer.registry import models
    for path in paths:
        if models.analysis_failure() is not None:
            return
        yield path


def _analyze_files(paths):
    # Importing the analyzer takes seconds the first time, so not on the event loop.
    from analyzer.categorize import process_files
    return process_files(paths)


async def scan_unprocessed():
    # Checked before the analyzer or backend.api is even imported, since those
    # imports pull in the rest of the app. Without the models that tag photos,
    # scanning anyway would mark real photos as processed with few or no tags,
    # and they would never be retried. Without the face models every file
    # would fail.
    from analyzer.registry import models, scan_refusal_message
    await wait_for_models()
    failed = models.analysis_failure()
    if failed is not None:
        print(f"[SCAN] {scan_refusal_message(*failed)}")
        return

    # Imported here because backend.api imports this module at startup.
    from backend.api import broadcast_new_media

    listed = await asyncio.to_thread(folders.listed)
    if not listed:
        print("[SCAN] No folder is listed yet.")
    for folder in listed:
        if not await _scan(folder, broadcast_new_media):
            return


async def _scan(folder, broadcast_new_media):
    """Analyze what is new in one folder. False once a model has failed."""
    from analyzer.registry import models, scan_refusal_message

    scan_dir = folder.path
    if not await asyncio.to_thread(os.path.isdir, scan_dir):
        print(f"[WARN] Folder not found: {scan_dir}")
        return True

    print(f"[SCAN] Sweeping {scan_dir}")
    start_time = datetime.datetime.now()
    seen = added = 0
    results = await asyncio.to_thread(_analyze_files, _until_a_model_fails(_files_in(scan_dir)))
    while True:
        # Re-checked before every file, not just once before the walk: a model
        # that fails partway through a long sweep must stop the rest of the
        # sweep too, or later files would be marked processed with no tags.
        failed = models.analysis_failure()
        if failed is not None:
            print(f"[SCAN] {scan_refusal_message(*failed)}")
            results.close()
            return False
        # The folders are walked in here too, which can be slow on a network drive.
        done = await asyncio.to_thread(next, results, None)
        if done is None:
            break
        path, result, error = done
        seen += 1
        if error is not None:
            print(f"[SCAN ERROR] {path}: {error}")
        elif result:
            # Files already in the library give an empty result. Announcing
            # those would send the whole library out again on every sweep.
            added += 1
            print(f"[SCAN] Added {path}")
            await broadcast_new_media(result.get("indexed_path", path))
    elapsed = datetime.datetime.now() - start_time
    print(f"[SCAN] Completed {scan_dir}: {seen} files, {added} new, in {format_elapsed(elapsed)}")
    return True


async def periodic_scan(initial_delay=SCAN_INITIAL_DELAY_SEC, interval_sec=SCAN_INTERVAL_SEC):
    await asyncio.sleep(initial_delay)
    while True:
        try:
            await scan_unprocessed()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"[SCAN ERROR] Sweep failed: {e}")
        await asyncio.sleep(interval_sec)
