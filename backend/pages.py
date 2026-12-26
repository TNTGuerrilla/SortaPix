"""What every page is made with."""
from fastapi.templating import Jinja2Templates

from backend import auth, host_link, profile

templates = Jinja2Templates(directory="templates", context_processors=[
    # Some buttons only make sense on the computer that runs SortaPix.
    lambda request: {"on_host": host_link.is_host(request), "user": auth.user_of(request)},
])
templates.env.globals.update(letter=profile.letter, picture_version=profile.picture_version)
