### backend/api.py
import os
import re
import json
import math
import time
import shutil
import asyncio
import itertools
import threading
import cv2
from PIL import Image
from PIL.ExifTags import TAGS
from functools import lru_cache
from urllib.parse import quote, urlsplit
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, FileResponse, RedirectResponse, Response, JSONResponse
from fastapi import FastAPI, File, UploadFile, Form, Request, WebSocket, WebSocketDisconnect, Query, HTTPException, Depends
from starlette.background import BackgroundTasks
from starlette.datastructures import Headers
from database import db, folders, photos, viewer
from utils import face_sources, previews, tag_policy
import config
from config import settings, save_settings, PEOPLE_DIR
from utils.fingerprint import fingerprint
from utils.image import (UNSTORABLE_CHARACTERS, bare_label, ensure_people_folder, path_inside,
                         read_identity_embedding, read_photo, safe_label, write_crop)
import launcher
from backend import (auth, first_start, folders as folders_page, from_icon, gallery, host_link, login, places, profile, progress, setup,
                     updates, users)
from backend.hosts import KnownHostsOnly, parse_hosts
from backend.pages import templates
from backend import hidden, scanner, trash
from backend.scanner import periodic_scan, wait_for_models
from analyzer.media_frames import is_supported_media
from analyzer.registry import analysis_unavailable_message, models

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Run before startup
    if not os.path.exists(db.DB_PATH):
        print("[DB INIT] metadata.db not found. Creating...")
    db.init_db()  # Always safe to call
    if launcher.trying:
        yield
        return
    if not first_start.finished() and not launcher.has_screen():
        print("[SETUP] SortaPix is not set up yet. For a link to do that from another device, run: python main_web.py --link")
    from_icon.loop = asyncio.get_running_loop()
    threading.Thread(target=updates.clean_up, name="update-leftovers", daemon=True).start()

    # Warming happens on a background thread. Importing analyzer.categorize
    # costs about four seconds of library imports (torch, torchvision,
    # ultralytics) even though the model loading itself is already
    # backgrounded, and doing that here would block the server from binding.
    # Nothing depends on this finishing: anything that needs a model imports
    # analyzer.categorize itself, and the registry starts the loaders on
    # demand.
    # Set at shutdown, so a text tower preload still waiting for the image
    # tower gives up instead of starting a load as the app exits.
    preload_stop = threading.Event()

    def warm_models():
        import analyzer.categorize  # noqa: F401 - importing registers the loaders
        from analyzer import embeddings
        from analyzer.registry import models

        models.start()
        # The text tower is needed only for description search, but its load
        # takes seconds to a minute; starting it once the image tower is ready
        # means a search almost never finds it still loading.
        embeddings.preload_text_model(preload_stop)

    threading.Thread(target=warm_models, name="warm-models", daemon=True).start()
    print("[MODEL] Warming models in the background.")

    # Started here rather than in main_web.py, because uvicorn.run() installs
    # its own event loop and any task scheduled before it is discarded.
    scan_task = asyncio.create_task(periodic_scan())
    print("[SCAN] Periodic scan scheduled.")

    from backend.embedding_indexer import run_indexer
    indexer_task = asyncio.create_task(run_indexer())
    print("[EMBED] Background embedding indexer scheduled.")
    update_task = asyncio.create_task(updates.check_weekly())
    watch_task = asyncio.create_task(scanner.watch_folders())

    try:
        yield
    finally:
        preload_stop.set()
        update_task.cancel()
        watch_task.cancel()
        scan_task.cancel()
        try:
            await scan_task
        except asyncio.CancelledError:
            pass
        except Exception as e:
            print(f"[SCAN ERROR] Background scan ended with an error: {e}")
        await scanner.stop()

        indexer_task.cancel()
        try:
            await indexer_task
        except asyncio.CancelledError:
            pass
        except Exception as e:
            print(f"[EMBED ERROR] Indexer ended with an error: {e}")

app = FastAPI(lifespan=lifespan)

# Middleware added later runs earlier, so these are the last checks of all.
app.add_middleware(first_start.SetUpFirst)
app.add_middleware(auth.LoginRequired)
app.include_router(login.router)
app.include_router(setup.router)
app.include_router(profile.router)
app.include_router(updates.router)
app.include_router(progress.router)
app.include_router(hidden.router)
app.include_router(folders_page.router)
app.include_router(host_link.router)
app.add_exception_handler(host_link.NotOnHost, host_link.refuse)


def _from_another_site(request):
    """Whether a browser sent this request for another site's page. Programs
    other than browsers send neither header."""
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        return site not in ("same-origin", "none")
    # Browsers leave Sec-Fetch-Site out on plain HTTP, except to localhost.
    origin = request.headers.get("origin")
    return origin is not None and urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower()


