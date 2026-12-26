"""Hiding photos and people, deleting files, and the screen that brings them all
back. Hiding is a note in the library and touches no file. Deleting moves the
file to the trash, see backend/trash.py, and only some users may do that."""
import asyncio
import os

from fastapi import APIRouter, Body, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import StrictBool, StrictInt

import utils.image
from backend import auth, scanner, trash
from backend.pages import templates
from database import db, photos, viewer
from utils.image import bare_label

router = APIRouter()
AT_MOST = 500  # tiles in one section of the screen


@router.post("/hide")
def hide(ids: list[StrictInt] = Body(embed=True), for_everyone: StrictBool = Body(False, embed=True)):
    hidden, still_in_stack = photos.hide(ids, for_everyone)
    return {"hidden": hidden, "still_in_stack": still_in_stack}


@router.post("/restore")
def restore(ids: list[StrictInt] = Body(embed=True), for_everyone: StrictBool = Body(False, embed=True)):
    return {"restored": photos.restore(ids, for_everyone)}


def may_delete(request):
    """Whether the one who is signed in may delete files. Nobody may while the
    login is off, as there is no telling who it is."""
    user = auth.user_of(request)
    return user is not None and user.may_delete


def refuse_to_delete():
    return JSONResponse({"error": "Only users who may delete files can do this. That is set on the computer that runs "
                                  "SortaPix."}, status_code=403)


async def _each(request, ids, action):
    """Do something with the files of photos, one after the other."""
    if not may_delete(request):
        return refuse_to_delete()
    done, problems, silent = [], [], False
    for media_id in dict.fromkeys(ids):
        problem = "The folder of this photo does not answer. Look later whether this has worked."
        if not silent:
            try:
                await asyncio.wait_for(scanner.in_own_thread(action, media_id), scanner.PATIENCE_SEC)
                problem = None
            except asyncio.TimeoutError:
                silent = True  # the others would wait just as long
            except trash.Problem as error:
                problem = str(error)
            except Exception as error:
                print(f"[TRASH] {error!r}")
                problem = "This did not finish. SortaPix sorts it out within a minute or two."
        if problem is None:
            done.append(media_id)
        else:
            problems.append({"id": media_id, "error": problem})
    return {"done": done, "problems": problems}


@router.post("/delete")
async def delete(request: Request, ids: list[StrictInt] = Body(embed=True)):
    return await _each(request, ids, trash.delete)


@router.post("/undelete")
async def undelete(request: Request, ids: list[StrictInt] = Body(embed=True)):
    return await _each(request, ids, trash.restore)


def _has_picture(name):
    try:
        return os.path.exists(os.path.join(utils.image.PEOPLE_DIR, f"{bare_label(name)}.jpg"))
    except ValueError:
        return False


@router.post("/hide_person")
def hide_person(name: str = Body(embed=True), for_everyone: StrictBool = Body(False, embed=True)):
    if not db.hide_person(name, may_add=_has_picture(name), for_everyone=for_everyone):
        return JSONResponse({"error": "This person no longer exists."}, status_code=404)
    return {"hidden": person_hidden_for(name)}


@router.post("/restore_person")
def restore_person(name: str = Body(embed=True), for_everyone: StrictBool = Body(False, embed=True)):
    db.restore_person(name, for_everyone)
    return {"hidden": person_hidden_for(name)}


def person_hidden_for(name):
    """"everyone", "me" for only the viewer, or "no"."""
    if name in db.hidden_people(for_everyone=True):
        return "everyone"
    return "me" if name in db.hidden_people() else "no"


@router.get("/hidden", response_class=HTMLResponse)
def hidden_screen(request: Request):
    def kind(for_everyone):
        some, count = photos.hidden(AT_MOST, for_everyone)
        return {"photos": some, "count": count, "people": db.hidden_people(for_everyone)}

    has_viewer = viewer.now() is not None
    missing, missing_count = photos.missing(AT_MOST)
    deleted, deleted_count = trash.listed(AT_MOST) if may_delete(request) else ([], 0)
    return templates.TemplateResponse(request, "hidden.html", {
        "mine": kind(False) if has_viewer else None, "everyones": kind(True),
        "private": None if has_viewer else _how_many(*photos.hidden_only_for_someone()),
        "missing": missing, "missing_count": missing_count,
        "deleted": [photo for photo, _days in deleted], "deleted_count": deleted_count,
        "days_left": {photo.id: days for photo, days in deleted}, "days": trash.DAYS})


def _how_many(photo_count, person_count):
    """What stays hidden while nobody can say that it is theirs, or None."""
    counts = [f"{count} {one if count == 1 else many}" for count, one, many in
              ((photo_count, "photo", "photos"), (person_count, "person", "people")) if count]
    if not counts:
        return None
    stay = "stays" if photo_count + person_count == 1 else "stay"
    return f"{' and '.join(counts)} that someone hid only for themselves {stay} hidden while the login is off."
