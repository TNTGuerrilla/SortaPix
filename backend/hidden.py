"""Hiding photos and people, and the screen that brings them back. Nothing here
touches a file: hiding is a note in the library."""
import os

from fastapi import APIRouter, Body, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import StrictBool, StrictInt

import utils.image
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
    return templates.TemplateResponse(request, "hidden.html", {
        "mine": kind(False) if has_viewer else None, "everyones": kind(True),
        "private": None if has_viewer else _how_many(*photos.hidden_only_for_someone()),
        "missing": missing, "missing_count": missing_count})


def _how_many(photo_count, person_count):
    """What stays hidden while nobody can say that it is theirs, or None."""
    counts = [f"{count} {one if count == 1 else many}" for count, one, many in
              ((photo_count, "photo", "photos"), (person_count, "person", "people")) if count]
    if not counts:
        return None
    stay = "stays" if photo_count + person_count == 1 else "stay"
    return f"{' and '.join(counts)} that someone hid only for themselves {stay} hidden while the login is off."
