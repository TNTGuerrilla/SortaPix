"""Model downloads are written atomically and checked against their hash."""
import hashlib
import ssl
import urllib.request

import pytest

from utils.download import download_if_missing

CONTENT = b"model bytes"


def test_a_download_matching_its_hash_is_kept(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(CONTENT)
    dest = tmp_path / "models" / "model.bin"

    result = download_if_missing(source.as_uri(), dest, sha256=hashlib.sha256(CONTENT).hexdigest())

    assert result == dest
    assert dest.read_bytes() == CONTENT


def test_a_download_with_the_wrong_hash_is_refused_and_removed(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(CONTENT)
    dest = tmp_path / "model.bin"

    with pytest.raises(ValueError, match="checksum"):
        download_if_missing(source.as_uri(), dest, sha256="0" * 64)

    assert not dest.exists()
    assert not dest.with_name(dest.name + ".part").exists()


@pytest.fixture
def new_pc(monkeypatch):
    """Windows gives Python only the root certificates it has used before."""
    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", lambda *_: None)


def knows_the_usual_roots(context):
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    return context.cert_store_stats()["x509_ca"] > 100


def test_models_can_be_downloaded_on_a_new_pc(tmp_path, monkeypatch, new_pc):
    source = tmp_path / "source.bin"
    source.write_bytes(CONTENT)
    contexts, urlopen = [], urllib.request.urlopen

    def recorded(url, timeout, context):
        contexts.append(context)
        return urlopen(url, timeout=timeout)

    monkeypatch.setattr(urllib.request, "urlopen", recorded)
    download_if_missing(source.as_uri(), tmp_path / "model.bin")
    assert knows_the_usual_roots(contexts[0])


def test_updates_can_be_found_on_a_new_pc(tmp_path, monkeypatch, new_pc):
    from backend import releases

    contexts = []

    def refuse(self, connection, request, **options):
        contexts.append(options["context"])
        raise OSError

    monkeypatch.setattr(urllib.request.HTTPSHandler, "do_open", refuse)
    release = releases.Release("1.0.0", "https://github.com/x", "", "", "https://github.com/x.sig")
    with pytest.raises(releases.UpdateError):
        releases.download(release, tmp_path / "x", None)
    with pytest.raises(releases.UpdateError):
        releases.check_signature(release)
    assert len(contexts) == 2 and all(knows_the_usual_roots(context) for context in contexts)


def test_an_existing_file_is_not_downloaded_again(tmp_path):
    dest = tmp_path / "model.bin"
    dest.write_bytes(b"already here")

    assert download_if_missing("http://invalid.invalid/model.bin", dest, sha256="0" * 64) == dest
    assert dest.read_bytes() == b"already here"
