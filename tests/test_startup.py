"""The web UI must not wait for the AI models."""
import importlib
import io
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


def test_main_web_does_not_import_the_app_at_module_scope():
    """The reloader parent must not import the whole stack, or its child
    imports it again and startup pays twice."""
    source = io.open(Path(__file__).resolve().parents[1] / "main_web.py", encoding="utf-8").read()
    offenders = [
        line for line in source.splitlines()
        if line.strip().startswith(("from backend", "import backend"))
    ]
    assert not offenders, f"main_web.py imports the app at module scope: {offenders}"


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
