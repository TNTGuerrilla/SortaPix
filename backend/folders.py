"""The page where people choose folders, and what its buttons do."""
import asyncio
import os

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, StrictBool

import launcher
from backend import counting, first_start, host_link, relocate, scanner, survey, users
from backend.pages import templates
from database import folders

CANNOT_OPEN = "SortaPix cannot open this folder. Check the address, and that the computer it is on is turned on."
NOT_LISTED = "This folder is not on the list."


def login_first():
    return ("To add or move folders from another device, first turn on the login. On the computer that runs SortaPix, "
            f"{launcher.how_to('users')}. Without a login, anyone on your network could add any folder of that computer, and see "
            "the photos in it.")


router = APIRouter()


def _may_name_places(request):
    # With the login on, only those who signed in get this far.
    return users.is_on() or first_start.may_set_up(request)


def refusal(request):
    """Why someone cannot add a folder from here, or ""."""
    return "" if _may_name_places(request) else login_first()


def only_trusted(request: Request):
    """For routes that open any address they are given."""
    if not _may_name_places(request):
        raise host_link.NotOnHost(login_first())


def _refuse(message, status=400):
    return JSONResponse({"error": message}, status_code=status)


async def _ask_disk(function, *args):
    """What a function that reads a folder returns, or None when the folder
    cannot be read or takes too long to answer."""
    try:
        return await asyncio.wait_for(scanner.in_own_thread(function, *args), scanner.PATIENCE_SEC)
    except (OSError, ValueError, asyncio.TimeoutError):
        return None


def _place(path):
    """(cleaned path, the listed folder it lies in). Raises ValueError for a
    place outside the listed folders."""
    path = folders.clean(path)
    folder = folders.folder_for(path)
    if folder is None:
        raise ValueError(NOT_LISTED)
    return path, folder


@router.get("/folders", response_class=HTMLResponse)
def folders_page(request: Request):
    return templates.TemplateResponse(request, "folders.html", {
        "request": request, "refusal": refusal(request)})


@router.get("/api/folders")
def overview():
    """Everything about the listed folders. Does not look into them, because
    the page asks often, and a drive would never get to sleep."""
    # Asked first: what a scan has found is stored before it ends.
    busy = {folder.id for folder in folders.listed() if scanner.is_busy(folder.id)}
    listed, rules = folders.listed(), folders.rules()
    amounts = _amounts([folder.path for folder in listed])
    return {"uploads_to": folders.uploads_folder(), "folders": [{
        "id": folder.id, "address": folder.path, "name": folder.path, "network": folders.on_network(folder.path),
        "state": folder.state, "scanning": folder.id in busy, **amounts[folder.path],
        "scanned": folder.last_scan, "only_online": folder.only_online, "uploads": folder.uploads, "included": rules.included(folder.path),
        "mixed": rules.mixed(folder.path), "has_subfolders": True} for folder in listed]}


def _amounts(paths):
    """How much of each folder is in the library, and how much the scan that
    runs now will add."""
    # What waits is asked first, so that no file is missing from both.
    waiting, on_their_way = scanner.waiting_in_each(paths)
    counts, stored = folders.counts_and_stored(paths, [file.path for file in on_their_way])
    there = [(set(folders.and_above(folders.key(file.path))), file.size) for file in on_their_way if file.path in stored]
    found = {}
    for path in paths:
        (photos, size, direct), (items, items_size) = counts[path], waiting[path]
        twice = [its_size for around, its_size in there if folders.key(path) in around]
        found[path] = {"photos": photos, "size": size, "direct": direct,
                       "waiting": items - len(twice), "waiting_size": items_size - sum(twice)}
    return found


async def _may_be_added(request, address):
    """The cleaned address of a folder that someone wants to add, or None."""
    try:
        path = folders.clean(address)
    except ValueError:
        return None
    if folders.key(path) not in map(folders.key, await asyncio.to_thread(folders.known)):
        only_trusted(request)  # anyone may bring back one that was on the list
    return path


async def _to_be_added(request, address):
    """The same, or None when it cannot be opened."""
    path = await _may_be_added(request, address)
    return path if path is not None and await _ask_disk(folders.opens, path) else None


@router.post("/api/folders/look")
async def look_before_adding(request: Request, address: str = Body(), path: str | None = Body(None)):
    """The subfolders of a folder, or of the place `path` in it, with their
    checkboxes as they would be if it were added now. Changes nothing."""
    address = await _to_be_added(request, address)
    if address is None:
        return _refuse(CANNOT_OPEN)
    try:
        path = address if path is None else folders.clean(path)
    except ValueError:
        return _refuse(CANNOT_OPEN)
    if folders.key(address) not in folders.and_above(folders.key(path)):
        return _refuse(CANNOT_OPEN)
    found = await _ask_disk(survey.subfolders, path, address)
    if found is None:
        return _refuse(CANNOT_OPEN)
    rules = await asyncio.to_thread(folders.rules_after_adding, address)
    around = await asyncio.to_thread(folders.folder_for, address)
    if folders.key(path) == folders.key(address) and not (around and folders.key(around.path) == folders.key(address)):
        counting.start(address)
    return {"address": address, "part_of": around and around.path, "included": rules.included(address),
            "mixed": rules.mixed(address), "subfolders": await asyncio.to_thread(_describe, found, rules)}


class Choice(BaseModel):
    path: str
    included: StrictBool