@app.middleware("http")
async def refuse_changes_from_other_sites(request: Request, call_next):
    """A page on any site can submit a form or an upload to this address from
    the browser of someone on this network, so refuse those that change
    something."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and _from_another_site(request):
        return JSONResponse({"error": "Changes can only be made from SortaPix itself."}, status_code=403)
    return await call_next(request)


# Added last, so it runs before everything else.
app.add_middleware(KnownHostsOnly)

ensure_people_folder()


# Configuration

# Setup static and templates
class PublicFiles(StaticFiles):
    """The files of the pages. Not the previews, which are kept in the same
    folder: only the routes know which photos may be seen."""

    def lookup_path(self, path):
        found, facts = super().lookup_path(path)
        # The first is where they are by default. Changing that leaves the old ones.
        if found and any(path_inside(os.path.realpath(folder), os.path.realpath(found))
                         for folder in ("static/thumbs", config.THUMBNAIL_DIR)):
            return "", None
        return found, facts

    async def get_response(self, path, scope):
        answer = await super().get_response(path, scope)
        # Pages ask for a script or style by its version, see files_version().
        version = scope["query_string"].startswith(b"v=") and answer.status_code in (200, 304)
        answer.headers["cache-control"] = "max-age=31536000, immutable" if version else "no-cache"
        return answer


app.mount("/static", PublicFiles(directory="static"), name="static")


active_connections = []

# Shown where there is no picture.
PLACEHOLDER = "static/placeholder.svg"


@app.get("/", response_class=HTMLResponse, name="homepage")
def homepage(request: Request):
    if not first_start.finished():
        return RedirectResponse("/setup", status_code=303, headers={"cache-control": "no-store"})
    grouped_results = gallery.home_groups(50, 0)
    return templates.TemplateResponse(request, "index.html", {
        "request": request,
        "grouped_results": grouped_results,
        "has_folders": bool(folders.listed()),
    })

def _upload_name(filename):
    """The file name to store an upload under, without any folders the client
    sent, or None when it does not name a photo or video."""
    name = re.split(r"[/\\]", filename or "")[-1]
    name = UNSTORABLE_CHARACTERS.sub("_", name).strip()
    return name if is_supported_media(name) else None


def _store_upload(folder, name, source, size):
    """Save an upload in a folder and return its path. A name that is taken
    gets a number, so no file is ever replaced."""
    stem, ending = os.path.splitext(name)
    for number in itertools.count(2):
        path = os.path.join(folder, name)
        try:
            target = open(path, "xb")  # fails if it exists, also when two come at once
            break
        except FileExistsError:
            name = f"{stem} ({number}){ending}"
    try:
        with target:
            shutil.copyfileobj(source, target)
        if os.path.getsize(path) != size:
            raise OSError("only a part of it arrived")
    except OSError:
        os.remove(path)
        raise
    return path


def _uploads_folder():
    """(where to save an upload, None), or (None, why that is not possible)."""
    try:
        place = folders.uploads_folder(create=True)
    except OSError as e:
        return None, (f"The folder for uploads, {folders.uploads_folder()}, could not be made "
                      f"({e.strerror or e}). Choose another one on the Folders page.")
    folder = folders.folder_for(place)
    # Making a folder on a drive that is gone would put it somewhere else.
    if folder.state != folders.READY or not folders.opens(folder.path):
        return None, f"New uploads go to {folder.path}, which is not connected. Nothing was uploaded."
    return place, None


@app.post("/upload")
def upload_file(background_tasks: BackgroundTasks, file: UploadFile = File(...)):
    # Without the models its analysis would fail and it would never appear.
    failed = models.analysis_failure()
    if failed is not None:
        return JSONResponse({"error": analysis_unavailable_message(*failed)}, status_code=503)

    filename = _upload_name(file.filename)
    if filename is None:
        return JSONResponse({"error": "Only photos and videos can be uploaded."}, status_code=400)
    folder, problem = _uploads_folder()
    if folder is None:
        return JSONResponse({"error": problem}, status_code=503)
    try:
        os.makedirs(folder, exist_ok=True)
        path = _store_upload(folder, filename, file.file, file.size)
    except OSError as e:
        return JSONResponse({"error": f"This could not be saved in {folder}: {e.strerror or e}"}, status_code=507)
    # If this never happens, the next scan finds the file.
    background_tasks.add_task(process_upload, path)
    return {"status": "upload received", "filename": os.path.basename(path)}

# Uploads mostly wait here for their turn to be analyzed. Apart from asyncio's
# own threads, which pages of the website need.
_upload_threads = ThreadPoolExecutor(32, thread_name_prefix="upload")


def _analyze_on_worker(filepath):
    """Import and run the analyzer, off the event loop.

    Importing analyzer.categorize costs about four seconds of library loading
    the first time. Doing that in the coroutine body would stall every other
    request during the startup window, before the warm-up thread has finished.
    """
    from analyzer.categorize import process_file

    return process_file(filepath)

def _learn_on_worker(label, image_path, box, cast_int=False, check_image=False, source=None):
    """Decode the photo, crop the face, and run learn_face, off the event loop.

    Importing analyzer.categorize is expensive on first use, for the same
    reason as _analyze_on_worker. Decoding a full-resolution photo and
    cropping it out of it is also expensive, roughly 100 to 400ms for a large
    photo, so doing it here keeps the event loop free for the whole
    operation, not just the learning step.

    cast_int and check_image exist because the two callers validate their
    inputs slightly differently, and this keeps each caller's error behavior.
    """
    from analyzer.categorize import learn_face

    image = read_photo(image_path)
    if check_image and image is None:
        raise FileNotFoundError("Image not found on disk")

    if cast_int:
        x1, y1, x2, y2 = [int(c) for c in box]
    else:
        x1, y1, x2, y2 = box

    # Clamp coordinates
    h, w = image.shape[:2]
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(w, x2), min(h, y2)

    face_crop = image[y1:y2, x1:x2]
    if face_crop.size == 0:
        raise ValueError("Empty crop")

    return learn_face(label, image, (x1, y1, x2, y2), source=source), face_crop

async def process_upload(filepath: str):
    print(f"[UPLOAD] Processing uploaded file: {filepath}")

    await wait_for_models()
    try:
        result = await asyncio.get_running_loop().run_in_executor(
            _upload_threads, _analyze_on_worker, filepath)
    except Exception as e:
        print(f"[ERROR] Exception during processing {filepath}: {e}")
        return

    # The result is empty for a file that was already indexed or is not media at
    # all, so there is nothing new to announce.
    if result:
        await broadcast_new_media(result.get("media_id"))

NOT_IN_LIBRARY = "This photo is not in the library."


def _folder_of(photo):
    """The listed folder a photo is in, or None, also for a path that leads
    out of one."""
    return folders.folder_for(photo.path) if db.full_path(photo.path) == photo.path else None


def _file_of(photo):
    """The path of a photo or video, or None when its file is not there, or is
    not in a listed folder that is connected."""
    folder = _folder_of(photo)
    if folder is None or folder.state != folders.READY:
        return None
    if os.path.exists(photo.path):
        return photo.path
    if not folders.opens(folder.path):
        folders.set_state(folder.id, folders.AWAY)
    return None


def _why_unavailable(photo):
    """What to say about a photo whose file cannot be opened, or None when it
    is not in a listed folder."""
    folder = _folder_of(photo)
    if folder is None:
        return None
    if folder.state != folders.READY:
        return f"This photo's folder is not connected: {folder.path}"
    return f"This photo's file was not found: {photo.path}"


def _no_file(photo):
    """The answer when a photo is unknown, or its file cannot be opened."""
    reason = _why_unavailable(photo) if photo is not None else None
    return HTTPException(status_code=404, detail=reason or NOT_IN_LIBRARY)


async def _ask_drive(media_id, question):
    """(photo, what `question` finds out from the file of the photo). It gets a
    thread of its own and limited time: on a drive that does not answer, a few
    requests would otherwise keep every other page waiting too."""
    photo = await asyncio.to_thread(photos.find, media_id)
    if photo is None:
        raise _no_file(None)
    try:
        answer = await asyncio.wait_for(scanner.in_own_thread(question, photo), scanner.PATIENCE_SEC)
    except asyncio.TimeoutError:
        answer = None
        folder = await asyncio.to_thread(_folder_of, photo)
        if folder is not None:
            # The next request is told at once. A check notices when it is back.
            await asyncio.to_thread(folders.set_state, folder.id, folders.AWAY)
    if answer is None:
        raise await asyncio.to_thread(_no_file, photo)
    return photo, answer


def _file_to_learn_from(photo):
    path = _file_of(photo)
    if path is None:
        raise FileNotFoundError(_why_unavailable(photo) or "Image not found on disk")
    return path


async def _photo_named_in(data):
    """(photo, None) for the `media_id` of a request body, or (None, error)."""
    media_id = data.get("media_id") if isinstance(data, dict) else None
    if type(media_id) is not int:
        return None, JSONResponse({"error": "media_id must be a whole number"}, status_code=400)
    photo = await asyncio.to_thread(photos.find, media_id)
    if photo is None:
        return None, JSONResponse({"error": "This photo is not in the library."}, status_code=404)
    return photo, None


class CheckedFile(FileResponse):
    """A file that the browser may keep, but has to ask about each time, since
    a photo can be hidden at any moment, and the next person at the same browser
    may see something else. One that has not changed is not sent again."""

    def __init__(self, path):
        super().__init__(path, headers={"cache-control": "no-cache"})

    async def __call__(self, scope, receive, send):
        try:
            self.stat_result = await asyncio.to_thread(os.stat, self.path)
        except OSError:
            return await super().__call__(scope, receive, send)
        self.set_stat_headers(self.stat_result)
        etag = self.headers["etag"]
        if Headers(scope=scope).get("if-none-match") == etag:
            unchanged = Response(status_code=304, headers={"etag": etag, "cache-control": "no-cache"})
            return await unchanged(scope, receive, send)
        await super().__call__(scope, receive, send)


@app.get("/media_proxy")
async def serve_media_proxy(id: int):
    _photo, path = await _ask_drive(id, _file_of)
    return CheckedFile(path)


@app.get("/download/{media_id}")
async def download_media(media_id: int):
    photo, path = await _ask_drive(media_id, _file_of)
    return FileResponse(path, filename=photo.name, media_type='application/octet-stream',
                        headers={"cache-control": "no-cache"})

@app.get("/search_lazy")
def search_lazy(q: str = "", person: str = "", place: int = None, offset: int = 0, limit: int = 50):
    if place is not None:
        return JSONResponse(content=gallery.place_groups(place, limit, offset))

    if person:
        return JSONResponse(content=gallery.person_groups(person, limit, offset))

    if not q:
        return JSONResponse(content=gallery.home_groups(limit, offset))

    from backend.search import combined_search
    return JSONResponse(content=combined_search(q, limit, offset))

@app.post("/scan")
async def trigger_manual_scan():
    scanner.request_scan()
    return {"status": "manual scan triggered"}

@app.get("/api/embedding_status")
def embedding_status():
    from backend.embedding_indexer import status
    return JSONResponse(status())

@app.get("/settings", response_class=HTMLResponse)
def get_settings(request: Request):
    from analyzer import graphics_card
    from analyzer.embeddings import current_setting

    # The normalized value, so a hand-edited "Standard" still selects Standard
    # rather than falling back to the first option, Off.
    return templates.TemplateResponse(request, "settings.html", {
        "request": request, "settings": settings, "embedding_size": current_setting(),
        "use_gpu": settings.get("USE_GPU", True) is not False, "gpu_status": graphics_card.status(),
        "map_heat": _map_heat(), "other_devices": settings.get("OTHER_DEVICES", True) is not False,
        "allowed_hosts": ", ".join(parse_hosts(settings.get("ALLOWED_HOSTS"))), "login_on": users.is_on(),
        "users": users.everyone() if auth.user_of(request) else [], "has_users": bool(users.everyone())})

@app.post("/settings")
def update_settings(
    request: Request,
    tesseract_path: str = Form(None),
    embedding_search: str = Form(None),
    use_gpu: str = Form(None),
    map_heat: str = Form(None),
    allowed_hosts: str = Form(None),
    other_devices: str = Form(None),
):
    new_settings = dict(settings)
    if host_link.is_host(request):
        # SortaPix starts this program, and anyone who could choose it from
        # another device could have it start theirs. The names keep foreign
        # websites out, see backend/hosts.py.
        new_settings["ALLOWED_HOSTS"] = parse_hosts(allowed_hosts)
        new_settings["TESSERACT_PATH"] = tesseract_path.strip() if tesseract_path and tesseract_path.strip() else None
        if other_devices in ("yes", "no"):
            new_settings["OTHER_DEVICES"] = other_devices == "yes"
    from analyzer.embeddings import MODEL_SPECS
    if embedding_search in ({"off"} | set(MODEL_SPECS)):
        new_settings["EMBEDDING_SEARCH"] = embedding_search
    if use_gpu in ("yes", "no"):
        new_settings["USE_GPU"] = use_gpu == "yes"
    if map_heat in map(str, range(10, 101)):
        new_settings["MAP_HEAT"] = int(map_heat)
    save_settings(new_settings)
    return RedirectResponse(url="/settings", status_code=303)

def _map_heat():
    """How much of the map its heat covers, in percent."""
    kept = settings.get("MAP_HEAT")
    return kept if kept in range(10, 101) else 70

@app.post("/api/browse", dependencies=[Depends(host_link.only_on_host)])
def browse_for_file():
    try:
        return {"path": host_link.pick("file")}
    except Exception as e:
        print(f"[GUI ERROR] Failed to open picker: {e}")
        return {"error": str(e)}

# Album overview page
@app.get("/albums", response_class=HTMLResponse, name="albums_page")
def albums_page(request: Request):
    albums = db.get_albums()
    return templates.TemplateResponse(request, "albums.html", {
        "request": request,
        "albums": albums,
    })

@app.get("/places", response_class=HTMLResponse, name="places_page")
def places_page(request: Request):
    return templates.TemplateResponse(request, "places.html", {"request": request, "places": places.everywhere()})

@app.get("/places/{town_id}", response_class=HTMLResponse)
def place_view(town_id: int, request: Request):
    place = places.name_of(town_id)
    if place is None:
        return RedirectResponse(url="/places", status_code=303)
    return templates.TemplateResponse(request, "results.html", {
        "request": request,
        "grouped_results": gallery.place_groups(town_id, 50, 0),
        "page_title": place[0],
        "page_subtitle": place[1],
        "nothing_found": "There are no photos from here.",
    })

@app.get("/album_picture/{album_id}")
def album_picture(album_id: int):
    ids = db.album_picture_ids(album_id) if _fits_sqlite(album_id) else None
    if ids is None:
        return JSONResponse({"error": "There is no such album."}, status_code=404)
    if len(ids) == 1 and os.path.exists(previews.cover(album_id, ids[0])):
        return CheckedFile(previews.cover(album_id, ids[0]))
    kept = [path for path in (_kept_preview(photos.find(media_id)) for media_id in ids) if path is not None]
    # One is the cover, or all there is.
    picture = kept[0] if len(kept) == 1 else previews.collage(kept) if kept else None
    return CheckedFile(picture or PLACEHOLDER)

@app.get("/albums/{album_id}", response_class=HTMLResponse)
def album_view(album_id: int, request: Request):
    album_name = db.get_album_name(album_id) or "Unknown Album"
    grouped = gallery.album_groups(album_id, album_name)

    return templates.TemplateResponse(request, "results.html", {
        "request": request,
        "grouped_results": grouped
    })

@app.get("/map", response_class=HTMLResponse, name="map_page")
def map_page(request: Request):
    return templates.TemplateResponse(request, "map.html", {"request": request, "map_heat": _map_heat()})

@app.get("/api/area")
def area(south: float, west: float, north: float, east: float,
         offset: int = Query(0, ge=0, le=2 ** 31), limit: int = Query(60, ge=1, le=200)):
    return JSONResponse(gallery.area_groups(south, west, north, east, limit, offset))

@app.get("/map_data")
def map_data():
    return JSONResponse(db.get_all_gps_locations())

def _people():
    """Everyone for the People page, by name: who is in a photo in view, and
    who has a saved picture but is in no photo of the library."""
    names = db.shown_people()
    left_out = {name.casefold() for name in [*names, *db.people_not_shown()]}
    for filename in os.listdir(PEOPLE_DIR):
        label, ending = os.path.splitext(filename)
        if ending.lower() in (".jpg", ".jpeg", ".png") and label.casefold() not in left_out:
            names.append(label)
    return [{"name": name, "thumb": f"/person_picture/{quote(name, safe='')}"}
            for name in sorted(names, key=lambda name: (name.casefold(), name))]


@app.get("/people", response_class=HTMLResponse, name="people_page")
def people_page(request: Request):
    return templates.TemplateResponse(request, "people.html", {"request": request, "people": _people()})


@app.get("/api/people")
def get_people_list():
    return JSONResponse(content=_people())

@app.get("/people/{name}", response_class=HTMLResponse)
def people_profile(request: Request, name: str):
    grouped_results = gallery.person_groups(name, 50, 0)

    return templates.TemplateResponse(request, "profile.html", {
        "request": request,
        "grouped_results": grouped_results,
        "person_name": name,
        "hidden_for": hidden.person_hidden_for(name)
    })

@app.get("/search", response_class=HTMLResponse)
def search_media(request: Request, q: str = ""):
    from backend.search import combined_search, status_line

    grouped = combined_search(q, 50, 0) if q.strip() else []
    return templates.TemplateResponse(request, "results.html", {
        "request": request,
        "grouped_results": grouped,
        "description_status": status_line() if q.strip() else None,
    })

def _can_name_files(name):
    """Whether a person's name can be part of a path under PEOPLE_DIR. True
    also for a name too odd to give to new files, as old files may have it."""
    try:
        bare_label(name)
    except ValueError:
        return False
    return True


def _unusable_name(name):
    return JSONResponse({"error": f"The name {name!r} cannot be used."}, status_code=400)


def _is_same_file(path, other):
    """Whether both are one existing file or folder, as on Windows for names
    that differ only in letter case."""
    return os.path.exists(path) and os.path.exists(other) and os.path.samefile(path, other)


def _move_profile_crop(original, new_name):
    """Move a person's profile crop, or remove it when new_name has its own."""
    # The old name can be one no file can have, since names typed on a photo
    # used to reach the database unchecked. Such a person has no files to move.
    if not _can_name_files(original):
        return
    old_crop = os.path.join(PEOPLE_DIR, f"{original}.jpg")
    new_crop = os.path.join(PEOPLE_DIR, f"{new_name}.jpg")
    if not os.path.exists(old_crop):
        return
    if os.path.exists(new_crop) and not _is_same_file(old_crop, new_crop):
        os.remove(old_crop)
        face_sources.drop(old_crop, "picture")
        print(f"[CLEANUP] Removed old thumbnail: {old_crop}")
    else:
        os.rename(old_crop, new_crop)
        face_sources.move(old_crop, new_crop, "picture")
        print(f"[RENAME] Renamed thumbnail: {old_crop} -> {new_crop}")


