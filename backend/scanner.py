### backend/scanner.py
import asyncio
import contextvars
import datetime
import threading
from backend.survey import look, survey
from database import folders, viewer

# How long to wait after startup before the first automatic sweep, and how
# often to repeat it afterwards.
SCAN_INITIAL_DELAY_SEC = 3600
SCAN_INTERVAL_SEC = 3600
# How often to check whether the folders are connected, and how long one may
# take to answer. A drive that sleeps needs some seconds to start.
WATCH_INTERVAL_SEC = 60
PATIENCE_SEC = 20

_requests = []  # (folder number or None for all, path to start at or None)
_worker = None
_folder_id = None
_done = _total = 0  # files of the running scan that need a closer look
_checks = {}  # folder number: the task that checks whether it is connected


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
    done would fail, and an upload would not be analyzed before the next scan.
    """
    from analyzer.registry import models
    waiting = models.analysis_loading()
    if waiting:
        print(f"[SCAN] Waiting for the models to load: {', '.join(waiting)}")
    while models.analysis_loading() and models.analysis_failure() is None:
        await asyncio.sleep(1)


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


def request_scan(folder_id=None, start=None):
    """Scan every folder, or one, or the part of it below `start`. One scan
    runs at a time, and what is waiting already is not added again. Call this
    on the event loop. Returns a task that ends when nothing is waiting."""
    global _worker
    if (folder_id, start) not in _requests:
        _requests.append((folder_id, start))
    if _worker is None or _worker.done():
        # A scan works for everyone, not for the one who asked for it.
        with viewer.seeing(None):
            _worker = asyncio.create_task(_work())
    return _worker


async def _work():
    while _requests:
        # Taken off first: a photo added from now on may need another scan.
        folder_id, start = _requests.pop(0)
        try:
            await scan_unprocessed(folder_id, start)
        except Exception as e:
            print(f"[SCAN ERROR] The scan failed: {e}")


def now_scanning():
    """The number of the folder being scanned, or None."""
    return _folder_id


def progress():
    """How many files the running scan has analyzed, of how many. The total is
    0 while it still looks for them. None when there is no scan."""
    if now_scanning() is None and not _requests and (_worker is None or _worker.done()):
        return None
    return {"done": _done, "total": _total}


def is_busy(folder_id):
    """Whether a folder is being scanned, or waits for it."""
    return folder_id == now_scanning() or any(waiting in (None, folder_id) for waiting, _start in list(_requests))


async def stop():
    """End the running scan, and forget the ones that wait."""
    _requests.clear()
    if _worker is not None and not _worker.done():
        _worker.cancel()
        await asyncio.gather(_worker, return_exceptions=True)


async def scan_unprocessed(folder_id=None, start=None):
    """Compare the folders with the library, then analyze what is new or
    changed. The first part needs no models, so photos that are gone or back
    are noticed even while the models download or cannot be loaded."""
    global _folder_id, _done, _total
    if folder_id is None:
        await asyncio.to_thread(_tidy_trash)
    listed = await asyncio.to_thread(folders.listed)
    if folder_id is not None:
        listed = [folder for folder in listed if folder.id == folder_id]
    elif not listed:
        print("[SCAN] No folder is listed yet.")
    try:
        waiting = []
        for folder in listed:
            _folder_id = folder.id
            try:
                found = await asyncio.to_thread(survey, folder, start)
            except Exception as e:
                print(f"[SCAN ERROR] Could not compare {folder.path} with the library: {e}")
                continue
            print(f"[SCAN] {folder.path}: {_summary(found)}")
            if found.new or found.changed:
                waiting.append((folder, found.new + found.changed))
        if waiting:
            _total = sum(len(paths) for _folder, paths in waiting)
            await _analyze(waiting)
    finally:
        _folder_id = None
        _done = _total = 0


def _tidy_trash(step=None):
    from backend import trash

    try:
        (step or trash.tidy)()
    except Exception as e:
        print(f"[TRASH] Could not tidy up: {e}")


_STATES = {folders.READY: "connected", folders.AWAY: "not connected", folders.EMPTY: "suddenly empty"}


def _summary(found):
    if found.state != folders.READY:
        return f"{_STATES[found.state]}, nothing was changed"
    counts = {"new": len(found.new), "changed": len(found.changed), "moved": found.moved, "missing": found.missing,
              "back": found.back, "only online": found.online_only}
    return ", ".join(f"{count} {name}" for name, count in counts.items() if count) or "nothing new"


async def _analyze(waiting):
    # Checked before the analyzer or backend.api is even imported, since those
    # imports pull in the rest of the app. Without the models that tag photos,
    # scanning anyway would mark real photos as processed with few or no tags,
    # and they would never be retried. Without the face models every file
    # would fail.
    global _folder_id
    from analyzer.registry import models, scan_refusal_message
    await wait_for_models()
    failed = models.analysis_failure()
    if failed is not None:
        print(f"[SCAN] {scan_refusal_message(*failed)}")
        return

    # Imported here because backend.api imports this module at startup.
    from backend.api import broadcast_new_media

    for folder, paths in waiting:
        _folder_id = folder.id
        if not await _analyze_folder(folder, paths, broadcast_new_media):
            return


async def _analyze_folder(folder, paths, broadcast_new_media):
    """Analyze files of one folder. False once a model has failed."""
    global _done
    from analyzer.registry import models, scan_refusal_message

    start_time = datetime.datetime.now()
    seen = added = 0
    results = await asyncio.to_thread(_analyze_files, _until_a_model_fails(paths))
    while True:
        # Re-checked before every file, not just once before the walk: a model
        # that fails partway through a long sweep must stop the rest of the
        # sweep too, or later files would be marked processed with no tags.
        failed = models.analysis_failure()
        if failed is not None:
            print(f"[SCAN] {scan_refusal_message(*failed)}")
            results.close()
            return False
        done = await asyncio.to_thread(next, results, None)
        if done is None:
            break
        path, result, error = done
        seen += 1
        _done += 1
        if error is not None:
            print(f"[SCAN ERROR] {path}: {error}")
            if not await asyncio.to_thread(folders.opens, folder.path):
                # The rest would fail too. It is scanned again once it is back.
                await asyncio.to_thread(folders.set_state, folder.id, folders.AWAY)
                print(f"[SCAN] {folder.path} is not connected any more.")
                await asyncio.to_thread(results.close)
                return True
        elif result:
            # Empty for a file that got into the library meanwhile.
            added += 1
            print(f"[SCAN] Added {path}")
            await broadcast_new_media(result.get("media_id"))
    elapsed = datetime.datetime.now() - start_time
    print(f"[SCAN] Completed {folder.path}: {seen} files, {added} new, in {format_elapsed(elapsed)}")
    return True


async def periodic_scan(initial_delay=SCAN_INITIAL_DELAY_SEC, interval_sec=SCAN_INTERVAL_SEC):
    await asyncio.sleep(initial_delay)
    while True:
        try:
            await asyncio.shield(request_scan())
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"[SCAN ERROR] Sweep failed: {e}")
        await asyncio.sleep(interval_sec)


async def watch_folders(interval_sec=WATCH_INTERVAL_SEC):
    """Notice folders that go away or come back, and scan the latter. Finish what
    was interrupted while a file was deleted or restored, too."""
    from backend import trash

    tidying = in_own_thread(_tidy_trash)
    while True:
        try:
            if tidying.done():  # it may wait for a drive that does not answer
                tidying = in_own_thread(_tidy_trash, trash.finish_interrupted)
            for folder in await asyncio.to_thread(folders.listed):
                if folder.id not in _checks or _checks[folder.id].done():
                    _checks[folder.id] = asyncio.create_task(_check(folder))
        except Exception as e:
            print(f"[SCAN ERROR] Could not check the folders: {e}")
        await asyncio.sleep(interval_sec)


async def _check(folder):
    before = folder.state
    try:
        looking = in_own_thread(look, folder)
        done, _ = await asyncio.wait([looking], timeout=PATIENCE_SEC)
        if not done and before == folders.READY:
            # Every page would wait for it just as long.
            before = folders.AWAY
            await asyncio.to_thread(folders.set_state, folder.id, before)
            print(f"[SCAN] {folder.path} does not answer.")
        state = await looking
        if state == before:
            return
        await asyncio.to_thread(folders.set_state, folder.id, state)
        print(f"[SCAN] {folder.path} is {_STATES[state]}.")
        if state == folders.READY:
            request_scan(folder.id)
    except Exception as e:
        print(f"[SCAN ERROR] Could not check {folder.path}: {e}")


def in_own_thread(function, *args):
    """Like asyncio.to_thread, for something that may hang: it takes no thread
    from the website, and does not hold up the end of the program."""
    loop, context = asyncio.get_running_loop(), contextvars.copy_context()
    future = loop.create_future()

    def finish(result, error):
        if not future.done():
            future.set_exception(error) if error else future.set_result(result)

    def run():
        try:
            outcome = context.run(function, *args), None
        except Exception as e:
            outcome = None, e
        try:
            loop.call_soon_threadsafe(finish, *outcome)
        except RuntimeError:
            pass  # SortaPix has ended meanwhile

    threading.Thread(target=run, daemon=True).start()
    return future
