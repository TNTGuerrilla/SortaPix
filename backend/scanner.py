### backend/scanner.py
import os
import asyncio
import datetime
from config import load_settings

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


async def scan_unprocessed():
    # Checked before backend.api is even imported, since that import pulls in
    # the rest of the app. Without the models that tag photos, scanning anyway
    # would mark real photos as processed with few or no tags, and they would
    # never be retried. Without the face models every file would fail.
    from analyzer.registry import models, scan_refusal_message
    await wait_for_models()
    failed = models.analysis_failure()
    if failed is not None:
        print(f"[SCAN] {scan_refusal_message(*failed)}")
        return

    # Imported here because backend.api imports this module at startup.
    from backend.api import process_upload

    # Re-read settings each sweep so a scan folder changed on the Settings
    # page takes effect without a restart.
    scan_dir = load_settings()["NETWORK_SCAN_DIR"]

    if not os.path.exists(scan_dir):
        print(f"[WARN] Scan path not found: {scan_dir}")
        return

    media_root = os.path.abspath(load_settings()["PERMANENT_MEDIA_DIR"])
    if not os.path.abspath(scan_dir).startswith(media_root):
        print(f"[SCAN WARN] {scan_dir} is outside the media directory {media_root}. "
              "Files found there are only indexed if a file of the same name already "
              "exists in the media directory.")

    print(f"[SCAN] Sweeping {scan_dir}")
    for root, _, files in os.walk(scan_dir):
        start_time = datetime.datetime.now()
        for file in files:
            # Re-checked before every file, not just once before the walk: a
            # detector that fails partway through a long sweep must stop the
            # rest of the sweep too, or later files would be marked processed
            # with no object tags.
            failed = models.analysis_failure()
            if failed is not None:
                print(f"[SCAN] {scan_refusal_message(*failed)}")
                return
            path = os.path.join(root, file)
            if os.path.isfile(path):
                await process_upload(path)
        elapsed = datetime.datetime.now() - start_time
        print(f"\n[SCAN] Completed {root} ({len(files)} files) in {format_elapsed(elapsed)}\n")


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
