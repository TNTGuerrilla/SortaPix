"""The pages for signing in, setting a password and turning the login off."""
from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from backend import auth

router = APIRouter()
templates = Jinja2Templates(directory="templates")


def _page(request, mode, status=200, error=None, target="/"):
    return templates.TemplateResponse(request, "login.html", {
        "mode": mode, "error": error, "target": target, "login_on": auth.is_on(), "min_length": auth.MIN_PASSWORD,
    }, status_code=status, headers={"cache-control": "no-store"})


def _go(address):
    return RedirectResponse(address, status_code=303, headers={"cache-control": "no-store"})


def _sign_in(request, target):
    response = _go(target)
    response.set_cookie(auth.COOKIE, auth.start_session(), max_age=auth.SESSION_SECONDS, httponly=True,
                        samesite="strict", secure=request.url.scheme == "https")
    return response


def _check(request, is_right):
    """None when is_right() holds, or else the status and what to tell a
    visitor who guessed wrong or has to wait."""
    address = request.client.host if request.client else ""
    wait = auth.attempts.begin(address)
    if wait:
        delay = f"{wait} seconds" if wait < 120 else f"{-(-wait // 60)} minutes"
        return 429, f"Too many attempts. Try again in {delay}."
    if not is_right():
        return 401, None
    auth.attempts.succeeded(address)
    return None


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/"):
    if auth.allows(request):
        return _go("/")
    return _page(request, "login", target=auth.safe_target(next))


@router.post("/login")
def login(request: Request, password: str = Form(""), next: str = Form("/")):
    if not auth.is_on():
        return _go("/")
    target = auth.safe_target(next)
    refused = _check(request, lambda: auth.is_password(password))
    if refused:
        return _page(request, "login", refused[0], refused[1] or "That password is not right.", target)
    return _sign_in(request, target)


@router.post("/login/out")
def sign_out(request: Request):
    auth.end_session(request.cookies.get(auth.COOKIE, ""))
    response = _go("/login")
    response.delete_cookie(auth.COOKIE)
    return response


@router.post("/login/code")
def request_code():
    auth.create_code()
    return _go("/login/reset")


@router.get("/login/reset", response_class=HTMLResponse)
def reset_page(request: Request):
    return _page(request, "reset")


@router.post("/login/reset")
def reset(request: Request, code: str = Form(""), password: str = Form(""), repeat: str = Form("")):
    problem = auth.password_problem(password, repeat)
    if problem:
        return _page(request, "reset", 400, problem)
    refused = _check(request, lambda: auth.use_code(code))
    if refused:
        return _page(request, "reset", refused[0], refused[1] or (
            "That code is not right, or it no longer works. A code lasts 15 minutes and allows 5 attempts."))
    auth.set_password(password)
    return _sign_in(request, "/")


@router.get("/login/off", response_class=HTMLResponse)
def turn_off_page(request: Request):
    return _page(request, "off") if auth.is_on() else _go("/settings")


@router.post("/login/off")
def turn_off(request: Request, password: str = Form("")):
    refused = _check(request, lambda: auth.is_password(password))
    if refused:
        return _page(request, "off", refused[0], refused[1] or "That password is not right.")
    auth.turn_off()
    return _go("/settings")
