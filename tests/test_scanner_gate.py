"""scan_unprocessed refuses to walk any files when the detector failed to load.

Without the models that tag photos nothing would be found, so scanning
anyway would silently mark real photos as processed with no object tags and
they would never be retried. The gate must run before the analyzer or
backend.api is even imported, since those imports pull in the rest of the app.
"""
import asyncio
import os
import sys
import threading
import types

import pytest

from analyzer.registry import models
import backend.scanner as scanner


def _settings(tmp_path):
    return {"NETWORK_SCAN_DIR": str(tmp_path), "PERMANENT_MEDIA_DIR": str(tmp_path)}


def _install_fake_app(monkeypatch, calls, results=None, announced=None):
    """Replace the analyzer with one that only records the files it is given,
    and answers with results[name], a (metadata, error) pair."""
    def process_files(paths):
        for path in paths:
            calls.append(path)
            yield path, *(results or {}).get(os.path.basename(path), ({}, None))

    async def broadcast_new_media(path):
        if announced is not None:
            announced.append(path)

    monkeypatch.setitem(sys.modules, "analyzer.categorize", types.SimpleNamespace(process_files=process_files))
    monkeypatch.setitem(sys.modules, "backend.api", types.SimpleNamespace(broadcast_new_media=broadcast_new_media))


def test_scan_is_skipped_when_the_detector_failed(tmp_path, monkeypatch, capsys):
    (tmp_path / "photo.jpg").write_bytes(b"fake")

    monkeypatch.setattr(models, "failure", lambda name: RuntimeError("no detector"))
    monkeypatch.setattr(scanner, "load_settings", lambda: _settings(tmp_path))
    calls = []
    _install_fake_app(monkeypatch, calls)

    asyncio.run(scanner.scan_unprocessed())

    assert calls == []
    assert "[SCAN] Tagging unavailable" in capsys.readouterr().out


def test_scan_runs_when_the_detector_is_fine(tmp_path, monkeypatch):
    (tmp_path / "photo.jpg").write_bytes(b"fake")

    monkeypatch.setattr(models, "failure", lambda name: None)
    monkeypatch.setattr(scanner, "load_settings", lambda: _settings(tmp_path))
    calls = []
    _install_fake_app(monkeypatch, calls)

    asyncio.run(scanner.scan_unprocessed())

    assert len(calls) == 1


def test_scan_stops_when_the_detector_fails_mid_sweep(tmp_path, monkeypatch, capsys):
    """Checking the gate once before the walk is not enough. A detector that fails on a
    later file in a long sweep must stop the rest of the sweep too, or those
    files would be marked processed with no object tags and never retried."""
    (tmp_path / "a.jpg").write_bytes(b"fake")
    (tmp_path / "b.jpg").write_bytes(b"fake")

    state = {"failed": False}

    def failure(name):
        return RuntimeError("no detector") if state["failed"] else None

    monkeypatch.setattr(models, "failure", failure)
    monkeypatch.setattr(scanner, "load_settings", lambda: _settings(tmp_path))

    class FailsAfterOne(list):
        def append(self, path):
            super().append(path)
            state["failed"] = True

    calls = FailsAfterOne()
    _install_fake_app(monkeypatch, calls)

    asyncio.run(scanner.scan_unprocessed())

    assert len(calls) == 1
    assert "[SCAN] Tagging unavailable" in capsys.readouterr().out


def _only_faces_failed(name):
    return RuntimeError("no download") if name == "faces" else None


def test_scan_is_skipped_when_only_the_face_models_failed(tmp_path, monkeypatch, capsys):
    (tmp_path / "photo.jpg").write_bytes(b"fake")

    monkeypatch.setattr(models, "failure", _only_faces_failed)
    monkeypatch.setattr(scanner, "load_settings", lambda: _settings(tmp_path))
    calls = []
    _install_fake_app(monkeypatch, calls)

    asyncio.run(scanner.scan_unprocessed())

    assert calls == []
    out = capsys.readouterr().out
    assert "[SCAN] The face models could not be loaded" in out
    assert "no download" in out
    assert "Tagging" not in out


def test_scan_stops_when_the_face_models_fail_mid_sweep(tmp_path, monkeypatch, capsys):
    (tmp_path / "a.jpg").write_bytes(b"fake")
    (tmp_path / "b.jpg").write_bytes(b"fake")
    calls = []

    monkeypatch.setattr(models, "failure", lambda name: _only_faces_failed(name) if calls else None)
    monkeypatch.setattr(scanner, "load_settings", lambda: _settings(tmp_path))
    _install_fake_app(monkeypatch, calls)

    asyncio.run(scanner.scan_unprocessed())

    assert len(calls) == 1
    assert "[SCAN] The face models could not be loaded" in capsys.readouterr().out


