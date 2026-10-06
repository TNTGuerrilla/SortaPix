"""scan_unprocessed refuses to walk any files when the detector failed to load.

A YOLOE that could not encode its vocabulary detects nothing, so scanning
anyway would silently mark real photos as processed with no object tags and
they would never be retried. The gate must run before backend.api is even
imported, since that import pulls in the rest of the app.
"""
import asyncio
import sys
import types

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

    monkeypatch.setattr(models, "failure", lambda name: RuntimeError("no encoder"))
    monkeypatch.setattr(scanner, "load_settings", lambda: _settings(tmp_path))
    calls = []
    _install_fake_backend_api(monkeypatch, calls)

    asyncio.run(scanner.scan_unprocessed())

    assert calls == []
    assert "[SCAN] Detector unavailable" in capsys.readouterr().out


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
        return RuntimeError("no encoder") if state["failed"] else None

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
    assert "[SCAN] Detector unavailable" in capsys.readouterr().out