@router.post("/api/folders/count")
async def count(request: Request, address: str = Body(), paths: list[str] = Body([]), choices: list[Choice] = Body([])):
    """How much is in a folder that someone looks at before adding it, as far
    as it is counted: in the places `paths` in it, and with these checkboxes."""
    path = await _may_be_added(request, address)
    counted = path and counting.running(path)
    if not counted:
        if path is None or not await _ask_disk(folders.opens, path):
            return _refuse(CANNOT_OPEN)
        counted = counting.start(path)
    try:
        chosen = await asyncio.to_thread(counted.chosen, [(choice.path, choice.included) for choice in choices])
    except ValueError:
        chosen = None  # adding it will say why
    return {"folders": {place: counted.of(place) for place in paths}, "chosen": chosen}


@router.post("/api/folders")
async def add_folder(request: Request, address: str = Body(), choices: list[Choice] = Body([])):
    path = await _to_be_added(request, address)
    if path is None:
        return _refuse(CANNOT_OPEN)
    try:
        added = await asyncio.to_thread(folders.add, path, [(choice.path, choice.included) for choice in choices])
    except folders.UploadsHere as e:
        return _refuse(str(e))
    except ValueError:
        return _refuse(NOT_LISTED)
    counting.stop(path)
    scanner.request_scan(added["id"], added["path"] if added["ticked"] else None)
    return {"id": added["id"], "address": added["path"], "ticked": added["ticked"]}


@router.post("/api/folders/browse", dependencies=[Depends(host_link.only_on_host)])
def browse():
    """The folder that someone at this computer picks: "" when they cancel,
    None when no window can be shown."""
    try:
        return {"path": host_link.pick("folder")}
    except Exception as e:
        print(f"[FOLDERS] Could not open the folder window: {e}")
        return {"path": None}


@router.post("/api/folders/subfolders")
async def subfolders(path: str = Body(embed=True)):
    try:
        path, folder = await asyncio.to_thread(_place, path)
    except ValueError:
        return _refuse(NOT_LISTED, 403)
    if folder.state == folders.READY:
        found = await _ask_disk(survey.subfolders, path, folder.path)
        if found is None:
            return _refuse(CANNOT_OPEN)
    else:
        found = await asyncio.to_thread(folders.known_subfolders, path)
    return {"subfolders": await asyncio.to_thread(_describe, found)}


def _describe(found, rules=None):
    rules, amounts = rules or folders.rules(), _amounts([path for path, _deeper in found])
    return [{"address": path, "name": os.path.basename(path), **amounts[path],
             "included": rules.included(path), "mixed": rules.mixed(path), "has_subfolders": deeper}
            for path, deeper in found]


@router.post("/api/folders/choose")
async def choose(path: str = Body(), included: bool = Body(strict=True)):
    try:
        path, folder = await asyncio.to_thread(_place, path)
        await asyncio.to_thread(folders.choose, path, included)
    except folders.UploadsHere as e:
        return _refuse(str(e))
    except ValueError:
        return _refuse(NOT_LISTED, 403)
    if included:
        scanner.request_scan(folder.id, path)
    else:
        scanner.leave_out(path)
    return {"included": included}


@router.post("/api/folders/{folder_id}/rescan")
async def rescan(folder_id: int, path: str | None = Body(None, embed=True)):
    if await asyncio.to_thread(folders.get, folder_id) is None:
        return _refuse(NOT_LISTED, 404)
    if path is not None:
        try:
            path, folder = await asyncio.to_thread(_place, path)
        except ValueError:
            folder = None
        if folder is None or folder.id != folder_id:
            return _refuse(NOT_LISTED, 403)
    scanner.request_scan(folder_id, path)
    return {"scanning": True}


def _change(folder_id, change):
    if folders.get(folder_id) is None:
        return _refuse(NOT_LISTED, 404)
    try:
        change(folder_id)
    except ValueError as e:
        return _refuse(str(e))
    return {"done": True}


@router.post("/api/folders/{folder_id}/remove")
def remove(folder_id: int):
    folder = folders.get(folder_id)
    done = _change(folder_id, folders.remove)
    if folder and folders.get(folder_id) is None:
        scanner.leave_out(folder.path)
    return done


@router.post("/api/folders/{folder_id}/uploads")
def use_for_uploads(folder_id: int):
    return _change(folder_id, folders.use_for_uploads)


@router.post("/api/folders/{folder_id}/empty")
def empty_on_purpose(folder_id: int):
    return _change(folder_id, folders.accept_empty)


@router.post("/api/folders/{folder_id}/compare", dependencies=[Depends(only_trusted)])
async def compare(folder_id: int, address: str = Body(embed=True)):
    if await asyncio.to_thread(folders.get, folder_id) is None:
        return _refuse(NOT_LISTED, 404)
    try:
        path = folders.clean(address)
    except ValueError:
        return _refuse(CANNOT_OPEN)
    if not await _ask_disk(folders.opens, path):
        return _refuse(CANNOT_OPEN)
    try:
        await asyncio.to_thread(relocate.start, folder_id, path)
    except ValueError as e:
        return _refuse(str(e))
    return {"working": True}


@router.get("/api/folders/{folder_id}/compare")
def comparison(folder_id: int):
    return relocate.progress(folder_id) or _refuse("Nothing has been compared yet.", 404)


@router.post("/api/folders/{folder_id}/move", dependencies=[Depends(only_trusted)])
async def move(folder_id: int):
    if scanner.is_busy(folder_id):
        return _refuse("This folder is being scanned. Try again when that is done.")
    try:
        await asyncio.to_thread(relocate.move, folder_id)
    except ValueError as e:
        return _refuse(str(e))
    scanner.request_scan(folder_id)
    return {"done": True}
