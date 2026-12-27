"""The pages of the first start, see backend/first_start.py."""
from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from backend import auth, first_start, users
from backend.folders import refusal
from backend.pages import templates
from database import folders

router = APIRouter()


def _go(address):
    return RedirectResponse(address, status_code=303, headers={"cache-control": "no-store"})


def _page(request, step, status=200, error=None, **values):
    return templates.TemplateResponse(request, "setup.html", {
        "step": step, "error": error, **values}, status_code=status, headers={"cache-control": "no-store"})


@router.get("/setup")
def next_step():
    if first_start.finished():
        return _go("/")
    return _go("/setup/users" if folders.listed() else "/setup/folders")


def _folders_page(request, status=200, error=None):
    return _page(request, "folders", status, error, refusal=refusal(request), uploads_to=folders.uploads_folder(),
                 has_uploads=any(folder.uploads for folder in folders.listed()))


@router.get("/setup/folders", response_class=HTMLResponse)
def choose_folders(request: Request):
    return _go("/") if first_start.finished() else _folders_page(request)


@router.post("/setup/uploads")
def start_empty(request: Request):
    """For someone whose photos are all on other devices."""
    if first_start.finished():
        return _go("/")
    try:
        folders.uploads_folder(create=True)
    except OSError as e:
        return _folders_page(request, 400, f"The folder {folders.uploads_folder()} could not be made "
                                           f"({e.strerror or e}). Add another folder instead.")
    return _go("/setup/users")


def _users_page(request, status=200, error=None, name=""):
    everyone = users.everyone()
    return _page(request, "users", status, error, name=name, min_length=users.MIN_PASSWORD,
                 users=everyone if users.is_on() else [], kept=[] if users.is_on() else everyone)


def _may_add_users():
    # With the login on, only those who signed in get this far.
    return users.is_on() or not first_start.finished()


@router.get("/setup/users", response_class=HTMLResponse)
def choose_users(request: Request):
    if not folders.listed() or not _may_add_users():
        return _go("/setup")
    return _users_page(request)


@router.post("/setup/users")
def add_user(request: Request, name: str = Form(""), password: str = Form(""), repeat: str = Form("")):
    if not folders.listed() or not _may_add_users():
        return _go("/setup")
    first = not users.is_on()
    try:
        user = users.add_checked(name, password, repeat)
        if first:
            users.turn(True)  # those who were kept do not turn it on by themselves
    except users.Problem as error:
        return _users_page(request, 400, str(error), name)
    response = _go("/setup/users")
    if first:
        auth.sign_in(response, request, user.id, remember=True)
    return response


@router.post("/setup/skip")
def go_on_without_a_login():
    if folders.listed():
        first_start.finish()
    return _go("/" if first_start.finished() else "/setup")
