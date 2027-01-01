### backend/scanner.py
import asyncio
import contextlib
import contextvars
import datetime
import threading
import time
from backend.scan_plan import Plan
from backend.survey import look, survey
from database import folders, viewer

# How long to wait after startup before the first automatic sweep, and how
# often to repeat it afterwards. The first comes soon, since it goes on with
# what a restart cut off.
SCAN_INITIAL_DELAY_SEC = 60
SCAN_INTERVAL_SEC = 3600
# How often to check whether the folders are connected, and how long one may
# take to answer. A drive that sleeps needs some seconds to start.
WATCH_INTERVAL_SEC = 60
PATIENCE_SEC = 20

_requests = []  # (folder number or None for all, path to start at or None)
_surveying = []  # the one of them that is being compared with the library
_surveyor = None  # the task that does it
_worker = None  # the task that analyzes what is new
_news = None  # set when that task has something to look at
_plan = Plan()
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


def _analyze_files(paths):
    # Importing the analyzer takes seconds the first time, so not on the event loop.
    from analyzer.categorize import process_files
    return process_files(paths)


def request_scan(folder_id=None, start=None):
    """Scan every folder, or one, or the part of it below `start`. What is
    waiting already is not added again. Folders are compared with the library
    one after another, and what is new in them is analyzed meanwhile. Call this
    on the event loop. Returns a task that ends when nothing is waiting."""
    global _worker, _surveyor, _news
    if (folder_id, start) not in _requests:
        _requests.append((folder_id, start))
    # A scan works for everyone, not for the one who asked for it.
    with viewer.seeing(None):
        if _worker is None or _worker.done():
            _news = asyncio.Event()
            _worker = asyncio.create_task(_analyze_what_is_found())
        if _surveyor is None or _surveyor.done():
            _surveyor = asyncio.create_task(_survey_requests(_plan, _news))
    return _worker


async def scan_unprocessed(folder_id=None, start=None):
    """The same, until it is done."""
    await request_scan(folder_id, start)


def progress():
    """How far the scan is, see scan_plan.py. None when there is none."""
    if not _requests and (_worker is None or _worker.done()):
        return None
    return _plan.overview()


def is_busy(folder_id):
    """Whether a folder is being scanned, or waits for it."""
    asked = [*_requests, *_surveying]
    return any(waiting in (None, folder_id) for waiting, _start in asked) or _plan.is_open(folder_id)


def waiting_in_each(paths):
    """How much the scan will add to each folder, see Plan.waiting_in_each()."""
    return _plan.waiting_in_each(paths)


def leave_out(path):
    """Do not analyze what is in a folder, as it is not wanted any more."""
    _plan.leave_out(path)


async def stop():
    """End the running scan, and forget the ones that wait."""
    _requests.clear()
    running = [task for task in (_worker, _surveyor) if task is not None and not task.done()]
    for task in running:
        task.cancel()
    await asyncio.gather(*running, return_exceptions=True)


async def _survey_requests(plan, news):
    """Compare folders with the library, which needs no models. So photos that
    are gone or back are noticed even while the models download or cannot be
    loaded."""
    try:
        while _requests:
            # Taken off first: a photo added from now on may need another scan.
            _surveying[:] = [_requests.pop(0)]
            try:
                await _survey(*_surveying[0], plan, news)
            except Exception as e:
                print(f"[SCAN ERROR] The scan failed: {e}")
    finally:
        _surveying.clear()
        news.set()


async def _survey(folder_id, start, plan, news):
    if folder_id is None:
        await asyncio.to_thread(_tidy_trash)
    listed = await asyncio.to_thread(folders.listed)
    if folder_id is not None:
        listed = [folder for folder in listed if folder.id == folder_id]
    elif not listed:
        print("[SCAN] No folder is listed yet.")
    for folder in listed:
        plan.begin(folder.id, folder.path)
    loop = asyncio.get_running_loop()
    for folder in listed:
        def found(files, changed=False, folder_id=folder.id):
            if files:
                plan.add(folder_id, files, changed)
                with contextlib.suppress(RuntimeError):  # SortaPix has ended meanwhile
                    loop.call_soon_threadsafe(news.set)

        try:
            plan.begin(folder.id, folder.path)  # again, as others may have taken hours
            result = await asyncio.to_thread(survey, folder, start, found)
            print(f"[SCAN] {folder.path}: {_summary(result)}")
        except Exception as e:
            print(f"[SCAN ERROR] Could not compare {folder.path} with the library: {e}")
        finally:
            plan.counted(folder.id)


async def _analyze_what_is_found():
    global _plan
    news = _news
    try:
        while True:
            news.clear()
            folder = _plan.next_folder()
            if folder is not None:
                try:
                    if not await _analyze(*folder):
                        _plan.give_up()
                except Exception as e:
                    print(f"[SCAN ERROR] The analysis of {folder[1]} failed: {e}")
                    _plan.drop(folder[0])
            elif _requests or _surveying:
                await news.wait()
            else:
                return
    finally:
        _plan = Plan()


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


async def _analyze(folder_id, path):
    """Analyze what waits in a folder. False if a model has failed."""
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
        return False

    # Imported here because backend.api imports this module at startup.
    from backend.api import broadcast_new_media

    return await _analyze_folder(folder_id, path, _waiting_files(_plan, folder_id), broadcast_new_media)


def _waiting_files(plan, folder_id):
    """The files that wait now. Not those that are still to be found, as the
    analysis would keep what it has done to itself until then."""
    from analyzer.registry import models
    while models.analysis_failure() is None and (path := plan.take(folder_id)) is not None:
        yield path


async def _analyze_folder(folder_id, folder_path, paths, broadcast_new_media):
    """Analyze files of one folder. False once a model has failed."""
    from analyzer.registry import models, scan_refusal_message

    start_time = datetime.datetime.now()
    seen = added = 0
    results = await asyncio.to_thread(_analyze_files, paths)
    while True:
        # Re-checked before every file, not just once before the walk: a model
        # that fails partway through a long sweep must stop the rest of the
        # sweep too, or later files would be marked processed with no tags.
        failed = models.analysis_failure()
        if failed is not None:
            print(f"[SCAN] {scan_refusal_message(*failed)}")
            results.close()
            return False
        asked = time.monotonic()
        done = await asyncio.to_thread(next, results, None)
        if done is None:
            break
        path, result, error = done
        seen += 1
        _plan.finished(folder_id, path, time.monotonic() - asked if result or error else None)
        if error is not None:
            print(f"[SCAN ERROR] {path}: {error}")
        # Empty for a file that is gone, or got into the library meanwhile.
        if not result and not await asyncio.to_thread(folders.opens, folder_path):
            # The rest would fail too. It is scanned again once it is back.
            await asyncio.to_thread(folders.set_state, folder_id, folders.AWAY)
            print(f"[SCAN] {folder_path} is not connected any more.")
            await asyncio.to_thread(results.close)
            _plan.drop(folder_id)
            return True
        if result and error is None:
            added += 1
            print(f"[SCAN] Added {path}")
            await broadcast_new_media(result.get("media_id"))
    elapsed = datetime.datetime.now() - start_time
    print(f"[SCAN] Completed {folder_path}: {seen} files, {added} new, in {format_elapsed(elapsed)}")
    return True


async def periodic_scan(initial_delay=SCAN_INITIAL_DELAY_SEC, interval_sec=SCAN_INTERVAL_SEC):
    from backend import first_start

    await asyncio.sleep(initial_delay)
    while True:
        try:
            # Until then, someone is still choosing the folders.
            if await asyncio.to_thread(first_start.finished):
                await asyncio.shield(scan_unprocessed())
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
