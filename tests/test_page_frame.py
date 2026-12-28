"""What surrounds every page: the menus, and one's own profile."""
import re

import pytest

from backend import profile, users
from test_login import PASSWORD, clock, locked, sign_in, visitor  # noqa: F401 - fixtures
from test_profile import photo, send
from test_tile_markup import NASTY, parse

pytestmark = pytest.mark.slow

FRAMED = ["/", "/settings", "/folders", "/hidden", "/albums", "/people", "/custom_tags", "/map", "/places"]


@pytest.fixture
def anna(visitor, locked):  # noqa: F811
    client = visitor()
    sign_in(client)
    return client


def inside(html, start, tag):
    """The part of a page from this text to the end of its element."""
    return html[html.index(start):].split(f"</{tag}>")[0]


def side_bar(html):
    return inside(html, '<aside class="sidebar"', "aside")


def menu(html):
    return html[html.index('id="profile-menu"'):html.index("</header>")]


def links(html):
    return [attrs["href"] for tag, attrs in parse(html).elements if tag == "a" and "href" in attrs]


@pytest.mark.parametrize("address", FRAMED)
def test_whoever_is_signed_in_has_a_profile_menu(anna, address):
    page = anna.get(address).text
    button = next(attrs for tag, attrs in parse(page).elements if attrs.get("id") == "profile-btn")
    assert (button["aria-expanded"], button["aria-controls"]) == ("false", "profile-menu") and button["aria-label"]
    own = menu(page)
    assert links(own) == ["/account", "/settings"] and 'id="toggle-theme"' in own and 'action="/login/out"' in own
    assert own.index("/account") < own.index("/settings") < own.index("toggle-theme") < own.index("/login/out")
    assert "Anna" in own and page.count('id="toggle-theme"') == 1
    assert "/settings" not in links(side_bar(page))


@pytest.mark.parametrize("address", FRAMED)
def test_without_a_login_settings_and_theme_stay_where_they_are(visitor, address):  # noqa: F811
    page = visitor().get(address).text
    assert "profile-btn" not in page and "/account" not in links(page)
    assert "/settings" in links(side_bar(page)) and page.count('id="toggle-theme"') == 1


def test_the_circle_shows_the_letter_or_the_picture(anna, locked):  # noqa: F811
    page = anna.get("/account").text
    assert f"background-color: {locked.color}" in page and ">A</span>" in page and "/user_picture/" not in page
    send(anna, photo())
    page = anna.get("/account").text
    assert f"/user_picture/{locked.id}?v={profile.picture_version(locked.id)}" in page and ">A</span>" not in page


def test_a_name_stays_text(visitor):  # noqa: F811
    name = NASTY[:users.MAX_NAME]
    users.add(name, PASSWORD)
    client = visitor()
    sign_in(client, name=name)
    page = client.get("/account").text
    assert "<script>alert" not in page and "&lt;script&gt;" in page


def test_the_account_page_is_about_oneself(anna):
    page = anna.get("/account").text
    colors = [attrs["value"] for tag, attrs in parse(page).elements if tag == "input" and attrs.get("name") == "color"]
    chosen = [attrs["value"] for tag, attrs in parse(page).elements if attrs.get("name") == "color" and "checked" in attrs]
    assert colors == list(users.COLORS) and chosen == [users.everyone()[0].color]
    assert "/password" in links(page) and 'type="file"' in page


def test_settings_are_about_everyone(anna):
    users.add("Ben", PASSWORD)
    own = anna.get("/settings").text.split('id="login"')[1]
    assert "/users" in links(own)
    rows = [re.sub(r"<[^>]+>", " ", row).split() for row in own.split("<tbody>")[1].split("</tbody>")[0].split("</tr>")[:-1]]
    assert rows == [["A", "Anna", "(you)", "No"], ["B", "Ben", "No"]]
    assert "/password" not in links(own) and "/login/out" not in own


def test_without_a_login_there_is_no_account(visitor, anna):  # noqa: F811
    users.turn(False)
    assert visitor().get("/account").headers["location"] == "/settings"


def test_a_new_password_leads_back_to_the_account(anna):
    page = anna.get("/password").text
    assert "/account" in links(page)
    answer = anna.post("/password", data={"current": PASSWORD, "password": "a new password", "repeat": "a new password"})
    assert (answer.status_code, answer.headers["location"]) == (303, "/account")


# On a phone

def bottom_bar(html):
    return inside(html, '<nav class="bottom-bar"', "nav")


def more(html):
    return inside(html, 'id="more-sheet"', "nav")


@pytest.mark.parametrize("address", FRAMED)
def test_every_page_says_what_is_in_the_library(visitor, address):  # noqa: F811
    page = visitor().get(address).text
    assert "data-status" in side_bar(page) and "data-status" in more(page) and page.count("data-status") == 3
    assert page.index("/static/amounts.js") < page.index("/static/info.js") < page.index("/static/progress.js")


@pytest.mark.parametrize("address", FRAMED)
def test_a_phone_has_a_bar_at_the_bottom_and_a_sheet_with_the_rest(anna, address):
    page = anna.get(address).text
    assert links(bottom_bar(page)) == ["/", "/albums", "/people"]
    button = next(attrs for _tag, attrs in parse(page).elements if attrs.get("id") == "more-btn")
    assert (button["aria-expanded"], button["aria-controls"]) == ("false", "more-sheet")
    assert links(more(page)) == ["/map", "/places", "/custom_tags", "/hidden", "/folders"] and "data-scan" in more(page)
    assert "viewport-fit=cover" in page


def test_without_a_login_the_sheet_has_settings(visitor):  # noqa: F811
    assert links(more(visitor().get("/").text))[-1] == "/settings"


@pytest.mark.parametrize("address", FRAMED)
def test_the_menus_say_where_one_is(visitor, address):  # noqa: F811
    page = visitor().get(address).text
    for part in (side_bar(page), bottom_bar(page) + more(page)):
        assert [attrs["href"] for tag, attrs in parse(part).elements if attrs.get("aria-current") == "page"] == [address]


def test_an_opened_photo_has_its_own_bar(anna):
    page = anna.get("/").text
    elements = {attrs.get("id"): attrs for _tag, attrs in parse(page).elements}
    details = elements["viewer-details"]
    assert (details["aria-expanded"], details["aria-controls"]) == ("false", "media-sidebar")
    for name in ("close", "zoom", "details", "options"):
        assert elements[f"viewer-{name}"]["aria-label"]
    assert page.index('id="viewer-options"') < page.index('id="viewer-menu"')


def test_only_someone_who_may_delete_has_the_button_for_it(visitor, anna):  # noqa: F811
    assert 'id="viewer-delete"' not in visitor().get("/").text  # without a login
    page = anna.get("/").text
    assert ('id="viewer-delete"' in page) == ("CAN_DELETE = true" in page)
