"""What every page is made with."""
import hashlib
from pathlib import Path

from fastapi.templating import Jinja2Templates

import launcher
from backend import auth, host_link, profile


def files_version(folder="static"):
    """Changes whenever a script or style does. A page asks for each of them by
    this version, so a browser that kept old ones does not mix them with new ones."""
    facts = sorted((path.name, path.stat().st_mtime_ns, path.stat().st_size)
                   for kind in ("*.js", "*.css") for path in Path(folder).glob(kind))
    return hashlib.sha256(repr(facts).encode()).hexdigest()[:12]


templates = Jinja2Templates(directory="templates", context_processors=[
    # Some buttons only make sense on the computer that runs SortaPix.
    lambda request: {"on_host": host_link.is_host(request), "user": auth.user_of(request)},
])
templates.env.globals.update(how_to=launcher.how_to, letter=profile.letter, picture_version=profile.picture_version, files_version=files_version)
