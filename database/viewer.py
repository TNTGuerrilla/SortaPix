"""Who is looking at the library right now. What someone hid only for themselves
is out of view for them. When nobody is known, as in work in the background and
while the login is off, it is out of view too: rather too little than too much.
"""
from contextlib import contextmanager
from contextvars import ContextVar

_viewer = ContextVar("viewer", default=None)

EVERYONE = 0  # in Hidden_For, where the numbers of users are kept too

# In SQL: whether a row of HiddenMedia or HiddenPerson counts for the viewer.
# db._connect() makes viewer() known to each connection.
HIDDEN = "Hidden_For IN (0, COALESCE(viewer(), Hidden_For))"


def now():
    """The number of the user who is looking, or None."""
    return _viewer.get()


@contextmanager
def seeing(user_id):
    """Look as this user, or as nobody, for as long as this lasts."""
    before = _viewer.set(user_id)
    try:
        yield
    finally:
        _viewer.reset(before)


def hiding_for(everyone):
    """The Hidden_For of what the viewer hides. Without a viewer, that is
    always for everyone."""
    return EVERYONE if everyone or now() is None else now()
