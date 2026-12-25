### backend/api.py
import os
import re
import cv2
import json
import math
import time
import shutil
import asyncio
import datetime
import tempfile
import threading
import mimetypes
from PIL import Image
from PIL.ExifTags import TAGS
from datetime import datetime
from urllib.parse import unquote, urlsplit
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse, FileResponse, RedirectResponse, Response, JSONResponse
from fastapi import FastAPI, File, UploadFile, Form, Request, WebSocket, WebSocketDisconnect, Query, HTTPException
from starlette.background import BackgroundTasks
from database import db
from utils import tag_policy
from config import settings, save_settings, PEOPLE_DIR, PERMANENT_MEDIA_DIR, DB_PATH
from utils.image import (UNSTORABLE_CHARACTERS, bare_label, ensure_people_folder, path_inside,
                         read_identity_embedding, safe_label, write_crop)
import launcher
from backend import auth, gallery, login, updates
from backend.hosts import KnownHostsOnly, parse_hosts
from backend.scanner import scan_unprocessed, periodic_scan, wait_for_models
from analyzer.media_frames import is_supported_media
from analyzer.registry import models, faces_failure_message

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Run before startup
    if not os.path.exists(DB_PATH):
        print("[DB INIT] metadata.db not found. Creating...")
    db.init_db()  # Always safe to call
    if launcher.trying:
        yield
        return
    auth.discard_code()  # one from before a restart no longer works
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

    try:
        yield
    finally:
        preload_stop.set()
        update_task.cancel()
        scan_task.cancel()
        try:
            await scan_task
        except asyncio.CancelledError:
            pass
        except Exception as e:
            print(f"[SCAN ERROR] Background scan ended with an error: {e}")

        indexer_task.cancel()
        try:
            await indexer_task
        except asyncio.CancelledError:
            pass
        except Exception as e:
            print(f"[EMBED ERROR] Indexer ended with an error: {e}")

app = FastAPI(lifespan=lifespan)

# Middleware added later runs earlier, so this is the last check of all.
app.add_middleware(auth.LoginRequired)
app.include_router(login.router)
app.include_router(updates.router)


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
app.mount("/faces", StaticFiles(directory="data/people"), name="faces")


# Configuration
TEMP_UPLOAD_DIR = "./data/uploads_temp"
PERMANENT_DIR = "./media"  # Replace with actual UNC or mount path
THUMBNAIL_DIR = "./static/thumbs"

# Setup static and templates
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

os.makedirs(TEMP_UPLOAD_DIR, exist_ok=True)
os.makedirs(THUMBNAIL_DIR, exist_ok=True)

active_connections = []


@app.get("/", response_class=HTMLResponse, name="homepage")
def homepage(request: Request):
    grouped_results = gallery.home_groups(50, 0)
    return templates.TemplateResponse(request, "index.html", {
        "request": request,
        "grouped_results": grouped_results
    })

def _upload_name(filename):
    """The file name to store an upload under, without any folders the client
    sent, or None when it does not name a photo or video."""
    name = re.split(r"[/\\]", filename or "")[-1]
    name = UNSTORABLE_CHARACTERS.sub("_", name).strip()
    return name if is_supported_media(name) else None


def _stage_upload(name, source):
    """Save an upload in the staging folder and return its path."""
    path = os.path.join(TEMP_UPLOAD_DIR, name)
    try:
        buffer = open(path, "xb")
    except FileExistsError:
        # Another upload has this name. A folder of its own keeps both files,
        # and keeps the name, which the photo will have in the library.
        path = os.path.join(tempfile.mkdtemp(dir=TEMP_UPLOAD_DIR), name)
        buffer = open(path, "xb")
    with buffer:
        shutil.copyfileobj(source, buffer)
    return path


def _remove_if_empty(folder):
    try:
        os.rmdir(folder)
    except OSError:
        pass  # the upload was not moved to the library, so it stays


@app.post("/upload")
def upload_file(background_tasks: BackgroundTasks, file: UploadFile = File(...)):
    # Without the models its analysis would fail and it would never appear.
    failed = models.analysis_failure()
    if failed is not None:
        name, error = failed
        if name == "faces":
            message = f"Analysis is unavailable. {faces_failure_message(error)}"
        else:
            message = (f"Analysis is unavailable: {error}. Connect to the internet and "
                       "restart SortaPix once so its models can download.")
        return JSONResponse({"error": message}, status_code=503)

    filename = _upload_name(file.filename)
    if filename is None:
        return JSONResponse({"error": "Only photos and videos can be uploaded."}, status_code=400)
    temp_path = _stage_upload(filename, file.file)
    # Without move_to_permanent the file stays in staging and is never
    # indexed, because process_file refuses to touch anything outside the
    # media directory.
    background_tasks.add_task(process_upload, temp_path, move_to_permanent=True)
    folder = os.path.dirname(temp_path)
    if folder != TEMP_UPLOAD_DIR:
        background_tasks.add_task(_remove_if_empty, folder)
    return {"status": "upload received", "filename": filename}