def _migrate_identity_artifacts(original, new_name):
    """Move a person's stored embedding, reference crops, and in-memory
    registry entries from `original` to `new_name`.

    rename_person and merge_people both relabel a person in the database, but
    the identity registry used for matching is keyed by these same on-disk
    artifacts. Without this, the old label keeps matching (via its .npy and
    refs/ crops) even after the database says the person is now `new_name`.
    """
    if original == new_name:
        return

    # A name that cannot be part of a path has no files of its own to move.
    if _can_name_files(original) and _can_name_files(new_name):
        _move_identity_files(original, new_name)

    # Update the in-memory registry so matching stops using the old label.
    from analyzer.identities import registry as identity_registry
    identity_registry.rename(original, new_name)


def _move_identity_files(original, new_name):
    """Move the stored embedding and reference crops. Both names must already
    be known to be safe in a path."""
    # 1. Move the root embedding file, unless new_name already has a usable one.
    # One of another length or that cannot be read never matches anything, so
    # keeping it would leave the merged person unrecognized after a restart.
    from analyzer.faces import EMBEDDING_DIM
    old_npy = os.path.join(PEOPLE_DIR, f"{original}.npy")
    new_npy = os.path.join(PEOPLE_DIR, f"{new_name}.npy")
    new_crop = os.path.join(PEOPLE_DIR, f"{new_name}.jpg")
    if os.path.exists(old_npy):
        if (not _is_same_file(old_npy, new_npy)
                and read_identity_embedding(new_crop, EMBEDDING_DIM) is not None):
            os.remove(old_npy)
            face_sources.drop(os.path.join(PEOPLE_DIR, f"{original}.jpg"), "embedding")
        else:
            os.replace(old_npy, new_npy)
            face_sources.move(os.path.join(PEOPLE_DIR, f"{original}.jpg"), new_crop, "embedding")

    # 2. Merge the refs/ directories, keeping every crop under non-colliding
    # names rather than letting one label's history overwrite the other's.
    old_dir = os.path.join(PEOPLE_DIR, original)
    new_dir = os.path.join(PEOPLE_DIR, new_name)
    if _is_same_file(old_dir, new_dir):
        os.rename(old_dir, new_dir)
        return
    old_refs = os.path.join(old_dir, "refs")
    if os.path.isdir(old_refs):
        new_refs = os.path.join(new_dir, "refs")
        os.makedirs(new_refs, exist_ok=True)
        taken = {os.path.splitext(filename)[0] for filename in os.listdir(new_refs)}
        moved = {}
        for filename in sorted(os.listdir(old_refs)):
            # A crop, its embedding and its source have one name between them.
            stem, ending = os.path.splitext(filename)
            if stem not in moved:
                name, counter = stem, 1
                while name in taken:
                    name, counter = f"{stem}_{counter}", counter + 1
                taken.add(name)
                moved[stem] = name
            shutil.move(os.path.join(old_refs, filename), os.path.join(new_refs, moved[stem] + ending))

    # 3. Remove the now-empty original directory.
    if os.path.isdir(old_refs):
        try:
            os.rmdir(old_refs)
        except OSError:
            pass  # not empty; leave it rather than losing data
    if os.path.isdir(old_dir):
        try:
            os.rmdir(old_dir)
        except OSError:
            pass


