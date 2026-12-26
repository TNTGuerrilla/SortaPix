"""Hiding photos and people, and the screen that brings them back. Nothing here
touches a file: hiding is a note in the library."""
import os

from fastapi import APIRouter, Body, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import StrictInt

import utils.image
from database import db, photos
from utils.image import bare_label

router = APIRouter()
templates = Jinja2Templates(directory="templates")
AT_MOST = 500  # tiles in one section of the screen


@router.post("/hide")
def hide(ids: list[StrictInt] = Body(embed=True)):
    hidden, still_in_stack = photos.hide(ids)
    return {"hidden": hidden, "still_in_stack": still_in_stack}


@router.post("/restore")
def restore(ids: list[StrictInt] = Body(embed=True)):
    return {"restored": photos.restore(ids)}


def _has_picture(name):
    try:
        return os.path.exists(os.path.join(utils.image.PEOPLE_DIR, f"{bare_label(name)}.jpg"))
    except ValueError:
        return False


@router.post("/hide_person")
def hide_person(name: str = Body(embed=True)):
    if not db.hide_person(name, may_add=_has_picture(name)):
        return JSONResponse({"error": "This person no longer exists."}, status_code=404)
    return {"hidden": name}


@router.post("/restore_person")
def restore_person(name: str = Body(embed=True)):
    db.restore_person(name)
    return {"restored": name}


@router.get("/hidden", response_class=HTMLResponse)
def hidden_screen(request: Request):
    hidden, hidden_count = photos.hidden(AT_MOST)
    missing, missing_count = photos.missing(AT_MOST)
    return templates.TemplateResponse(request, "hidden.html", {
        "hidden": hidden, "hidden_count": hidden_count, "people": db.hidden_people(),
        "missing": missing, "missing_count": missing_count})
