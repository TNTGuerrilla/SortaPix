"""Model downloads are written atomically and checked against their hash."""
import hashlib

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


def test_an_existing_file_is_not_downloaded_again(tmp_path):
    dest = tmp_path / "model.bin"
    dest.write_bytes(b"already here")

    assert download_if_missing("http://invalid.invalid/model.bin", dest, sha256="0" * 64) == dest
    assert dest.read_bytes() == b"already here"