@app.post("/rename_person")
def rename_person(request: Request, original: str = Form(...), new_name: str = Form(...)):
    try:
        new_name = safe_label(new_name)
    except ValueError:
        return _unusable_name(new_name)

    if original == new_name:
        return RedirectResponse(f"/people/{original}", status_code=303)

    db.rename_tag(original, new_name)

    _move_profile_crop(original, new_name)
    _migrate_identity_artifacts(original, new_name)

    return RedirectResponse(f"/people/{new_name}", status_code=303)

@app.post("/tags")
async def edit_tag(request: Request):
    """Add, remove, or confirm one object tag on one photo.

    The Content-Type check below is a CSRF defense, not a format nicety: a
    cross-site HTML form can only send "simple" content types (form-urlencoded,
    multipart, or text/plain), never application/json, so requiring it here
    forces a browser to send a CORS preflight for any cross-site request. This
    app registers no CORS middleware, so the preflight has nowhere to succeed
    and the real request is never sent.
    """
    content_type = request.headers.get("content-type", "")
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        return JSONResponse({"error": "Content-Type must be application/json"}, status_code=415)

    try:
        data = await request.json()
    except json.JSONDecodeError:
        return JSONResponse({"error": "request body must be valid JSON"}, status_code=400)
    if not isinstance(data, dict):
        return JSONResponse({"error": "request body must be a JSON object"}, status_code=400)

    action = data.get("action")
    tag = tag_policy.normalize_user_tag(data.get("tag"))
    if tag is None or action not in db.TAG_ACTIONS:
        return JSONResponse(
            {
                "error": f"a tag of 1 to {tag_policy.MAX_USER_TAG_LENGTH} characters with no comma, "
                         "and an action of add, remove, or confirm are required"
            },
            status_code=400,
        )

    photo, error = await _photo_named_in(data)
    if error:
        return error
    try:
        await asyncio.to_thread(db.set_object_tag, photo.id, tag, action)
    except Exception as e:
        print(f"[DB ERROR] Failed to {action} tag {tag!r} on photo {photo.id}: {e}")
        return JSONResponse({"error": "internal error"}, status_code=500)
    return JSONResponse({"ok": True})

def _is_json(request):
    return request.headers.get("content-type", "").split(";")[0].strip().lower() == "application/json"


async def _json_object(request):
    """(body dict, None), or (None, an error response). Requiring the JSON
    content type keeps cross-site HTML forms out, as for POST /tags."""
    if not _is_json(request):
        return None, JSONResponse({"error": "Content-Type must be application/json"}, status_code=415)
    try:
        data = await request.json()
    except Exception:
        return None, JSONResponse({"error": "request body must be a JSON object"}, status_code=400)
    if not isinstance(data, dict):
        return None, JSONResponse({"error": "request body must be a JSON object"}, status_code=400)
    return data, None


def _fits_sqlite(*ids):
    """SQLite integers are 64-bit; a larger id in a URL or body would raise
    OverflowError deep in a query, so it is treated as not found instead."""
    return all(-2 ** 63 <= i < 2 ** 63 for i in ids)


@app.get("/api/stack")
def get_stack(id: int):
    from database import stack_store

    photo = photos.find(id)
    return JSONResponse({"members": stack_store.stack_members(photo.id) if photo else []})


async def _stack_action(request, action):
    from database import stack_store
    data, error = await _json_object(request)
    if error:
        return error
    photo, error = await _photo_named_in(data)
    if error:
        return error
    changed = await asyncio.to_thread(getattr(stack_store, action), photo.id)
    return JSONResponse({"ok": True, "changed": bool(changed)})


@app.post("/api/stacks/remove")
async def remove_from_stack(request: Request):
    return await _stack_action(request, "remove_from_stack")