@pytest.mark.slow
def test_the_command_line_scan_waits_for_the_face_models_and_stops_if_they_failed(tmp_path, monkeypatch):
    import typer

    import main

    waited, walked, logged = [], [], []

    def get(name, timeout):
        waited.append(name)
        if name == "faces":
            raise RuntimeError("failed to load")

    monkeypatch.setattr(main.db, "init_db", lambda: None)
    monkeypatch.setattr(main.models, "start", lambda: None)
    monkeypatch.setattr(main.models, "get", get)
    monkeypatch.setattr(main.models, "failure",
                        lambda name: _only_faces_failed(name) if name in waited else None)
    monkeypatch.setattr(main, "get_media_paths", lambda directory: walked.append(directory) or [])
    monkeypatch.setattr(main, "log", logged.append)

    with pytest.raises(typer.Exit) as stopped:
        main.scan(str(tmp_path))

    assert stopped.value.exit_code == 1
    assert waited == ["yolo", "tagger", "faces"]
    assert walked == []
    assert "face models could not be loaded" in logged[-1] and "no download" in logged[-1]


def test_a_scan_waits_while_the_models_download(tmp_path, monkeypatch, capsys):
    """The first start downloads for minutes, and a file tried meanwhile would
    fail and be left for the next scan."""
    (tmp_path / "photo.jpg").write_bytes(b"fake")
    calls, checks = [], []

    def loading():
        checks.append(len(calls))
        return ["tagger"] if len(checks) < 4 else []

    async def no_sleep(seconds):
        pass

    monkeypatch.setattr(models, "analysis_loading", loading)
    monkeypatch.setattr(models, "failure", lambda name: None)
    monkeypatch.setattr(scanner.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(scanner, "load_settings", lambda: _settings(tmp_path))
    _install_fake_app(monkeypatch, calls)

    asyncio.run(scanner.scan_unprocessed())

    assert checks == [0, 0, 0, 0]
    assert len(calls) == 1
    assert "Waiting for the models to load: tagger" in capsys.readouterr().out


def test_an_upload_waits_while_the_models_download(monkeypatch):
    """Otherwise it would give up after a minute and stay in staging, where
    nothing retries it."""
    from backend import api

    events, checks = [], []

    def loading():
        checks.append(1)
        return ["tagger"] if len(checks) < 4 else []

    async def no_sleep(seconds):
        events.append("waited")

    monkeypatch.setattr(models, "analysis_loading", loading)
    monkeypatch.setattr(models, "failure", lambda name: None)
    monkeypatch.setattr(scanner.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(api, "_analyze_on_worker", lambda path, move: events.append("analyzed"))

    asyncio.run(api.process_upload("photo.jpg", move_to_permanent=True))

    assert "waited" in events and events[-1] == "analyzed"


def test_a_scan_stops_waiting_once_a_model_has_failed(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(models, "analysis_loading", lambda: ["tagger"])
    monkeypatch.setattr(models, "failure", lambda name: RuntimeError("offline") if name == "yolo" else None)
    asyncio.run(asyncio.wait_for(scanner.scan_unprocessed(), 5))
    assert "[SCAN] Tagging unavailable, not scanning: offline" in capsys.readouterr().out


def test_a_scan_announces_only_what_it_added_and_survives_a_failure(tmp_path, monkeypatch, capsys):
    """Announcing files already in the library would send all of it to every
    open page on each sweep."""
    for name in ("broken.jpg", "known.jpg", "new.jpg"):
        (tmp_path / name).write_bytes(b"fake")
    calls, announced = [], []
    monkeypatch.setattr(models, "failure", lambda name: None)
    monkeypatch.setattr(scanner, "load_settings", lambda: _settings(tmp_path))
    _install_fake_app(monkeypatch, calls, announced=announced, results={
        "broken.jpg": ({}, ValueError("cannot read")),
        "new.jpg": ({"indexed_path": "library/new.jpg"}, None)})

    asyncio.run(scanner.scan_unprocessed())

    assert len(calls) == 3
    assert announced == ["library/new.jpg"]
    out = capsys.readouterr().out
    assert "broken.jpg: cannot read" in out
    assert "3 files, 1 new" in out


def test_a_scan_does_not_hold_up_the_website(tmp_path, monkeypatch):
    """Neither walking the folders nor analyzing may run on the event loop."""
    (tmp_path / "photo.jpg").write_bytes(b"fake")
    walked_on = []
    walk = os.walk
    monkeypatch.setattr(models, "failure", lambda name: None)
    monkeypatch.setattr(scanner, "load_settings", lambda: _settings(tmp_path))
    monkeypatch.setattr(scanner.os, "walk", lambda path: walked_on.append(threading.current_thread()) or walk(path))
    _install_fake_app(monkeypatch, [])

    asyncio.run(scanner.scan_unprocessed())

    assert walked_on and threading.main_thread() not in walked_on


def test_waiting_uploads_leave_the_website_its_threads(monkeypatch):
    """Pages such as View Similar run on asyncio's own threads. Dozens of
    uploads waiting for their turn must not use them all up."""
    from backend import api

    release = threading.Event()
    monkeypatch.setattr(models, "failure", lambda name: None)
    monkeypatch.setattr(api, "_analyze_on_worker", lambda path, move: release.wait(10) and {})

    async def upload_many():
        uploads = [asyncio.create_task(api.process_upload(f"{i}.jpg")) for i in range(60)]
        await asyncio.sleep(0.1)
        try:
            return await asyncio.wait_for(asyncio.to_thread(lambda: "page"), 3)
        finally:
            release.set()
            await asyncio.gather(*uploads)

    assert asyncio.run(upload_many()) == "page"
