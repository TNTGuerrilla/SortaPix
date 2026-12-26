"""The pages for signing in and out, adding users, and changing one's password.
What could lock someone out is not here, see backend/users_terminal.py."""
from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from backend import auth, host_link, profile, users
from backend.pages import templates

router = APIRouter()

SETTINGS = "/settings#login"
ACCOUNT = "/account"


def _page(request, mode, status=200, error=None, **values):
    return templates.TemplateResponse(request, "login.html", {
        "mode": mode, "error": error, "min_length": users.MIN_PASSWORD, **values,
    }, status_code=status, headers={"cache-control": "no-store"})


def _go(address):
    return RedirectResponse(address, status_code=303, headers={"cache-control": "no-store"})


def _check(request, name, password):
    """(the user, None), or (None, the status and what to tell a visitor who
    guessed wrong or has to wait)."""
    address = request.client.host if request.client else ""
    wait = auth.attempts.begin(address, name)
    if wait:
        delay = f"{wait} seconds" if wait < 120 else f"{-(-wait // 60)} minutes"
        return None, (429, f"Too many attempts. Try again in {delay}.")
    user = users.check(name, password)
    if user is None:
        return None, (401, None)
    auth.attempts.succeeded(address, name)
    return user, None


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/"):
    if auth.allows(request):
        return _go("/")
    return _page(request, "login", target=auth.safe_target(next))


@router.post("/login")
def login(request: Request, name: str = Form(""), password: str = Form(""), remember: str = Form(""),
          next: str = Form("/")):
    if not users.is_on():
        return _go("/")
    target = auth.safe_target(next)
    user, refused = _check(request, name, password)
    if refused:
        return _page(request, "login", refused[0], refused[1] or "This name and password do not match.", target=target)
    response = _go(target)
    auth.sign_in(response, request, user.id, remember=bool(remember))
    return response


@router.post("/login/out")
def sign_out(request: Request):
    users.end_session(request.cookies.get(auth.COOKIE, ""))
    response = _go("/login")
    response.delete_cookie(auth.COOKIE)
    return response


def _only_trusted(request):
    """Without a login, only the browser on this computer. Or anyone on the
    network could make the first account, and lock the owner out."""
    if not users.is_on():
        host_link.only_on_host(request)


@router.post("/login/on")
def turn_on(request: Request):
    _only_trusted(request)
    try:
        users.turn(True)
    except users.Problem:
        return _go(SETTINGS)
    return _go("/login")


@router.get("/users", response_class=HTMLResponse)
def add_page(request: Request):
    _only_trusted(request)
    return _page(request, "add", first=not users.everyone(), name="")


@router.post("/users")
def add(request: Request, name: str = Form(""), password: str = Form(""), repeat: str = Form("")):
    _only_trusted(request)
    first = not users.everyone()
    try:
        problem = users.password_problem(password, repeat) if name.strip() else None
        if problem:
            raise users.Problem(problem)
        user = users.add(name, password)
    except users.Problem as error:
        return _page(request, "add", 400, str(error), first=first, name=name)
    response = _go(SETTINGS)
    if first and users.is_on():
        auth.sign_in(response, request, user.id, remember=True)
    return response


@router.get(ACCOUNT, response_class=HTMLResponse)
def account(request: Request):
    user = auth.user_of(request)
    if user is None:
        return _go("/settings")
    return templates.TemplateResponse(request, "account.html", {
        "colors": users.COLOR_NAMES, "has_picture": profile.picture_version(user.id) is not None,
    }, headers={"cache-control": "no-store"})


@router.get("/password", response_class=HTMLResponse)
def password_page(request: Request):
    return _page(request, "password") if users.is_on() else _go("/settings")


@router.post("/password")
def change_password(request: Request, current: str = Form(""), password: str = Form(""), repeat: str = Form("")):
    user = auth.user_of(request)
    if user is None:
        return _go("/settings")
    problem = users.password_problem(password, repeat)
    if problem:
        return _page(request, "password", 400, problem)
    _user, refused = _check(request, user.name, current)
    if refused:
        return _page(request, "password", refused[0], refused[1] or "The current password is not right.")
    users.set_password(user.id, password, keep_token=request.cookies.get(auth.COOKIE))
    return _go(ACCOUNT)