@app.post("/api/stacks/unstack")
async def unstack_all(request: Request):
    return await _stack_action(request, "unstack_all")


@app.post("/api/stacks")
async def stack_these(request: Request):
    from database import stack_store
    data, error = await _json_object(request)
    if error:
        return error
    ids = data.get("ids")
    if not isinstance(ids, list) or not all(type(i) is int for i in ids):
        return JSONResponse({"error": "ids must be a list of photo numbers"}, status_code=400)
    unique = list(dict.fromkeys(ids))
    if len(unique) < 2:
        return JSONResponse({"error": "Pick at least two photos to stack."}, status_code=400)

    def run():
        if any(photos.find(i) is None for i in unique):
            raise ValueError("One of these photos is no longer in the library.")
        stack_store.stack_together(unique)

    try:
        await asyncio.to_thread(run)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse({"ok": True})


@app.get("/custom_tags", response_class=HTMLResponse)
def custom_tags_page(request: Request):
    from analyzer import embeddings
    return templates.TemplateResponse(request, "custom_tags.html",
                                      {"search_enabled": embeddings.active_model_name() is not None})


@app.get("/custom_tags/{tag_id}", response_class=HTMLResponse)
def custom_tag_page(request: Request, tag_id: int):
    tag = db.get_custom_tag(tag_id) if _fits_sqlite(tag_id) else None
    if tag is None:
        return templates.TemplateResponse(request, "custom_tag.html", {"tag": None}, status_code=404)
    return templates.TemplateResponse(request, "custom_tag.html",
                                      {"tag": {"id": tag["id"], "name": tag["name"], "phrase": tag["phrase"]}})


@app.get("/api/custom_tags")
async def list_custom_tags():
    from analyzer import custom_tags
    return JSONResponse(await asyncio.to_thread(custom_tags.list_tags))


@app.post("/api/custom_tags")
async def create_custom_tag(request: Request):
    from analyzer import custom_tags
    data, error = await _json_object(request)
    if error:
        return error
    name, phrase = data.get("name"), data.get("phrase")
    if not isinstance(name, str) or (phrase is not None and not isinstance(phrase, str)):
        return JSONResponse({"error": "name must be a string, and phrase a string if given"}, status_code=400)
    if tag_policy.normalize_user_tag(name) is None:
        return JSONResponse({"error": "name is not a valid tag name"}, status_code=400)
    # create_tag checks for an existing tag itself (ignoring case), on the
    # worker thread, so no database call runs on the event loop here.
    try:
        tag_id = await asyncio.to_thread(custom_tags.create_tag, name, phrase)
    except db.DuplicateTagError as e:
        return JSONResponse({"error": f"{str(e)[0].upper()}{str(e)[1:]}."}, status_code=409)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    tag = await asyncio.to_thread(db.get_custom_tag, tag_id)
    return JSONResponse({"id": tag_id, "name": tag["name"] if tag else None})


@app.post("/api/custom_tags/{tag_id}")
async def update_custom_tag_phrase(request: Request, tag_id: int):
    from analyzer import custom_tags
    data, error = await _json_object(request)
    if error:
        return error
    if not isinstance(data.get("phrase"), str):
        return JSONResponse({"error": "phrase must be a string"}, status_code=400)
    if not _fits_sqlite(tag_id) or not await asyncio.to_thread(custom_tags.update_phrase, tag_id, data["phrase"]):
        return JSONResponse({"error": "Custom tag not found"}, status_code=404)
    return JSONResponse({"ok": True})


@app.delete("/api/custom_tags/{tag_id}")
async def delete_custom_tag(tag_id: int):
    from analyzer import custom_tags
    if not _fits_sqlite(tag_id) or not await asyncio.to_thread(custom_tags.delete_tag, tag_id):
        return JSONResponse({"error": "Custom tag not found"}, status_code=404)
    return JSONResponse({"ok": True})


@app.get("/api/custom_tags/{tag_id}/ranking")
async def custom_tag_ranking(tag_id: int):
    from analyzer import custom_tags
    from backend.search import status_line
    result = await asyncio.to_thread(custom_tags.ranking, tag_id) if _fits_sqlite(tag_id) else None
    if result is None:
        return JSONResponse({"error": "Custom tag not found"}, status_code=404)
    result["status"] = status_line()
    return JSONResponse(result)


@app.post("/api/custom_tags/{tag_id}/line")
async def set_custom_tag_line(request: Request, tag_id: int):
    from analyzer import custom_tags
    data, error = await _json_object(request)
    if error:
        return error
    media_id = data.get("media_id")
    if not isinstance(media_id, int) or isinstance(media_id, bool):
        return JSONResponse({"error": "media_id must be an integer"}, status_code=400)
    if not _fits_sqlite(tag_id, media_id) or not await asyncio.to_thread(custom_tags.set_line, tag_id, media_id):
        return JSONResponse({"error": "The line could not be set for that photo."}, status_code=400)
    return JSONResponse({"ok": True})


@app.post("/api/custom_tag_examples")
async def add_custom_tag_example(request: Request):
    from analyzer import custom_tags
    data, error = await _json_object(request)
    if error:
        return error
    box = data.get("box")
    # "name" may hold several names separated by commas; "names" is a list.
    if "names" in data:
        names = data["names"]
        names_ok = isinstance(names, list) and names and all(isinstance(n, str) for n in names)
    else:
        names = data.get("name")
        names_ok = isinstance(names, str)
    if (not names_ok or not isinstance(box, list) or len(box) != 4
            or not all(isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) for c in box)):
        return JSONResponse({"error": "a name (or a names list) and a box of four finite numbers "
                                      "are required"}, status_code=400)
    photo, error = await _photo_named_in(data)
    if error:
        return error
    try:
        added = await asyncio.to_thread(custom_tags.add_examples, names, photo.id, box)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except LookupError as e:
        return JSONResponse({"error": str(e)}, status_code=404)
    except RuntimeError as e:
        return JSONResponse({"error": str(e)}, status_code=503)
    tags = [{"tag_id": tag_id, "name": tag_name} for tag_id, tag_name in added]
    # tag_id and name repeat the first tag, for callers that know only one.
    return JSONResponse({"tags": tags, "tag_id": tags[0]["tag_id"], "name": tags[0]["name"]})


@app.delete("/api/custom_tag_examples/{example_id}")
async def delete_custom_tag_example(example_id: int):
    from analyzer import custom_tags
    if not _fits_sqlite(example_id) or not await asyncio.to_thread(custom_tags.remove_example, example_id):
        return JSONResponse({"error": "Example not found"}, status_code=404)
    return JSONResponse({"ok": True})


@app.get("/api/tag_names")
def tag_names(prefix: str = ""):
    return JSONResponse(db.tag_names(prefix))


