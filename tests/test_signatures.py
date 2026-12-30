"""Signing a release, and the key for it."""
import hashlib
import json
import zipfile

import pytest

from backend import signatures
from tools import sign_release

PASSWORD = "a long password"


@pytest.fixture
def key(tmp_path, monkeypatch):
    """A new key, with the file that SortaPix ships."""
    keys = tmp_path / "update_keys.txt"
    keys.write_text("# Who may sign\n", encoding="utf-8")
    monkeypatch.setattr(signatures, "KEYS", keys)
    typed = [PASSWORD, PASSWORD]
    monkeypatch.setattr(sign_release, "ask", lambda _question: typed.pop(0))
    sign_release.new_key(tmp_path / "private/key.pem")
    return tmp_path / "private/key.pem"


def package(folder, keys):
    file = folder / "sortapix-1.2.0.zip"
    with zipfile.ZipFile(file, "w") as archive:
        archive.writestr("SortaPix/release.json", json.dumps({"version": "1.2.0"}))
        archive.writestr("SortaPix/backend/update_keys.txt", keys)
    return file


def test_a_signed_release_is_accepted(key, tmp_path, monkeypatch):
    monkeypatch.setattr(sign_release, "ask", lambda _question: PASSWORD)
    file = package(tmp_path, signatures.KEYS.read_text(encoding="utf-8"))
    signature = sign_release.sign(file, key)
    assert signature.name == "sortapix-1.2.0.zip.sig"
    sha256, text = hashlib.sha256(file.read_bytes()).hexdigest(), signature.read_text(encoding="ascii")
    assert signatures.is_valid("1.2.0", sha256, text)
    assert not signatures.is_valid("1.3.0", sha256, text) and not signatures.is_valid("1.2.0", "0" * 64, text)


def test_the_key_is_useless_without_its_password_and_is_not_in_what_is_shipped(key, tmp_path, monkeypatch):
    assert b"ENCRYPTED" in key.read_bytes()
    monkeypatch.setattr(sign_release, "ask", lambda _question: "another password")
    with pytest.raises(SystemExit, match="password is wrong"):
        sign_release.sign(package(tmp_path, signatures.KEYS.read_text(encoding="utf-8")), key)
    assert len(signatures.public_keys()) == 1 and "PRIVATE" not in signatures.KEYS.read_text(encoding="utf-8")


def test_a_release_whose_copies_would_refuse_the_next_one_is_not_signed(key, tmp_path, monkeypatch):
    monkeypatch.setattr(sign_release, "ask", lambda _question: PASSWORD)
    with pytest.raises(SystemExit, match="does not have the public part of this key"):
        sign_release.sign(package(tmp_path, "# none\n"), key)
    assert not list(tmp_path.glob("*.sig"))


def test_an_existing_key_is_never_replaced(key):
    before = key.read_bytes()
    with pytest.raises(SystemExit, match="is a key already"):
        sign_release.new_key(key)
    assert key.read_bytes() == before


@pytest.mark.parametrize("typed, message", [(["short", "short"], "at least 12"), ([PASSWORD, "another one"], "not the same")])
def test_a_password_that_is_weak_or_mistyped_makes_no_key(tmp_path, monkeypatch, typed, message):
    monkeypatch.setattr(sign_release, "ask", lambda _question: typed.pop(0))
    with pytest.raises(SystemExit, match=message):
        sign_release.new_key(tmp_path / "key.pem")
    assert not (tmp_path / "key.pem").exists()


def test_a_key_does_not_go_into_the_project(monkeypatch):
    with pytest.raises(SystemExit, match="outside of the project"):
        sign_release.new_key(sign_release.REPO / "key.pem")
