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


async def scan_unprocessed():
    # Checked before backend.api is even imported, since that import pulls in
    # the rest of the app. A detector that could not encode its vocabulary
    # detects nothing, so scanning anyway would mark real photos as processed
    # with no object tags, and they would never be retried.
    from analyzer.registry import models
    try:
        detector_failure = models.failure("yolo")
    except KeyError:
        # analyzer.categorize has not been imported yet, so "yolo" is not
        # registered. That is not the same as having failed.
        detector_failure = None
    if detector_failure is not None:
        print(f"[SCAN] Detector unavailable, not scanning: {detector_failure}")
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
            detector_failure = models.failure("yolo")
            if detector_failure is not None:
                print(f"[SCAN] Detector unavailable, not scanning: {detector_failure}")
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