# Uploads mostly wait here for their turn to be analyzed. Apart from asyncio's
# own threads, which pages of the website need.
_upload_threads = ThreadPoolExecutor(32, thread_name_prefix="upload")


def _analyze_on_worker(filepath, move_to_permanent):
    """Import and run the analyzer, off the event loop.

    Importing analyzer.categorize costs about four seconds of library loading
    the first time. Doing that in the coroutine body would stall every other
    request during the startup window, before the warm-up thread has finished.
    """
    from analyzer.categorize import process_file

    return process_file(filepath, move_to_permanent=move_to_permanent)

def _learn_on_worker(label, image_path, box, cast_int=False, check_image=False):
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

    image = cv2.imread(image_path)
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

    return learn_face(label, image, (x1, y1, x2, y2)), face_crop

async def process_upload(filepath: str, move_to_permanent: bool = False, broadcast: bool = True):
    print(f"[UPLOAD] Processing uploaded file: {filepath}")

    await wait_for_models()
    try:
        result = await asyncio.get_running_loop().run_in_executor(
            _upload_threads, _analyze_on_worker, filepath, move_to_permanent)
    except Exception as e:
        print(f"[ERROR] Exception during processing {filepath}: {e}")
        return

    # The result is empty for a file that was already indexed or is not media at
    # all, so there is nothing new to announce.
    if broadcast and result:
        # The file may have been moved into the library, so announce where it
        # actually landed rather than where it was staged.
        await broadcast_new_media(result.get("indexed_path", filepath))

BLACKLIST_PATH = "./data/blacklist.json"


def _read_blacklist():
    """Names of the people hidden from the People page."""
    if not os.path.exists(BLACKLIST_PATH):
        return []
    with open(BLACKLIST_PATH, "r") as f:
        return json.load(f)


def _write_blacklist(names):
    with open(BLACKLIST_PATH, "w") as f:
        json.dump(names, f)


def _library_path(path):
    """The absolute path of a file named relative to the library, or None when
    it is outside. A leading slash and either kind of slash are accepted."""
    if not isinstance(path, str):
        return None
    return path_inside(PERMANENT_MEDIA_DIR, path.replace("\\", "/").lstrip("/"))

@app.get("/media_proxy")
def serve_media_proxy(path: str):
    decoded_path = unquote(path)
    normalized_path = os.path.normpath(decoded_path).replace("\\", "/").lstrip("/")

    full_path = path_inside(PERMANENT_MEDIA_DIR, normalized_path)
    print(f"[DEBUG] Requested path: '{path}', Decoded: '{decoded_path}', Normalized: '{normalized_path}', Full: '{full_path}'")

    if full_path is None:
        print(f"[SECURITY ALERT] Forbidden access to: '{normalized_path}'")
        return Response(status_code=403, content="Forbidden")

    if not os.path.exists(full_path):
        print(f"[ERROR] File not found: '{full_path}'")
        return Response(status_code=404, content="Not Found")

    return FileResponse(full_path)

@app.get("/media/{filename}")
def serve_media(filename: str):
    path = path_inside(PERMANENT_DIR, filename)
    if path is None:
        return Response(status_code=403, content="Forbidden")
    return FileResponse(path)

@app.get("/download/{filename}")
def download_media(filename: str):
    path = path_inside(PERMANENT_DIR, filename)
    if path is None:
        return Response(status_code=403, content="Forbidden")
    return FileResponse(path, filename=filename, media_type='application/octet-stream')

@app.get("/search_lazy")
def search_lazy(q: str = "", person: str = "", offset: int = 0, limit: int = 50):
    if person:
        return JSONResponse(content=gallery.person_groups(person, limit, offset))

    if not q:
        return JSONResponse(content=gallery.home_groups(limit, offset))

    from backend.search import combined_search
    return JSONResponse(content=combined_search(q, limit, offset))

@app.post("/scan")
async def trigger_manual_scan():
    asyncio.create_task(scan_unprocessed())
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
        "allowed_hosts": ", ".join(parse_hosts(settings.get("ALLOWED_HOSTS"))), "login_on": auth.is_on()})

