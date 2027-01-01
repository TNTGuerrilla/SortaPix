"""Model downloads: fetched once, written atomically, and checked against a
known SHA-256 when one is given."""
import hashlib
import os
import ssl
import threading
import urllib.request
from pathlib import Path

import certifi

CHUNK_BYTES = 1 << 20

_lock = threading.Lock()
_files = {}  # name: [bytes that are here, all bytes, whether it still runs]


def report(name, done, total):
    """Say how far the download of a file is."""
    with _lock:
        _files[name] = [done, max(done, total), True]


def ended(name, failed=False):
    with _lock:
        if failed:
            _files.pop(name, None)
        elif name in _files:
            _files[name][2] = False


def progress():
    """{"done", "total"} in bytes over all files since the start, so that it
    does not go back when one is there. None when nothing is downloaded now."""
    with _lock:
        if not any(running for _done, _total, running in _files.values()):
            return None
        return {"done": sum(file[0] for file in _files.values()), "total": sum(file[1] for file in _files.values())}


def https_context():
    """Certificate checks that also work on a new PC. Windows gives Python only
    the root certificates it has used before, and GitHub's may not be among
    them, so Mozilla's list is trusted as well."""
    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())
    return context


def download_if_missing(url, dest_path, sha256=None):
    """Download url to dest_path unless it is already there, and return the path.

    `url` can be a list of addresses, tried in order: when one cannot be
    reached, or gives a file that fails its checksum, the next is tried. A
    plain http address is only used with a checksum, since nothing else
    protects such a download.

    The file is written under a temporary name and renamed on success, so an
    interrupted download is not mistaken for a complete file later. An
    existing file is trusted as is, so a start does not re-hash every model.
    """
    dest_path = Path(dest_path)
    if dest_path.exists():
        return dest_path

    urls = [url] if isinstance(url, str) else list(url)
    if sha256 is None and any(address.lower().startswith("http://") for address in urls):
        raise ValueError(f"{dest_path.name} cannot be downloaded over plain http without a checksum")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"[DL] Downloading {dest_path.name}...")
    partial = dest_path.with_name(dest_path.name + ".part")
    error = None
    for address in urls:
        try:
            _fetch(address, partial, dest_path.name, sha256)
            os.replace(partial, dest_path)
            ended(dest_path.name)
            return dest_path
        except Exception as e:
            error = e
            if len(urls) > 1:
                print(f"[DL] {address} did not work: {e}")
        finally:
            if partial.exists():
                try:
                    os.remove(partial)
                except OSError:
                    pass
    ended(dest_path.name, failed=True)
    raise error


def _fetch(url, partial, name, sha256):
    digest = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=60, context=https_context()) as response, open(partial, "wb") as handle:
        size = int(response.headers.get("content-length") or 0)
        report(name, 0, size)
        for chunk in iter(lambda: response.read(CHUNK_BYTES), b""):
            digest.update(chunk)
            handle.write(chunk)
            report(name, handle.tell(), size)
    if sha256 is not None and digest.hexdigest() != sha256:
        raise ValueError(f"{name} failed its checksum: expected {sha256}, got {digest.hexdigest()}")
