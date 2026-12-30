"""Asks GitHub which SortaPix releases exist, and downloads one safely."""
import hashlib
import http.client
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlsplit

from backend import signatures
from utils.download import https_context

PAGE = "https://github.com/TNTGuerrilla/SortaPix/releases"
API_URL = "https://api.github.com/repos/TNTGuerrilla/SortaPix/releases?per_page=30"
URL_ENV = "SORTAPIX_UPDATE_URL"  # a test server on this PC
MAX_LIST_BYTES = 8_000_000
MAX_SIGNATURE_BYTES = 1000
MAX_DOWNLOAD_BYTES = 200 * 1024 * 1024
CHUNK_BYTES = 1 << 16
TIMEOUT = 30


class UpdateError(Exception):
    """str() is a sentence for the user."""


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    sha256: str
    page: str
    signature: str  # its address


def version_numbers(text):
    """(1, 2, 0) for "1.2.0", or None for anything else."""
    match = re.fullmatch(r"([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})", text) if isinstance(text, str) else None
    return tuple(int(number) for number in match.groups()) if match else None


def is_newer(version, current):
    theirs, ours = version_numbers(version), version_numbers(current)
    return theirs is not None and ours is not None and theirs > ours


def _is_download_link(url):
    try:
        parts = urlsplit(url) if isinstance(url, str) else None
        host = parts.hostname if parts else None
    except ValueError:
        return False
    if parts is None:
        return False
    if os.environ.get(URL_ENV) and host in ("127.0.0.1", "localhost"):
        return parts.scheme in ("http", "https")
    return parts.scheme == "https" and host == "github.com"


def read_release(version, url, sha256, page, signature):
    """A Release, or None when any part of it is not as it should be."""
    if (version_numbers(version) is None or not _is_download_link(url) or not _is_download_link(signature)
            or not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256)
            or not isinstance(page, str) or not page.startswith(PAGE)):
        return None
    return Release(version, url, sha256, page, signature)


def newest(published, current):
    """The highest release above current that can be installed, or None.
    published is GitHub's answer, in which nothing is taken for granted."""
    found = []
    for release in published if isinstance(published, list) else []:
        if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
            continue
        tag, assets = release.get("tag_name"), release.get("assets")
        if not isinstance(tag, str) or not tag.startswith("v") or not isinstance(assets, list):
            continue
        files = {asset["name"]: asset for asset in assets
                 if isinstance(asset, dict) and isinstance(asset.get("name"), str)}
        file, signature = (files.get(f"sortapix-{tag[1:]}.zip{end}", {}) for end in ("", ".sig"))
        digest = file.get("digest")
        sha256 = digest.removeprefix("sha256:") if isinstance(digest, str) else None
        found.append(read_release(tag[1:], file.get("browser_download_url"), sha256, release.get("html_url"),
                                  signature.get("browser_download_url")))
    found = [release for release in found if release and is_newer(release.version, current)]
    return max(found, key=lambda release: version_numbers(release.version), default=None)


class _StayOnHttps(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, address):
        if request.full_url.startswith("https:") and not address.lower().startswith("https:"):
            raise urllib.error.URLError("redirected away from https")
        return super().redirect_request(request, response, code, message, headers, address)


def _open(url, accept):
    # Nothing here says anything about this library or who uses it.
    request = urllib.request.Request(url, headers={"User-Agent": "SortaPix", "Accept": accept})
    try:
        opener = urllib.request.build_opener(_StayOnHttps, urllib.request.HTTPSHandler(context=https_context()))
        return opener.open(request, timeout=TIMEOUT)
    except (OSError, http.client.HTTPException, ValueError) as e:
        raise UpdateError("Could not reach GitHub. Check the internet connection and try again.") from e


def fetch():
    """GitHub's list of releases."""
    with _open(os.environ.get(URL_ENV) or API_URL, "application/vnd.github+json") as response:
        try:
            return json.loads(response.read(MAX_LIST_BYTES))
        except (OSError, http.client.HTTPException, ValueError, RecursionError) as e:
            raise UpdateError("GitHub's list of releases could not be read. Try again later.") from e


def check_signature(release):
    """Raises unless the maker of SortaPix has signed this very file as this version."""
    with _open(release.signature, "application/octet-stream") as response:
        try:
            signature = response.read(MAX_SIGNATURE_BYTES).decode("ascii", "replace")
        except (OSError, http.client.HTTPException) as e:
            raise UpdateError("The download was interrupted. Try again.") from e
    if not signatures.is_valid(release.version, release.sha256, signature):
        raise UpdateError("This update is not signed by the maker of SortaPix, so it was not used.")


def download(release, target, on_progress):
    """Save the release file, or raise and leave nothing behind."""
    digest, done = hashlib.sha256(), 0
    try:
        with _open(release.url, "application/octet-stream") as response, open(target, "wb") as file:
            total = int(response.headers.get("Content-Length") or 0)
            while chunk := response.read(CHUNK_BYTES):
                done += len(chunk)
                if done > MAX_DOWNLOAD_BYTES:
                    raise UpdateError("The download is too large to be an update.")
                file.write(chunk)
                digest.update(chunk)
                if total:
                    on_progress(min(100, done * 100 // total))
        if done < total:
            raise UpdateError("The download was interrupted. Try again.")
        if digest.hexdigest() != release.sha256:
            raise UpdateError("The download does not match its published checksum, so it was not used.")
    except BaseException as e:
        target.unlink(missing_ok=True)
        if isinstance(e, (TimeoutError, ConnectionError, http.client.HTTPException, ValueError)):
            raise UpdateError("The download was interrupted. Try again.") from e
        raise
