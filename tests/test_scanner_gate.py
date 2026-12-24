"""scan_unprocessed refuses to walk any files when the detector failed to load.

Without the models that tag photos nothing would be found, so scanning
anyway would silently mark real photos as processed with no object tags and
they would never be retried. The gate must run before backend.api is even
imported, since that import pulls in the rest of the app.
"""
import asyncio
import sys
import types

import pytest

from analyzer.registry import models
import backend.scanner as scanner


def _settings(tmp_path):
    return {"NETWORK_SCAN_DIR": str(tmp_path), "PERMANENT_MEDIA_DIR": str(tmp_path)}


def _install_fake_backend_api(monkeypatch, calls):
    async def fake_process_upload(path):
        calls.append(path)

    fake_module = types.SimpleNamespace(process_upload=fake_process_upload)
    monkeypatch.setitem(sys.modules, "backend.api", fake_module)


def test_scan_is_skipped_when_the_detector_failed(tmp_path, monkeypatch, capsys):
    (tmp_path / "photo.jpg").write_bytes(b"fake")

    monkeypatch.setattr(models, "failure", lambda name: RuntimeError("no detector"))
    monkeypatch.setattr(scanner, "load_settings", lambda: _settings(tmp_path))
    calls = []
    _install_fake_backend_api(monkeypatch, calls)

    asyncio.run(scanner.scan_unprocessed())

    assert calls == []
    assert "[SCAN] Tagging unavailable" in capsys.readouterr().out


def test_scan_runs_when_the_detector_is_fine(tmp_path, monkeypatch):
    (tmp_path / "photo.jpg").write_bytes(b"fake")

    monkeypatch.setattr(models, "failure", lambda name: None)
    monkeypatch.setattr(scanner, "load_settings", lambda: _settings(tmp_path))
    calls = []
    _install_fake_backend_api(monkeypatch, calls)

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

    calls = []

    async def fake_process_upload(path):
        calls.append(path)
        state["failed"] = True

    fake_module = types.SimpleNamespace(process_upload=fake_process_upload)
    monkeypatch.setitem(sys.modules, "backend.api", fake_module)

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
    _install_fake_backend_api(monkeypatch, calls)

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
    _install_fake_backend_api(monkeypatch, calls)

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
    _install_fake_backend_api(monkeypatch, calls)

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