@app.post("/settings")
def update_settings(
    request: Request,
    upload_dir: str = Form(...),
    media_dir: str = Form(...),
    thumb_dir: str = Form(...),
    scan_dir: str = Form(...),
    tesseract_path: str = Form(None),
    embedding_search: str = Form(None),
    use_gpu: str = Form(None),
    allowed_hosts: str = Form(None),
):
    new_settings = dict(settings)
    new_settings.update({
        "UPLOAD_DIR": upload_dir,
        "PERMANENT_MEDIA_DIR": media_dir,
        "THUMBNAIL_DIR": thumb_dir,
        "NETWORK_SCAN_DIR": scan_dir,
        "TESSERACT_PATH": tesseract_path.strip() if tesseract_path and tesseract_path.strip() else None,
        "ALLOWED_HOSTS": parse_hosts(allowed_hosts),
    })
    from analyzer.embeddings import MODEL_SPECS
    if embedding_search in ({"off"} | set(MODEL_SPECS)):
        new_settings["EMBEDDING_SEARCH"] = embedding_search
    if use_gpu in ("yes", "no"):
        new_settings["USE_GPU"] = use_gpu == "yes"
    save_settings(new_settings)
    return RedirectResponse(url="/settings", status_code=303)

@app.post("/api/browse")
def browse_system(mode: str = "folder"):
    import tkinter as tk
    from tkinter import filedialog
    
    try:
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True)
        
        if mode == "file":
            path = filedialog.askopenfilename()
        else:
            path = filedialog.askdirectory()
            
        root.destroy()
        return {"path": path}
    except Exception as e:
        print(f"[GUI ERROR] Failed to open picker: {e}")
        return {"error": str(e)}

# Album overview page
@app.get("/albums", response_class=HTMLResponse, name="albums_page")
def albums_page(request: Request):
    albums = db.get_albums()
    return templates.TemplateResponse(request, "albums.html", {
        "request": request,
        "albums": albums
    })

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
    return templates.TemplateResponse(request, "map.html", {"request": request})

@app.get("/map_data")
def map_data():
    return JSONResponse(db.get_all_gps_locations())

@app.get("/people", response_class=HTMLResponse, name="people_page")
def people_page(request: Request):
    blacklist = _read_blacklist()

    people = []
    for filename in os.listdir(PEOPLE_DIR):
        if filename.lower().endswith((".jpg", ".jpeg", ".png")):
            label = os.path.splitext(filename)[0]
            if label not in blacklist:
                # Always use the file in PEOPLE_DIR as the source of truth
                # This ensures cropped avatars are displayed correctly
                thumb = f"/faces/{filename}"
                
                people.append({
                    "name": label,
                    "thumb": thumb
                })

    return templates.TemplateResponse(request, "people.html", {"request": request, "people": people})


@app.get("/api/people")
def get_people_list():
    blacklist = _read_blacklist()

    people = []
    for filename in os.listdir(PEOPLE_DIR):
        if filename.lower().endswith((".jpg", ".jpeg", ".png")):
            label = os.path.splitext(filename)[0]
            if label not in blacklist:
                thumb = f"/faces/{filename}"

                people.append({
                    "name": label,
                    "thumb": thumb
                })
    
    # Sort alphabetically
    people.sort(key=lambda x: x["name"])
    return JSONResponse(content=people)

