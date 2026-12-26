"""What each user chooses for themselves: a picture, or a letter on a color.
Everyone who is signed in can see them, and change only their own."""
import io
import os
import secrets
import unicodedata

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from PIL import Image, ImageOps

from backend import auth, users

router = APIRouter()

MAX_BYTES = 10_000_000
MAX_PIXELS = 50_000_000
SIDE = 256  # of the saved picture


def _file(user_id):
    """Beside the file of the users. Named after the number, never after what
    was sent."""
    return os.path.join(os.path.dirname(users.FILE), "users", f"{int(user_id)}.jpg")


def letter(name):
    """What stands for a user without a picture."""
    name = unicodedata.normalize("NFC", name).strip()
    return (next((sign for sign in name if sign.isalnum()), name[:1])).upper()[:1]


def picture_version(user_id):
    """A number that changes with the picture, or None without one."""
    try:
        return os.stat(_file(user_id)).st_mtime_ns
    except FileNotFoundError:
        return None


def _small_and_clean(data):
    """The picture as a small square JPEG, without where and with what it was
    taken."""
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width * image.height > MAX_PIXELS:
                raise users.Problem("This picture has too many pixels.")
            square = ImageOps.fit(ImageOps.exif_transpose(image).convert("RGB"), (SIDE, SIDE))
    except users.Problem:
        raise
    except Exception as error:  # damaged files make the image readers fail in many ways
        raise users.Problem("This is not a picture that SortaPix can read. Use a JPEG, PNG or WebP file.") from error
    clean = Image.new("RGB", square.size)
    clean.paste(square)
    result = io.BytesIO()
    clean.save(result, "JPEG", quality=90)
    return result.getvalue()


def save_picture(user_id, data):
    if len(data) > MAX_BYTES:
        raise users.Problem(f"Use a picture of at most {MAX_BYTES // 1_000_000} MB.")
    small, path = _small_and_clean(data), _file(user_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = f"{path}.{secrets.token_hex(4)}.tmp"
    try:
        with open(temporary, "xb") as handle:
            handle.write(small)
        users.put_in_place(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


def remove_picture(user_id):
    try:
        users.once_free(lambda: os.remove(_file(user_id)))
    except FileNotFoundError:
        pass


def _change(request, change):
    """Let whoever is signed in change something of their own."""
    user = auth.user_of(request)
    if user is None:
        return JSONResponse({"error": "This needs the login to be on."}, status_code=403)
    try:
        change(user.id)
    except users.Problem as problem:
        return JSONResponse({"error": str(problem)}, status_code=400)
    return {"message": "Success"}


@router.post("/account/picture")
def new_picture(request: Request, file: UploadFile = File(...)):
    return _change(request, lambda user_id: save_picture(user_id, file.file.read(MAX_BYTES + 1)))


@router.post("/account/picture/remove")
def no_picture(request: Request):
    return _change(request, remove_picture)


@router.post("/account/color")
def new_color(request: Request, color: str = Form("")):
    return _change(request, lambda user_id: users.set_color(user_id, color))


@router.get("/user_picture/{user_id}")
def user_picture(request: Request, user_id: int):
    known = auth.user_of(request) is not None and any(user.id == user_id for user in users.everyone())
    try:
        if known:
            with open(_file(user_id), "rb") as handle:
                return Response(handle.read(), media_type="image/jpeg", headers={"cache-control": "no-cache"})
    except FileNotFoundError:
        pass
    return JSONResponse({"error": "There is no picture."}, status_code=404)