@app.post("/correct_face_instance")
async def correct_face_instance(request: Request):
    data = await request.json()
    new_name = data.get("new_name")
    old_name = data.get("old_name")
    box = data.get("box") # [x1, y1, x2, y2]

    if not new_name or not box:
        return JSONResponse({"error": "Missing parameters"}, status_code=400)
    try:
        new_name = safe_label(new_name)
    except ValueError:
        return _unusable_name(new_name)
    photo, error = await _photo_named_in(data)
    if error:
        return error

    # 1. Update Database
    try:
        await asyncio.to_thread(db.correct_face_tag, photo.id, old_name, new_name, box)
    except Exception as e:
        print(f"[DB ERROR] Failed to correct face tag: {e}")
        return JSONResponse({"error": str(e)}, status_code=500)

    # 2. Extract Crop for Training and Update In-Memory Model
    try:
        # learn_face saves its own reference crop plus a matching .npy
        # embedding (data/people/<NewName>/refs/<zero-padded index>.jpg); writing one
        # here too would leave a duplicate crop with no embedding beside it.
        # The decode and crop happen on the worker thread as well, since
        # a full-resolution photo can cost 100 to 400ms to decode.
        path = await asyncio.to_thread(_file_to_learn_from, photo)
        learned, _ = await asyncio.to_thread(
            _learn_on_worker, new_name, path, box, check_image=True, source=photo.fingerprint
        )
        if not learned:
            # The correction is already saved; only the training step was skipped,
            # which happens when the crop is below MIN_RECOVERABLE_CROP_PX.
            return JSONResponse({
                "message": f"Face corrected to {new_name} and model updated.",
                "warning": "The crop could not be learned from, either no face was detected in it or it was too small. Future recognition is unchanged.",
            })

        return JSONResponse({"message": f"Face corrected to {new_name} and model updated."})

    except Exception as e:
        print(f"[TRAIN ERROR] Failed to process face correction: {e}")
        return JSONResponse({"error": "Database updated, but training failed: " + str(e)}, status_code=500)

@app.post("/manual_add_face")
async def manual_add_face(request: Request):
    data = await request.json()
    name = data.get("name")
    box = data.get("box") # [x1, y1, x2, y2]

    if not name or not box:
        return JSONResponse({"error": "Missing parameters"}, status_code=400)
    try:
        name = safe_label(name)
    except ValueError:
        return _unusable_name(name)
    photo, error = await _photo_named_in(data)
    if error:
        return error

    try:
        full_path = await asyncio.to_thread(_file_to_learn_from, photo)

        # 1. Update Database with new Face
        # add_manual_face inserts one face entry without running a full scan
        await asyncio.to_thread(db.add_manual_face, photo.id, name, box)

        # 2. Extract Crop for Training and Train Model
        # learn_face saves its own reference crop plus a matching .npy
        # embedding; writing one here too would leave a duplicate crop with
        # no embedding beside it. The decode and crop happen on the
        # worker thread as well, since a full-resolution photo can cost 100
        # to 400ms to decode.
        learned, face_crop = await asyncio.to_thread(
            _learn_on_worker, name, full_path, box, cast_int=True, source=photo.fingerprint
        )

        # Ensure profile thumbnail exists
        thumb_path = os.path.join(PEOPLE_DIR, f"{name}.jpg")
        if not os.path.exists(thumb_path):
             write_crop(thumb_path, face_crop)
             face_sources.write(thumb_path, picture=photo.fingerprint)

        if not learned:
            # The correction is already saved; only the training step was skipped,
            # which happens when the crop is below MIN_RECOVERABLE_CROP_PX.
            return JSONResponse({
                "message": f"Added {name} manually.",
                "warning": "The crop could not be learned from, either no face was detected in it or it was too small. Future recognition is unchanged.",
            })

        return JSONResponse({"message": f"Added {name} manually."})

    except Exception as e:
        print(f"[MANUAL ADD ERROR] {e}")
        return JSONResponse({"error": str(e)}, status_code=500)

def _is_box(box):
    return isinstance(box, list) and len(box) == 4 and all(type(edge) is int for edge in box)


def _forget_person(name):
    """Remove everything kept about a person who has no face left."""
    from analyzer.identities import registry as identity_registry

    if not db.delete_unseen_person(name):
        return
    identity_registry.remove(name)
    # A name that cannot be part of a path has no files of its own.
    if _can_name_files(name):
        for path in (os.path.join(PEOPLE_DIR, name + ending) for ending in (".jpg", ".npy", ".source")):
            if os.path.exists(path):
                os.remove(path)
        shutil.rmtree(os.path.join(PEOPLE_DIR, name), ignore_errors=True)


@app.post("/not_a_face")
async def not_a_face(request: Request):
    """Remove one wrongly detected face from a photo, and only that one."""
    from analyzer.identities import UNNAMED_LABEL_PATTERN

    data = await request.json()
    box = data.get("box") # [x1, y1, x2, y2]

    if not _is_box(box):
        return JSONResponse({"error": "Missing parameters"}, status_code=400)
    photo, error = await _photo_named_in(data)
    if error:
        return error

    unseen = await asyncio.to_thread(db.reject_face, photo.id, box)
    if unseen is None:
        return JSONResponse({"error": "This face is no longer on the photo."}, status_code=404)

    # Someone the user named is kept, even with no photos left.
    for name in unseen:
        if UNNAMED_LABEL_PATTERN.match(name):
            _forget_person(name)

    return JSONResponse({"message": "Removed. This area will not be treated as a face again."})


@app.post("/not_a_person")
async def not_a_person(request: Request):
    """Remove a whole People group that is not a person, such as a tire found
    in several photos. Other faces in those photos are not touched."""
    data = await request.json()
    name = data.get("name")
    if not name or not isinstance(name, str):
        return JSONResponse({"error": "Missing parameters"}, status_code=400)

    removed = db.reject_person(name)
    if removed is None:
        return JSONResponse({"error": "This person no longer exists."}, status_code=404)
    _forget_person(name)
    return JSONResponse({"message": f"{name} was removed, with {removed} {'box' if removed == 1 else 'boxes'}."})

@app.get("/metadata/{media_id}")
def get_full_metadata(media_id: int):
    """What the library knows about a photo. Leaves its file alone, which may
    be on a drive that sleeps or does not answer: see /file_details."""
    photo = photos.find(media_id)
    folder = _folder_of(photo) if photo is not None else None
    if folder is None:
        raise HTTPException(status_code=404, detail=NOT_IN_LIBRARY)
    try:
        result = {"id": photo.id, "filename": photo.name, "address": photo.path}
        if folder.state != folders.READY:
            result["unavailable"] = _why_unavailable(photo)

        try:
            db_data = db.get_metadata(photo.id)
            if db_data:
                result["suggestions"] = db_data.pop("suggestions", [])
                result["tags"] = db_data
        except Exception as e:
            print(f"[METADATA WARN] DB query failed: {e}")

        try:
            gps_row = db.gps_of(photo.id)

            if gps_row:
                result["gps"] = {
                    "Latitude": round(gps_row[0], 6),
                    "Longitude": round(gps_row[1], 6)
                }
        except Exception as e:
             print(f"[METADATA WARN] GPS query failed: {e}")

        return JSONResponse(result)

    except Exception as e:
        print(f"[METADATA CRITICAL] Unexpected error: {e}")
        return JSONResponse({"error": str(e)}, status_code=500)


def _exif_value(value):
    try:
        number = float(value)
        if math.isfinite(number):  # JSON has nothing for the others
            return number
    except Exception:
        pass
    try:
        return str(value)
    except Exception:
        return None


def _file_details(photo):
    """What only the file of a photo can tell, or None when it is not there."""
    path = _file_of(photo)
    if path is None:
        return None
    result = {}
    try:
        facts = os.stat(path)
        result.update(size_bytes=facts.st_size, created=facts.st_ctime, modified=facts.st_mtime)
    except OSError as e:
        print(f"[METADATA WARN] Failed to get file stats: {e}")
    if not photo.video:
        try:
            with Image.open(path) as image:
                result["dimensions"] = image.size
                noted = image._getexif() if hasattr(image, "_getexif") else None
            if noted:
                result["exif"] = {TAGS[tag]: _exif_value(value) for tag, value in noted.items() if tag in TAGS}
        except Exception as e:
            print(f"[METADATA WARN] EXIF extraction failed: {e}")
    return result


@app.get("/file_details/{media_id}")
async def get_file_details(media_id: int):
    _photo, details = await _ask_drive(media_id, _file_details)
    return JSONResponse(details)


