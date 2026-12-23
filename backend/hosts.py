"""Which addresses SortaPix may be opened under.

Any website can point its own name at this computer after its page has loaded
(DNS rebinding). The browser then takes SortaPix for that site and lets its
pages read and change everything, so requests under names that a website could
own are refused unless the owner added the name on the Settings page.
"""
import html
import ipaddress
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import HTMLResponse

from config import settings

# Names nobody can register on the internet. ts.net is Tailscale's, which
# decides itself where those names lead.
HOME_SUFFIXES = (".localhost", ".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain", ".ts.net")

REFUSAL = """<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>SortaPix - Address not added yet</title></head>
<body style="font-family: sans-serif; max-width: 40em; margin: 4em auto; padding: 0 1em; line-height: 1.5;">
<h1>SortaPix does not know this address yet</h1>
<p>You opened SortaPix as <strong>{name}</strong>. If that address is yours, add it once:</p>
<ol>
<li>On the computer that runs SortaPix, open <strong>http://localhost:{port}/settings</strong></li>
<li>Type <strong>{name}</strong> under "Your Own Web Addresses" and save.</li>
<li>Come back here and reload the page.</li>
</ol>
<p>If you do not recognize the address, close this page. This check keeps other websites away from your photos.</p>
</body>
</html>"""


def host_name(address):
    """The name in a Host header or a pasted web address, the way browsers
    send it, or an empty string when there is none."""
    try:
        name = urlsplit(address if "://" in address else f"//{address}").hostname or ""
        return name.rstrip(".").encode("idna").decode()
    except ValueError:
        return ""


def parse_hosts(value):
    """The names in the setting, which may be a list or text with commas."""
    entries = value.split(",") if isinstance(value, str) else value if isinstance(value, list) else []
    names = [host_name(entry.strip()) for entry in entries if isinstance(entry, str)]
    return list(dict.fromkeys(name for name in names if name))


def is_known_host(host):
    name = host_name(host)
    if not name:
        return False
    # A name without a dot only means something inside one network.
    if "." not in name or name.endswith(HOME_SUFFIXES):
        return True
    try:
        # Rebinding needs a name, so a plain IP address is always genuine.
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    allowed = parse_hosts(settings.get("ALLOWED_HOSTS"))
    return name in allowed or "*" in allowed


class KnownHostsOnly:
    """ASGI middleware, because @app.middleware does not see WebSockets."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        host = Headers(scope=scope).get("host", "")
        if is_known_host(host):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        port = (scope.get("server") or (None, None))[1] or 8000
        page = REFUSAL.format(name=html.escape(host_name(host) or "an unknown name"), port=port)
        await HTMLResponse(page, status_code=403)(scope, receive, send)
