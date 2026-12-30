"""Settings that reach beyond the library belong to the computer itself."""
import json

import pytest
from fastapi.testclient import TestClient

import backend.api as api
import config
from backend import host_link


@pytest.fixture
def file(tmp_path, monkeypatch):
    before = dict(config.settings)
    monkeypatch.setattr(config, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(host_link, "FILE", str(tmp_path / "host-browsers.json"))
    config.save_settings({"TESSERACT_PATH": "C:/ours.exe", "ALLOWED_HOSTS": ["ours.example"]})
    yield tmp_path / "config.json"
    config.settings.clear()
    config.settings.update(before)


SENT = {"tesseract_path": "//elsewhere/theirs.exe", "allowed_hosts": "*"}


def saved(file):
    kept = json.loads(file.read_text())
    return kept["TESSERACT_PATH"], kept["ALLOWED_HOSTS"]


def test_another_device_cannot_choose_a_program_or_the_addresses(file):
    """Or anyone in the network could have SortaPix start their program, or let
    foreign websites reach it through a browser."""
    other = TestClient(api.app)
    other.post("/settings", data=SENT, follow_redirects=False)
    other.post("/settings", data={}, follow_redirects=False)
    assert saved(file) == ("C:/ours.exe", ["ours.example"])
    page = other.get("/settings").text
    for name in ("tesseract_path", "allowed_hosts"):
        assert " disabled" in page[page.index(f'id="{name}"'):].split(">")[0]


def test_this_computer_can(file):
    host = TestClient(api.app)
    host.get(host_link.create())
    host.post("/settings", data=SENT, follow_redirects=False)
    assert saved(file) == ("//elsewhere/theirs.exe", ["*"])
    host.post("/settings", data={"tesseract_path": "", "allowed_hosts": ""}, follow_redirects=False)
    assert saved(file) == (None, [])
    page = host.get("/settings").text
    assert " disabled" not in page[page.index('id="allowed_hosts"'):].split(">")[0]
