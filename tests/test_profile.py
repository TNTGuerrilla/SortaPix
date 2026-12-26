"""What each user may choose for themselves: a picture, or a letter on a color."""
import io
import json
import os
import struct

import pytest
from PIL import Image

from backend import profile, users
from test_login import PASSWORD, clock, sign_in, visitor  # noqa: F401 - fixtures

pytestmark = pytest.mark.slow

INK = "#060F1F"


@pytest.fixture
def anna(clock):  # noqa: F811
    return users.add("Anna", PASSWORD)


@pytest.fixture
def ben(anna):
    return users.add("Ben", PASSWORD)


@pytest.fixture
def browser(visitor, anna):  # noqa: F811
    client = visitor()
    sign_in(client)
    return client


def photo(size=(900, 600), form="JPEG", **how):
    data = io.BytesIO()
    Image.new("RGB", size, "red").save(data, form, **how)
    return data.getvalue()


def send(client, data):
    return client.post("/account/picture", files={"file": ("me.jpg", data, "image/jpeg")})


def light(color):
    parts = [int(color[at:at + 2], 16) / 255 for at in (1, 3, 5)]
    red, green, blue = (part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4 for part in parts)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def test_the_letter_is_readable_on_every_color():
    assert len(set(users.COLORS)) == 10
    for color in users.COLORS:
        assert (light(color) + 0.05) / (light(INK) + 0.05) >= 4.5, color


def test_a_user_from_before_has_a_color(anna):
    with open(users.FILE, encoding="utf-8") as handle:
        stored = json.load(handle)
    for entry in stored["users"]:
        entry.pop("color", None)
    users.save_private(users.FILE, stored)
    users.forget_cached()
    assert not users.is_damaged()
    color = users.everyone()[0].color
    assert color in users.COLORS and color == users.everyone()[0].color


def test_a_stored_color_that_is_none_of_ours_is_not_used(anna):
    with open(users.FILE, encoding="utf-8") as handle:
        stored = json.load(handle)
    stored["users"][0]["color"] = "red; background: url(x)"
    users.save_private(users.FILE, stored)
    users.forget_cached()
    assert users.everyone()[0].color in users.COLORS


def test_the_color_is_one_of_ours(browser, anna):
    assert browser.post("/account/color", data={"color": users.COLORS[3]}).status_code == 200
    assert users.everyone()[0].color == users.COLORS[3]
    assert browser.post("/account/color", data={"color": "red"}).status_code == 400
    assert users.everyone()[0].color == users.COLORS[3]


@pytest.mark.parametrize("name, letter", [("anna", "A"), (" \u00e9mile", "\u00c9"), ("e\u0301mile", "\u00c9"),
                                          ("\u674e", "\u674e"), ("\u00dfa", "S"), ("7up", "7"), ("(Tom)", "T"), ("...", ".")])
def test_the_letter_is_the_first_of_the_name(name, letter):
    assert profile.letter(name) == letter


def test_a_picture_is_saved_small_and_clean(browser, anna):
    exif = Image.Exif()
    exif[0x010F] = "a camera"
    exif.get_ifd(0x8825)[1] = "N"
    assert profile.picture_version(anna.id) is None
    assert send(browser, photo(exif=exif)).status_code == 200
    answer = browser.get(f"/user_picture/{anna.id}")
    saved = Image.open(io.BytesIO(answer.content))
    assert (answer.status_code, saved.format, saved.size, len(saved.getexif())) == (200, "JPEG", (256, 256), 0)
    assert b"a camera" not in answer.content
    assert "private" in answer.headers["cache-control"]
    assert profile.picture_version(anna.id)


def test_a_picture_taken_sideways_stands_upright(browser, anna):
    image = Image.new("RGB", (400, 400), "red")
    image.paste("blue", (0, 0, 400, 200))
    exif, data = Image.Exif(), io.BytesIO()
    exif[0x0112] = 3  # upside down
    image.save(data, "JPEG", exif=exif)
    send(browser, data.getvalue())
    saved = Image.open(io.BytesIO(browser.get(f"/user_picture/{anna.id}").content))
    assert saved.getpixel((128, 20))[0] > 200 and saved.getpixel((128, 236))[2] > 200


def test_what_is_no_picture_is_refused_and_the_old_one_stays(browser, anna, monkeypatch):
    send(browser, photo())
    before = browser.get(f"/user_picture/{anna.id}").content
    huge = photo((8000, 7000), "PNG")
    for data in (b"", b"no picture", photo()[:300], photo(form="GIF"), huge):
        answer = send(browser, data)
        assert answer.status_code == 400 and answer.json()["error"], data[:20]
    monkeypatch.setattr(profile, "MAX_BYTES", 100)
    assert send(browser, photo()).status_code == 400
    assert browser.get(f"/user_picture/{anna.id}").content == before


def test_the_picture_can_be_taken_away(browser, anna):
    send(browser, photo())
    for _ in range(2):
        assert browser.post("/account/picture/remove").status_code == 200
        assert browser.get(f"/user_picture/{anna.id}").status_code == 404
        assert profile.picture_version(anna.id) is None


def test_each_changes_only_their_own(visitor, browser, anna, ben):  # noqa: F811
    send(browser, photo())
    other = visitor("192.168.1.51")
    assert send(other, photo()).status_code == 401
    sign_in(other, name="Ben")
    assert other.get(f"/user_picture/{anna.id}").status_code == 200
    assert other.post("/account/picture/remove").status_code == 200
    assert other.post("/account/color", data={"color": users.COLORS[5]}).status_code == 200
    assert profile.picture_version(anna.id) and not profile.picture_version(ben.id)
    assert {user.name: user.color for user in users.everyone()}["Anna"] == anna.color


def test_a_removed_user_is_not_shown_until_they_are_back(visitor, browser, anna, ben):  # noqa: F811
    send(browser, photo())
    other = visitor("192.168.1.51")
    sign_in(other, name="Ben")
    users.remove(anna.id)
    assert other.get(f"/user_picture/{anna.id}").status_code == 404
    users.bring_back(anna.id)
    assert other.get(f"/user_picture/{anna.id}").status_code == 200


def test_without_a_login_there_is_nothing_to_change(browser, anna):
    send(browser, photo())
    users.turn(False)
    assert send(browser, photo()).status_code == 403
    assert browser.post("/account/picture/remove").status_code == 403
    assert browser.post("/account/color", data={"color": users.COLORS[0]}).status_code == 403
    assert browser.get(f"/user_picture/{anna.id}").status_code == 404


def test_whatever_a_damaged_picture_does_is_a_plain_refusal(browser, monkeypatch):
    def fails(*args, **options):
        raise struct.error("unpack requires a buffer of 4 bytes")

    monkeypatch.setattr(profile.Image, "open", fails)
    answer = send(browser, b"damaged")
    assert answer.status_code == 400 and "not a picture" in answer.json()["error"]


def test_a_picture_that_is_being_read_can_be_removed(browser, monkeypatch):
    send(browser, photo())
    remove, tries = os.remove, []

    def busy_at_first(path):
        tries.append(path)
        if len(tries) < 3:
            raise PermissionError("in use")
        remove(path)

    monkeypatch.setattr(profile.os, "remove", busy_at_first)
    assert browser.post("/account/picture/remove").status_code == 200
    assert len(tries) == 3 and profile.picture_version(users.everyone()[0].id) is None
