"""The web UI must not wait for the AI models."""
import importlib
import subprocess
import sys
from pathlib import Path

import pytest


def test_api_does_not_import_categorize_at_module_scope():
    """Importing categorize is the expensive part of startup.

    Restores sys.modules afterwards. Dropping the modules permanently would
    leave later tests with a second, unstarted ModelRegistry singleton and an
    empty identity registry, and would load every model a second time.
    """
    names = [m for m in sys.modules if m.startswith(("backend", "analyzer"))]
    saved = {name: sys.modules[name] for name in names}
    try:
        for name in names:
            sys.modules.pop(name, None)

        importlib.import_module("backend.api")

        assert "analyzer.categorize" not in sys.modules, (
            "backend.api pulled in analyzer.categorize at import, so the server "
            "still waits for every model before it can bind"
        )
    finally:
        for name in list(sys.modules):
            if name.startswith(("backend", "analyzer")) and name not in saved:
                sys.modules.pop(name, None)
        sys.modules.update(saved)


START_MAIN_WEB = """
import getpass, runpy, subprocess, sys
from unittest import mock
sys.argv = ["main_web.py", *sys.argv[1:]]
nobody_types = mock.patch.object(getpass, "getpass", side_effect=EOFError)
with nobody_types, mock.patch.object(subprocess, "Popen") as run:
    run.return_value.wait.return_value = 0
    try:
        runpy.run_path("main_web.py", run_name="__main__")
    except SystemExit:
        pass
loaded = sorted({name.split(".")[0] for name in sys.modules} & {"backend", "analyzer", "database", "torch", "uvicorn"})
print("started" if run.called else "not started", *loaded)
"""


def start_main_web(*arguments):
    """The last line says whether the server started, and which parts of the
    app this process had loaded by then."""
    result = subprocess.run([sys.executable, "-c", START_MAIN_WEB, *arguments], capture_output=True, text=True,
                            cwd=Path(__file__).resolve().parents[1], timeout=60)
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()[-1]


def test_main_web_does_not_load_the_app_itself():
    """The launcher starts the server in a process of its own. It stays small,
    and an update can exchange packages that it has not loaded."""
    assert start_main_web() == "started"


def test_resetting_the_password_starts_no_server_and_loads_no_models():
    assert start_main_web("--reset-password") == "not started backend"


@pytest.mark.slow
def test_pages_that_need_no_model_answer_while_loading(monkeypatch, tmp_path):
    """None of these handlers touch a model, so none may block on one."""
    import asyncio

    from fastapi.testclient import TestClient
    from analyzer.registry import models
    from database import db

    def refuse(name, timeout=None):
        raise TimeoutError(f"{name} deliberately withheld")

    monkeypatch.setattr(models, "get", refuse)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "metadata.db"))

    async def idle():
        await asyncio.Event().wait()

    import backend.embedding_indexer as embedding_indexer
    monkeypatch.setattr(embedding_indexer, "run_indexer", idle)

    # The startup thread must hand the text tower preload a stop event that
    # shutdown sets; recorded here instead of loading the real tower.
    import threading

    from analyzer import embeddings
    preloads = []
    preload_called = threading.Event()

    def record_preload(stop):
        preloads.append(stop)
        preload_called.set()

    monkeypatch.setattr(embeddings, "preload_text_model", record_preload)

    import backend.api as api
    with TestClient(api.app) as client:
        for path in ("/", "/people", "/albums", "/map", "/settings"):
            assert client.get(path).status_code == 200, f"{path} blocked on a model"
        assert preload_called.wait(60), "startup never started the text tower preload"
        assert not preloads[0].is_set()
    assert preloads[0].is_set()