@app.get("/people/{name}", response_class=HTMLResponse)
def people_profile(request: Request, name: str):
    grouped_results = gallery.person_groups(name, 50, 0)

    return templates.TemplateResponse(request, "profile.html", {
        "request": request,
        "grouped_results": grouped_results,
        "person_name": name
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
        print(f"[CLEANUP] Removed old thumbnail: {old_crop}")
    else:
        os.rename(old_crop, new_crop)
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
    if os.path.exists(old_npy):
        new_crop = os.path.join(PEOPLE_DIR, f"{new_name}.jpg")
        if (not _is_same_file(old_npy, new_npy)
                and read_identity_embedding(new_crop, EMBEDDING_DIM) is not None):
            os.remove(old_npy)
        else:
            os.replace(old_npy, new_npy)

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
        for filename in os.listdir(old_refs):
            src = os.path.join(old_refs, filename)
            dst = os.path.join(new_refs, filename)
            if os.path.exists(dst):
                stem, ext = os.path.splitext(filename)
                counter = 1
                while os.path.exists(dst):
                    dst = os.path.join(new_refs, f"{stem}_{counter}{ext}")
                    counter += 1
            shutil.move(src, dst)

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

    media_path = data.get("media_path")
    action = data.get("action")
    tag = tag_policy.normalize_user_tag(data.get("tag"))

    if not isinstance(media_path, str) or not media_path:
        return JSONResponse({"error": "media_path must be a non-empty string"}, status_code=400)
    if tag is None or action not in db.TAG_ACTIONS:
        return JSONResponse(
            {
                "error": f"media_path, a tag of 1 to {tag_policy.MAX_USER_TAG_LENGTH} characters with no comma, "
                         "and an action of add, remove, or confirm are required"
            },
            status_code=400,
        )

    try:
        found = db.set_object_tag(media_path, tag, action)
    except Exception as e:
        print(f"[DB ERROR] Failed to {action} tag {tag!r} on {media_path!r}: {e}")
        return JSONResponse({"error": "internal error"}, status_code=500)

    if not found:
        return JSONResponse({"error": f"Media not found: {media_path}"}, status_code=404)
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
async def get_stack(path: str = ""):
    from database import stack_store

    def members():
        media_id = db.media_id_for_path(path)
        return stack_store.stack_paths(media_id) if media_id is not None else []

    return JSONResponse({"members": await asyncio.to_thread(members)})


async def _stack_action(request, action):
    from database import stack_store
    data, error = await _json_object(request)
    if error:
        return error
    path = data.get("path")
    if not isinstance(path, str) or not path:
        return JSONResponse({"error": "path is required"}, status_code=400)
    media_id = await asyncio.to_thread(db.media_id_for_path, path)
    if media_id is None:
        return JSONResponse({"error": "This photo is not in the library."}, status_code=404)
    changed = await asyncio.to_thread(getattr(stack_store, action), media_id)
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
    paths = data.get("paths")
    if not isinstance(paths, list) or not all(isinstance(p, str) and p for p in paths):
        return JSONResponse({"error": "paths must be a list of photo paths"}, status_code=400)
    unique = list(dict.fromkeys(paths))
    if len(unique) < 2:
        return JSONResponse({"error": "Pick at least two photos to stack."}, status_code=400)

    def run():
        ids = [db.media_id_for_path(p) for p in unique]
        if any(i is None for i in ids):
            raise ValueError("One of these photos is no longer in the library.")
        stack_store.stack_together(ids)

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
    media_path, box = data.get("media_path"), data.get("box")
    # "name" may hold several names separated by commas; "names" is a list.
    if "names" in data:
        names = data["names"]
        names_ok = isinstance(names, list) and names and all(isinstance(n, str) for n in names)
    else:
        names = data.get("name")
        names_ok = isinstance(names, str)
    if (not isinstance(media_path, str) or not names_ok or not isinstance(box, list)
            or len(box) != 4
            or not all(isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) for c in box)):
        return JSONResponse({"error": "media_path, a name (or a names list), and a box of four finite numbers "
                                      "are required"}, status_code=400)
    try:
        added = await asyncio.to_thread(custom_tags.add_examples, names, media_path, box)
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
    media_path = data.get("media_path")
    new_name = data.get("new_name")
    old_name = data.get("old_name")
    box = data.get("box") # [x1, y1, x2, y2]

    if not media_path or not new_name or not box:
        return JSONResponse({"error": "Missing parameters"}, status_code=400)
    try:
        new_name = safe_label(new_name)
    except ValueError:
        return _unusable_name(new_name)
    full_path = _library_path(media_path)
    if full_path is None:
        return JSONResponse({"error": "This photo is not in the library."}, status_code=400)

    # 1. Update Database
    try:
        db.correct_face_tag(media_path, old_name, new_name, box)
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
        learned, _ = await asyncio.to_thread(
            _learn_on_worker, new_name, full_path, box, check_image=True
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
    media_path = data.get("media_path")
    name = data.get("name")
    box = data.get("box") # [x1, y1, x2, y2]

    if not media_path or not name or not box:
        return JSONResponse({"error": "Missing parameters"}, status_code=400)
    try:
        name = safe_label(name)
    except ValueError:
        return _unusable_name(name)
    full_path = _library_path(media_path)
    if full_path is None:
        return JSONResponse({"error": "This photo is not in the library."}, status_code=400)

    try:
        if not os.path.exists(full_path):
            raise FileNotFoundError("Image not found on disk")
        
        # 1. Update Database with new Face
        # add_manual_face inserts one face entry without running a full scan
        db.add_manual_face(media_path, name, box)

        # 2. Extract Crop for Training and Train Model
        # learn_face saves its own reference crop plus a matching .npy
        # embedding; writing one here too would leave a duplicate crop with
        # no embedding beside it. The decode and crop happen on the
        # worker thread as well, since a full-resolution photo can cost 100
        # to 400ms to decode.
        learned, face_crop = await asyncio.to_thread(
            _learn_on_worker, name, full_path, box, cast_int=True
        )

        # Ensure profile thumbnail exists
        thumb_path = os.path.join(PEOPLE_DIR, f"{name}.jpg")
        if not os.path.exists(thumb_path):
             write_crop(thumb_path, face_crop)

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
        for path in (os.path.join(PEOPLE_DIR, f"{name}.jpg"), os.path.join(PEOPLE_DIR, f"{name}.npy")):
            if os.path.exists(path):
                os.remove(path)
        shutil.rmtree(os.path.join(PEOPLE_DIR, name), ignore_errors=True)
    # The name may be used again for someone new, who must not start out hidden.
    blacklist = _read_blacklist()
    if name in blacklist:
        _write_blacklist([hidden for hidden in blacklist if hidden != name])


@app.post("/not_a_face")
async def not_a_face(request: Request):
    """Remove one wrongly detected face from a photo, and only that one."""
    from analyzer.identities import UNNAMED_LABEL_PATTERN

    data = await request.json()
    media_path = data.get("media_path")
    box = data.get("box") # [x1, y1, x2, y2]

    if not media_path or not _is_box(box):
        return JSONResponse({"error": "Missing parameters"}, status_code=400)
    if _library_path(media_path) is None:
        return JSONResponse({"error": "This photo is not in the library."}, status_code=400)

    unseen = db.reject_face(media_path.replace("\\", "/").lstrip("/"), box)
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

def safe_exif_value(value):
    try:
        # Attempt conversion to float
        return float(value)
    except:
        try:
            return str(value)
        except:
            return None

@app.get("/metadata/{filename:path}")
def get_full_metadata(filename: str):
    from config import PERMANENT_MEDIA_DIR
    from database import db
    from PIL import Image
    from PIL.ExifTags import TAGS
    import mimetypes, os, sqlite3
    from urllib.parse import unquote

    try:
        filename = unquote(filename)
        rel_path = os.path.normpath(filename).replace("\\", "/").lstrip("/")
        abs_path = path_inside(PERMANENT_MEDIA_DIR, rel_path)

        if abs_path is None or not os.path.exists(abs_path):
            print(f"[METADATA ERROR] File not found or access denied: {rel_path}")
            return JSONResponse({"error": f"File not found or access denied: {filename}"}, status_code=404)

        result = {"filename": rel_path}

        # 1. File system metadata
        try:
            stat = os.stat(abs_path)
            result["size_bytes"] = stat.st_size
            result["created"] = stat.st_ctime
            result["modified"] = stat.st_mtime
        except Exception as e:
            print(f"[METADATA WARN] Failed to get file stats: {e}")

        # 2. DB metadata (faces, objects, scenes, etc.)
        # DB stores relative paths like 'folder/file.jpg'. Ensure slashes match.
        db_path_query = rel_path.replace("\\", "/")
        try:
            db_data = db.get_metadata(db_path_query)
            if db_data:
                result["suggestions"] = db_data.pop("suggestions", [])
                result["tags"] = db_data
            else:
                 print(f"[METADATA INFO] No DB tags found for {db_path_query}")
        except Exception as e:
            print(f"[METADATA WARN] DB query failed: {e}")

        # GPS from DB
        try:
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            cursor.execute("""
                SELECT GPS.Latitude, GPS.Longitude
                FROM Media
                JOIN GPS ON Media.ID = GPS.Media_ID_FKey
                WHERE Media.Path = ?
            """, (db_path_query,))
            gps_row = cursor.fetchone()
            conn.close()

            if gps_row:
                result["gps"] = {
                    "Latitude": round(gps_row[0], 6),
                    "Longitude": round(gps_row[1], 6)
                }
        except Exception as e:
             print(f"[METADATA WARN] GPS query failed: {e}")

        # 3. Image-specific metadata
        mime_type, _ = mimetypes.guess_type(abs_path)
        if mime_type and mime_type.startswith("image"):
            try:
                image = Image.open(abs_path)
                result["dimensions"] = image.size

                exif_data = image._getexif()
                if exif_data:
                    def safe_exif_value(value):
                        try:
                            return float(value)
                        except:
                            try:
                                return str(value)
                            except:
                                return None

                    exif = {
                        TAGS.get(tag): safe_exif_value(value)
                        for tag, value in exif_data.items()
                        if tag in TAGS
                    }
                    result["exif"] = exif
            except Exception as e:
                print(f"[METADATA WARN] EXIF extraction failed: {e}")
                result["exif_error"] = str(e)

        return JSONResponse(result)

    except Exception as e:
        print(f"[METADATA CRITICAL] Unexpected error: {e}")
        return JSONResponse({"error": str(e)}, status_code=500)


@app.delete("/delete/{filename}")
def delete_file(filename: str):
    from config import PERMANENT_MEDIA_DIR, PEOPLE_DIR
    import os

    media_root = os.path.abspath(PERMANENT_MEDIA_DIR)
    abs_path = os.path.abspath(os.path.join(PERMANENT_MEDIA_DIR, filename))
    try:
        contained = os.path.commonpath([abs_path, media_root]) == media_root
    except ValueError:
        contained = False  # different drives on Windows, so it cannot be under the root
    if not contained:
        return JSONResponse({"error": "Invalid path"}, status_code=400)

    thumb_dir = os.path.abspath(os.path.join("static", "thumbs"))
    thumb_path = os.path.abspath(os.path.join(thumb_dir, f"{os.path.splitext(filename)[0]}.jpg"))
    try:
        thumb_contained = os.path.commonpath([thumb_path, thumb_dir]) == thumb_dir
    except ValueError:
        thumb_contained = False
    if not thumb_contained:
        return JSONResponse({"error": "Invalid path"}, status_code=400)

    if os.path.exists(abs_path):
        os.remove(abs_path)
        db.delete_metadata(filename)
        if os.path.exists(thumb_path):
            os.remove(thumb_path)
        return JSONResponse({"message": f"{filename} deleted."})
    return JSONResponse({"error": "File not found"}, status_code=404)


@app.post("/rename_file")
async def rename_file(request: Request):
    import sqlite3
    data = await request.json()
    old_name = data.get("old_name")
    new_name = data.get("new_name")

    if not old_name or not new_name:
        return JSONResponse({"error": "Missing parameters"}, status_code=400)

    old_path = path_inside(PERMANENT_DIR, old_name)
    new_path = path_inside(PERMANENT_DIR, new_name)
    if old_path is None or new_path is None:
        return JSONResponse({"error": "Invalid path"}, status_code=400)

    # Otherwise a web page uploaded as a photo could be turned back into one.
    same_kind = os.path.splitext(old_path)[1].lower() == os.path.splitext(new_path)[1].lower()
    if not same_kind and not is_supported_media(new_path):
        return JSONResponse({"error": "The new name must end like a photo or video, such as .jpg."}, status_code=400)

    if not os.path.exists(old_path):
        return JSONResponse({"error": "Original file not found"}, status_code=404)

    if os.path.exists(new_path):
        return JSONResponse({"error": "Target name already exists"}, status_code=400)

    # Rename file
    os.rename(old_path, new_path)

    # Rename associated thumbnail
    old_thumb = os.path.join(THUMBNAIL_DIR, f"{os.path.splitext(old_name)[0]}.jpg")
    new_thumb = os.path.join(THUMBNAIL_DIR, f"{os.path.splitext(new_name)[0]}.jpg")
    if os.path.exists(old_thumb):
        os.rename(old_thumb, new_thumb)

    # Update database row to match new file path
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("UPDATE Media SET Path = ? WHERE Path = ?", (new_name, old_name))
    conn.commit()
    conn.close()

    return JSONResponse({"message": f"{old_name} renamed to {new_name}"})

@app.post("/open_directory")
def open_directory(path: str):
    import subprocess
    import os
    from config import PERMANENT_MEDIA_DIR
    from urllib.parse import unquote

    # Decode and normalize path relative to media directory
    decoded_path = unquote(path)
    rel_path = os.path.normpath(decoded_path).replace("\\", "/").lstrip("/")
    abs_path = path_inside(PERMANENT_MEDIA_DIR, rel_path)

    # Security check: ensure we are inside the media directory
    if abs_path is None:
        return JSONResponse({"error": "Forbidden path"}, status_code=403)

    if not os.path.exists(abs_path):
        return JSONResponse({"error": f"Path not found: {abs_path}"}, status_code=404)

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
async def similar_page(request: Request, path: str = ""):
    from backend import similar
    status, groups = await asyncio.to_thread(similar.similar_page, path)
    return templates.TemplateResponse(request, "results.html", {
        "request": request,
        "grouped_results": groups,
        "description_status": status,
        "page_title": "Similar",
        "page_subtitle": "Photos and videos that look like this one",
    })


@app.get("/similar_lazy")
async def similar_lazy(path: str = "", offset: int = 0, limit: int = 50):
    from backend import similar
    return JSONResponse(content=await asyncio.to_thread(similar.similar_lazy, path, offset, limit))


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

def build_media_message(path):
    """Websocket payload for a newly available media file.

    Returns None when the path escapes PERMANENT_MEDIA_DIR or does not exist,
    so callers never broadcast something a client cannot fetch.
    """
    abs_path = os.path.abspath(path)

    try:
        rel_path = os.path.relpath(abs_path, os.path.abspath(PERMANENT_MEDIA_DIR)).replace("\\", "/")
    except ValueError:
        # Windows raises when the two paths sit on different drives, which is
        # exactly what a mapped network scan folder looks like.
        print(f"[SECURITY] Refusing to broadcast a path on another drive: {abs_path}")
        return None

    if rel_path.startswith("..") or not os.path.exists(abs_path):
        print(f"[SECURITY] Refusing to broadcast unsafe path: {rel_path}")
        return None

    return {"type": "new_media", "path": rel_path}


async def broadcast_new_media(path):
    message = build_media_message(path)
    if message is None:
        return

    print(f"[BROADCAST] New file available: {message['path']}")
    payload = json.dumps(message)

    for ws in list(active_connections):
        try:
            if not auth.allows(ws):  # signed out since it connected
                active_connections.remove(ws)
                await ws.close(code=1008)
                continue
            await ws.send_text(payload)
        except Exception as e:
            print(f"[WS ERROR] Failed to send to client, removing: {e}")
            if ws in active_connections:
                active_connections.remove(ws)

print("[DEBUG] WebSocket route active: /ws/updates")


@app.post("/blacklist_person")
async def blacklist_person(request: Request):
    data = await request.json()
    name = data.get("name")
    if not name:
        return JSONResponse({"error": "No name provided"}, status_code=400)

    os.makedirs("./data", exist_ok=True)
    blacklist = _read_blacklist()

    if name not in blacklist:
        blacklist.append(name)
        _write_blacklist(blacklist)

    return JSONResponse({"message": f"{name} hidden from view"})

@app.get("/person_details/{name}")
def person_details(name: str):
    import sqlite3
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    paths = db.search_faces_only(name)
    if not paths:
        return JSONResponse({"error": f"No media for {name}"}, status_code=404)

    images = [p for p in paths if not p.lower().endswith(('.mp4', '.mov', '.avi', '.mkv'))]
    videos = [p for p in paths if p not in images]

    sizes = []
    timestamps = []

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    for p in paths:
        abs_path = os.path.join(PERMANENT_MEDIA_DIR, p)
        if os.path.exists(abs_path):
            sizes.append(os.stat(abs_path).st_size)
            ts = extract_exif_date(abs_path)
            if ts:
                timestamps.append(ts)

    common_objects = db.get_common_objects_for_face(name)

    return JSONResponse({
    "total": len(paths),
    "images": len(images),
    "videos": len(videos),
    "min_size": min(sizes) if sizes else 0,
    "max_size": max(sizes) if sizes else 0,
    "first_seen": min(timestamps) if timestamps else None,
    "last_seen": max(timestamps) if timestamps else None,
    "objects": common_objects or []
})

@app.get("/export_person/{name}")
def export_person(name: str):
    import zipfile
    from io import BytesIO
    from fastapi.responses import StreamingResponse

    paths = db.search_faces_only(name)
    if not paths:
        return JSONResponse({"error": f"No media found for {name}"}, status_code=404)

    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as zipf:
        for file in paths:
            abs_path = os.path.join(PERMANENT_MEDIA_DIR, file)
            if os.path.exists(abs_path):
                zipf.write(abs_path, arcname=file)

    buffer.seek(0)
    return StreamingResponse(buffer, media_type="application/zip", headers={
        "Content-Disposition": f"attachment; filename={name}_collection.zip"
    })


@app.post("/create_album_from_person")
async def create_album_from_person(request: Request):
    data = await request.json()
    name = data.get("name")
    if not name:
        return JSONResponse({"error": "Missing name"}, status_code=400)
    try:
        folder = safe_label(name)
    except ValueError:
        return _unusable_name(name)

    album_path = os.path.join(PERMANENT_MEDIA_DIR, "albums", folder)
    os.makedirs(album_path, exist_ok=True)

    for file in db.search_faces_only(name):
        src = os.path.join(PERMANENT_MEDIA_DIR, file)
        dst = os.path.join(album_path, os.path.basename(file))
        if os.path.exists(src) and not os.path.exists(dst):
            shutil.copy2(src, dst)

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
    filename = data.get("filename")
    album = data.get("album")

    if not filename or not album:
        return JSONResponse({"error": "Missing fields"}, status_code=400)

    db.create_album(album)  # Create album if it doesn't exist
    db.add_media_to_album(album, filename)  # Associate the file with the album

    return JSONResponse({"message": f"Added to album: {album}"})

@app.post("/set_album_cover")
async def set_album_cover(request: Request):
    data = await request.json()
    album = data.get("album")
    filename = data.get("filename")
    if not album or not filename:
        return JSONResponse({"error": "Missing parameters"}, status_code=400)
    db.set_album_cover(album, filename)
    return JSONResponse({"message": f"Album cover set for {album}"})

@app.post("/set_profile_picture")
async def set_profile_picture(request: Request):
    data = await request.json()
    person = data.get("person")
    filename = data.get("filename")
    if not person or not filename:
        return JSONResponse({"error": "Missing parameters"}, status_code=400)
    db.set_person_profile_picture(person, filename)
    return JSONResponse({"message": f"Profile picture set for {person}"})

@app.delete("/delete_album/{album_id}")
def delete_album(album_id: int):
    import sqlite3
    from config import DB_PATH

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    # Remove all associated media first
    cursor.execute("DELETE FROM AlbumXREFMedia WHERE Album_ID_FKey = ?", (album_id,))
    # Then remove the album itself
    cursor.execute("DELETE FROM Album WHERE ID = ?", (album_id,))

    conn.commit()
    conn.close()

    thumb_path = f"static/thumbs/album_{album_id}.jpg"
    if os.path.exists(thumb_path):
        os.remove(thumb_path)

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
async def save_avatar(
    file: UploadFile = File(...),
    type: str = Form(...),
    target: str = Form(...),
    original_path: str = Form(...)
):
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
        
        # Link this media item as the official profile source in DB
        db.set_person_profile_picture(target, original_path)
        
    elif type == "album":
        # For albums, we'll store the cover in thumbs but also record the source
        import sqlite3
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT ID FROM Album WHERE Name = ?", (target,))
        row = cursor.fetchone()
        if row:
            album_id = row[0]
            filename = f"album_{album_id}.jpg"
            save_path = os.path.join(THUMBNAIL_DIR, filename)
            with open(save_path, "wb") as buffer:
                shutil.copyfileobj(file.file, buffer)
            
            db.set_album_cover(target, original_path)
        conn.close()

    return {"message": "Success"}

@app.get("/api/person_avatar/{name}")
def get_person_avatar(name: str):
    from urllib.parse import unquote
    name = unquote(name)
    path = os.path.join(PEOPLE_DIR, f"{name}.jpg")
    if _can_name_files(name) and os.path.exists(path):
        return FileResponse(path)
    return FileResponse("static/video-placeholder.png")

@app.get("/search_area", response_class=HTMLResponse)
def search_area(request: Request, lat: float = Query(...), lng: float = Query(...), radius: float = Query(5.0)):
    paths = db.search_by_location(lat, lng, radius_km=radius)
    grouped = gallery.nearby_groups(paths)
    return templates.TemplateResponse(request, "results.html", {
        "request": request,
        "grouped_results": grouped
    })

def extract_exif_date(path):
    try:
        if not path.lower().endswith((".jpg", ".jpeg", ".png")):
            return None
        image = Image.open(path)
        exif_data = image._getexif()
        if not exif_data:
            return None
        for tag, value in exif_data.items():
            if TAGS.get(tag) == "DateTimeOriginal":
                return datetime.strptime(value, "%Y:%m:%d %H:%M:%S").timestamp()
    except Exception as e:
        print(f"[EXIF WARN] Failed EXIF timestamp for {path}: {e}")
    return None

def generate_image_thumbnail(image_path, size=(320, 240)):
    try:
        image = cv2.imread(image_path)
        if image is None:
            print(f"[THUMB] Failed to load image: {image_path}")
            return None
        thumb = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
        return thumb
    except Exception as e:
        print(f"[THUMB ERROR] Could not generate thumbnail for {image_path}: {e}")
        return None

@app.get("/image_thumb")
def get_image_thumbnail(path: str):
    import io
    from fastapi.responses import FileResponse
    from config import PERMANENT_MEDIA_DIR, THUMBNAIL_DIR
    from utils.image import generate_image_thumbnail
    import hashlib

    # Validate path
    decoded = unquote(path)
    rel_path = os.path.normpath(decoded).replace("\\", "/").lstrip("/")
    full_path = path_inside(PERMANENT_MEDIA_DIR, rel_path)
    if full_path is None:
        return JSONResponse({"error": "Invalid path"}, status_code=403)
    
    # Calculate cache path
    # Use a hash of the relative path to avoid issues with deep directories or special chars
    path_hash = hashlib.md5(rel_path.encode('utf-8')).hexdigest()
    cache_filename = f"{path_hash}.jpg"
    cache_path = os.path.join(THUMBNAIL_DIR, "images", cache_filename)

    # Return cached if exists
    if os.path.exists(cache_path):
        return FileResponse(cache_path)

    if not os.path.exists(full_path):
        return JSONResponse({"error": "File not found"}, status_code=404)

    # Generate and save
    thumb = generate_image_thumbnail(full_path, output_path=cache_path)
    if thumb is None:
        return JSONResponse({"error": "Thumbnail generation failed"}, status_code=500)

    return FileResponse(cache_path)

@app.get("/video_thumb")
def get_video_thumbnail(path: str):
    import io
    from fastapi.responses import FileResponse
    from config import PERMANENT_MEDIA_DIR, THUMBNAIL_DIR
    from utils.image import extract_video_thumbnail
    import hashlib

    # Validate path
    decoded = unquote(path)
    rel_path = os.path.normpath(decoded).replace("\\", "/").lstrip("/")
    full_path = path_inside(PERMANENT_MEDIA_DIR, rel_path)
    if full_path is None:
        return JSONResponse({"error": "Invalid path"}, status_code=403)

    # Calculate cache path
    path_hash = hashlib.md5(rel_path.encode('utf-8')).hexdigest()
    cache_filename = f"{path_hash}.jpg"
    cache_path = os.path.join(THUMBNAIL_DIR, "videos", cache_filename)

    # Return cached if exists
    if os.path.exists(cache_path):
        return FileResponse(cache_path)

    if not os.path.exists(full_path):
        return JSONResponse({"error": "File not found"}, status_code=404)

    # Generate and save
    thumb = extract_video_thumbnail(full_path, output_path=cache_path)
    if thumb is None:
        # Fallback to serving generated bytes if save failed but generation worked (unlikely)
        return JSONResponse({"error": "Thumbnail generation failed"}, status_code=500)

    return FileResponse(cache_path)

def normalize_rel_path(path: str) -> str:
    decoded = unquote(path)
    rel = os.path.normpath(decoded).replace("\\", "/")
    if ".." in rel or rel.startswith("/"):
        raise HTTPException(status_code=403, detail="Forbidden path")
    return rel