@app.post("/rename_file")
async def rename_file(request: Request):
    data = await request.json()
    photo, error = await _photo_named_in({"media_id": data.get("id")})
    if error:
        return error
    new_name = data.get("new_name")
    if not isinstance(new_name, str):
        return JSONResponse({"error": "Missing parameters"}, status_code=400)
    try:
        name = await asyncio.to_thread(photos.rename, photo, new_name)
    except ValueError:
        return JSONResponse({"error": "This name cannot be used. Leave out characters like / and ?, and keep it "
                                      "under 200 letters."}, status_code=400)
    return JSONResponse({"message": f"{photo.name} is now called {name}."})

@app.post("/open_directory", dependencies=[Depends(host_link.only_on_host)])
async def open_directory(id: int):
    import subprocess

    _photo, abs_path = await _ask_drive(id, _file_of)
    try:
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", abs_path])
        elif os.name == "posix":
            subprocess.Popen(["xdg-open", os.path.dirname(abs_path)])
        else:
            return JSONResponse({"error": "Unsupported OS"}, status_code=500)

        print(f"[OPEN] Explorer highlighted: {abs_path}")
        return JSONResponse({"message": f"Opened and selected: {abs_path}"})
    except Exception as e:
        print(f"[ERROR] Failed to open directory: {e}")
        return JSONResponse({"error": str(e)}, status_code=500)
    
@app.get("/similar", response_class=HTMLResponse)
async def similar_page(request: Request, id: int = 0):
    from backend import similar
    status, groups = await asyncio.to_thread(similar.similar_page, id)
    return templates.TemplateResponse(request, "results.html", {
        "request": request,
        "grouped_results": groups,
        "description_status": status,
        "page_title": "Similar",
        "page_subtitle": "Photos and videos that look like this one",
    })


@app.get("/similar_lazy")
async def similar_lazy(id: int = 0, offset: int = 0, limit: int = 50):
    from backend import similar
    return JSONResponse(content=await asyncio.to_thread(similar.similar_lazy, id, offset, limit))


@app.websocket("/ws/updates")
async def media_updates_socket(websocket: WebSocket):
    if _from_another_site(websocket):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    active_connections.append(websocket)
    print("[WS] New client connected")

    try:
        while True:
            await websocket.receive_text()  # keep alive
    except WebSocketDisconnect:
        print("[WS] Client disconnected")
        if websocket in active_connections:
            active_connections.remove(websocket)

def build_media_message(media_id):
    """Websocket payload for a new photo or video, or None for one that pages
    do not show."""
    photo = photos.find(media_id)
    if photo is None or not photos.is_shown(media_id):
        return None
    return {"type": "new_media", "id": photo.id, "name": photo.name, "video": photo.video}


async def broadcast_new_media(media_id):
    messages = {}  # one for each user, as not everyone may see the same

    for ws in list(active_connections):
        try:
            if not auth.allows(ws):  # signed out since it connected
                active_connections.remove(ws)
                await ws.close(code=1008)
                continue
            user = auth.viewer_of(ws)
            if user not in messages:
                with viewer.seeing(user):
                    messages[user] = await asyncio.to_thread(build_media_message, media_id)
            if messages[user] is not None:
                await ws.send_text(json.dumps(messages[user]))
        except Exception as e:
            print(f"[WS ERROR] Failed to send to client, removing: {e}")
            if ws in active_connections:
                active_connections.remove(ws)

print("[DEBUG] WebSocket route active: /ws/updates")


@app.get("/person_details/{name}")
def person_details(name: str):
    known = photos.facts(db.person_media(name))
    if not known:
        return JSONResponse({"error": f"No media for {name}"}, status_code=404)
    videos = sum(video for video, _size, _taken in known)
    sizes = [size for _video, size, _taken in known]
    dates = [taken for _video, _size, taken in known]
    return JSONResponse({
        "total": len(known),
        "images": len(known) - videos,
        "videos": videos,
        "min_size": min(sizes),
        "max_size": max(sizes),
        "first_seen": min(dates),
        "last_seen": max(dates),
        "objects": db.get_common_objects_for_face(name) or []
    })

# The zip is made in memory.
EXPORT_LIMIT = 100


@app.get("/export_person/{name}")
def export_person(name: str):
    import zipfile
    from io import BytesIO
    from fastapi.responses import StreamingResponse

    chosen = [photo for photo in map(photos.find, db.person_media(name)[:EXPORT_LIMIT]) if photo is not None]
    if not chosen:
        return JSONResponse({"error": f"No media found for {name}"}, status_code=404)
    paths = set(folders.connected([photo.path for photo in chosen]))
    if not paths:
        return JSONResponse({"error": f"The folders with photos of {name} are not connected."}, status_code=404)

    buffer = BytesIO()
    taken = set()
    with zipfile.ZipFile(buffer, "w") as zipf:
        for photo in chosen:
            if photo.path not in paths or not os.path.exists(photo.path):
                continue
            # Photos from different folders can have the same name.
            stem, ending = os.path.splitext(photo.name)
            inside, number = photo.name, 2
            while inside.casefold() in taken:
                inside, number = f"{stem} ({number}){ending}", number + 1
            taken.add(inside.casefold())
            zipf.write(photo.path, arcname=inside)

    buffer.seek(0)
    return StreamingResponse(buffer, media_type="application/zip", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(f'{name}_collection.zip', safe='')}"
    })


@app.post("/create_album_from_person")
async def create_album_from_person(request: Request):
    data = await request.json()
    name = data.get("name")
    if not name:
        return JSONResponse({"error": "Missing name"}, status_code=400)
    try:
        safe_label(name)
    except ValueError:
        return _unusable_name(name)

    db.create_album(name)
    db.add_media_to_album(name, *db.person_media(name))

    return JSONResponse({"message": f"Album created: {name}"})


@app.post("/merge_people")
async def merge_people(request: Request):
    data, error = await _json_object(request)
    if error:
        return error
    source = data.get("source")
    target = data.get("target")
    new_name = data.get("rename") or target

    if not isinstance(source, str) or not source or not target:
        return JSONResponse({"error": "Missing merge parameters"}, status_code=400)
    try:
        new_name = safe_label(new_name)
    except ValueError:
        return _unusable_name(new_name)
    if source == new_name:
        # Going on would delete the person and their crop, not merge them.
        return JSONResponse({"error": "A person cannot be merged into themselves."}, status_code=400)

    custom_skipped = db.rename_tag(source, new_name)

    _move_profile_crop(source, new_name)
    _migrate_identity_artifacts(source, new_name)

    result = {"message": f"Merged {source} into {new_name}"}
    if custom_skipped:
        result["warning"] = (f"The custom tag {source!r} was not renamed, because a custom tag named "
                             f"{new_name!r} already exists. Both keep their photos.")
    return JSONResponse(result)

@app.post("/add_to_album")
async def add_to_album(request: Request):
    data = await request.json()
    album = data.get("album")
    if not album:
        return JSONResponse({"error": "Missing fields"}, status_code=400)
    photo, error = await _photo_named_in(data)
    if error:
        return error

    db.create_album(album)  # Create album if it doesn't exist
    db.add_media_to_album(album, photo.id)  # Associate the file with the album

    return JSONResponse({"message": f"Added to album: {album}"})

@app.post("/set_album_cover")
async def set_album_cover(request: Request):
    data = await request.json()
    album = data.get("album")
    if not album:
        return JSONResponse({"error": "Missing parameters"}, status_code=400)
    photo, error = await _photo_named_in(data)
    if error:
        return error
    db.set_album_cover(album, photo.id)
    return JSONResponse({"message": f"Album cover set for {album}"})

@app.post("/set_profile_picture")
async def set_profile_picture(request: Request):
    data = await request.json()
    person = data.get("person")
    if not person:
        return JSONResponse({"error": "Missing parameters"}, status_code=400)
    photo, error = await _photo_named_in(data)
    if error:
        return error
    db.set_person_profile_picture(person, photo.id)
    return JSONResponse({"message": f"Profile picture set for {person}"})

@app.delete("/delete_album/{album_id}")
def delete_album(album_id: int):
    conn = db._connect()
    cursor = conn.cursor()

    # Remove all associated media first
    cursor.execute("DELETE FROM AlbumXREFMedia WHERE Album_ID_FKey = ?", (album_id,))
    # Then remove the album itself
    cursor.execute("DELETE FROM Album WHERE ID = ?", (album_id,))

    conn.commit()
    conn.close()

    previews.forget_covers(lambda of_album, _media_id: of_album == album_id)

    return JSONResponse({"message": f"Album {album_id} deleted."})

@app.post("/rename_album")
async def rename_album(request: Request):
    data = await request.json()
    id = data.get("id")
    new_name = data.get("new_name")
    if not id or not new_name:
        return JSONResponse({"error": "Missing parameters"}, status_code=400)
    db.rename_album(id, new_name)
    return JSONResponse({"message": f"Album renamed to {new_name}"})

@app.post("/merge_albums")
async def merge_albums(request: Request):
    data = await request.json()
    source = data.get("source")
    target = data.get("target")
    if not source or not target:
        return JSONResponse({"error": "Missing parameters"}, status_code=400)
    db.merge_albums(source, target)
    return JSONResponse({"message": f"Merged {source} into {target}"})

@app.post("/combine_albums")
async def combine_albums(request: Request):
    data = await request.json()
    album1 = data.get("album1")
    album2 = data.get("album2")
    new_name = data.get("new_name")
    if not album1 or not album2 or not new_name:
        return JSONResponse({"error": "Missing parameters"}, status_code=400)
    db.combine_albums(album1, album2, new_name)
    return JSONResponse({"message": f"Combined into {new_name}"})

@app.post("/api/save_avatar")
def save_avatar(
    file: UploadFile = File(...),
    type: str = Form(...),
    target: str = Form(...),
    original_id: int = Form(...)
):
    photo = photos.find(original_id)
    if photo is None:
        return JSONResponse({"error": "This photo is not in the library."}, status_code=404)

    # Save the cropped image
    if type == "person":
        try:
            safe_label(target)
        except ValueError:
            return _unusable_name(target)
        filename = f"{target}.jpg"
        save_path = os.path.join(PEOPLE_DIR, filename)
        with open(save_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
        face_sources.write(save_path, picture=photo.fingerprint)

        # Link this media item as the official profile source in DB
        db.set_person_profile_picture(target, original_id)
        
    elif type == "album":
        album_id = next((album["id"] for album in db.get_albums() if album["name"] == target), None)
        if album_id is not None:
            cover = previews.cover(album_id, photo.id)
            os.makedirs(os.path.dirname(cover), exist_ok=True)
            with open(cover, "wb") as buffer:
                shutil.copyfileobj(file.file, buffer)
            db.set_album_cover(target, photo.id)

    return {"message": "Success"}

@lru_cache(maxsize=256)
def _cut_face(path, content, box):
    """A small JPEG of one face in a photo. `content` is its fingerprint, so
    that a changed photo is cut again."""
    image = read_photo(path)
    x1, y1, x2, y2 = (max(0, int(edge)) for edge in box)
    face = image[y1:y2, x1:x2] if image is not None else None
    if face is None or face.size == 0:
        raise ValueError("there is no face to cut")
    return cv2.imencode(".jpg", previews.shrink(face))[1].tobytes()


@app.get("/person_picture/{name}")
def person_picture(name: str):
    """The saved picture of a person, unless the photo it is from is out of
    view. Then their clearest face in another photo."""
    saved = os.path.join(PEOPLE_DIR, f"{name}.jpg")
    if _can_name_files(name) and os.path.exists(saved):
        source = face_sources.read(saved).get("picture")
        if source is None or photos.may_be_seen(source):
            return CheckedFile(saved)
    for media_id, box in db.clearest_faces(name):
        photo = photos.find(media_id)
        # A box in a video does not say in which second it was.
        if photo is None or photo.video or _file_of(photo) is None:
            continue
        try:
            return Response(_cut_face(photo.path, photo.fingerprint, box), media_type="image/jpeg",
                            headers={"cache-control": "no-cache"})
        except (ValueError, cv2.error):
            continue
    return CheckedFile(PLACEHOLDER)

@app.get("/search_area", response_class=HTMLResponse)
def search_area(request: Request, lat: float = Query(...), lng: float = Query(...), radius: float = Query(5.0)):
    grouped = gallery.nearby_groups(db.search_by_location(lat, lng, radius_km=radius))
    return templates.TemplateResponse(request, "results.html", {
        "request": request,
        "grouped_results": grouped
    })

def _kept_preview(photo):
    """The path of a photo's preview, made now if there is none, or None when
    its file cannot be read. The photo itself is left alone when there is one:
    it may be on a drive that sleeps, or only in a cloud. When a changed file
    is not there now, the preview from before is used."""
    if photo is None:
        return None
    kept = previews.location(photo.fingerprint, photo.video) if photo.fingerprint is not None else None
    if kept is not None and not os.path.exists(kept):
        kept = None
    if kept is not None and not photo.changed:
        return kept
    path = _file_of(photo)
    if path is None:
        return kept
    try:
        content = fingerprint(path)
    except OSError as e:
        print(f"[PREVIEW] Could not read {path}: {e}")
        return None
    kept = previews.location(content, photo.video)
    return kept if os.path.exists(kept) else previews.make(path, content, photo.video)

@app.get("/deleted_picture/{media_id}")
def deleted_picture(request: Request, media_id: int):
    """The preview of a photo in the trash, which has no other address."""
    if not hidden.may_delete(request):
        return hidden.refuse_to_delete()
    kept = _kept_preview(trash.find(media_id))
    return CheckedFile(kept) if kept is not None else JSONResponse({"error": NOT_IN_LIBRARY}, status_code=404)


@app.get("/image_thumb")
@app.get("/video_thumb")
def get_preview(id: int):
    photo = photos.find(id)
    kept = _kept_preview(photo)
    if kept is None:
        if photo is None or _file_of(photo) is None:
            raise _no_file(photo)
        return JSONResponse({"error": "This photo could not be opened."}, status_code=500)
    return CheckedFile(kept)


# Videos that no clip can be made of, by content.
_without_clip = set()
# How long a page waits for one. It is made in any case, for the next time.
CLIP_PATIENCE_SEC = 20


@app.get("/video_clip")
async def get_clip(id: int):
    """A few seconds of a video for the gallery, made when first asked for."""
    photo = await asyncio.to_thread(photos.find, id)
    if photo is None or not photo.video:
        raise _no_file(None)
    content = photo.fingerprint if not photo.changed else None
    if content is None or not os.path.exists(previews.clip_location(content)):
        if content not in _without_clip:
            _photo, path = await _ask_drive(id, _file_of)
            try:
                content = await asyncio.wait_for(scanner.in_own_thread(_make_clip, path), CLIP_PATIENCE_SEC)
            except (OSError, asyncio.TimeoutError) as e:
                if not isinstance(e, BlockingIOError):
                    print(f"[PREVIEW] No clip of {path} yet: {e or 'it takes long'}")
                return JSONResponse({"error": "There is no clip of this video yet."}, status_code=503)
        if content in _without_clip:
            return JSONResponse({"error": "This video could not be opened."}, status_code=404)
    return CheckedFile(previews.clip_location(content))


def _make_clip(path):
    """What is in the video at path, once its clip was made or cannot be."""
    content = fingerprint(path)
    if content not in _without_clip and not os.path.exists(previews.clip_location(content)) \
            and previews.make_clip(path, content) is None:
        _without_clip.add(content)
    return content
