"""Models load off the critical path, so the server can bind immediately."""
import threading
import time

import pytest

from analyzer.registry import ModelRegistry


def test_get_returns_what_the_loader_produced():
    registry = ModelRegistry()
    registry.register("thing", lambda: "loaded")
    registry.start()
    assert registry.get("thing", timeout=10) == "loaded"


def test_get_starts_the_loaders_when_nobody_else_did():
    """The CLI and standalone test runs never call start(), and must not hang."""
    registry = ModelRegistry()
    registry.register("thing", lambda: "loaded")
    assert registry.get("thing", timeout=10) == "loaded"


def test_start_returns_before_a_slow_loader_finishes():
    registry = ModelRegistry()
    registry.register("slow", lambda: (time.sleep(0.5), "done")[1])

    began = time.perf_counter()
    registry.start()
    elapsed = time.perf_counter() - began

    assert elapsed < 0.3, f"start() blocked for {elapsed:.2f}s"
    assert registry.get("slow", timeout=10) == "done"


def test_is_ready_reports_progress_without_blocking():
    release = threading.Event()
    registry = ModelRegistry()
    registry.register("gated", lambda: (release.wait(10), "ready")[1])
    registry.start()

    assert registry.is_ready("gated") is False
    release.set()
    registry.get("gated", timeout=10)
    assert registry.is_ready("gated") is True


def test_a_failing_loader_raises_for_every_caller():
    registry = ModelRegistry()

    def explode():
        raise RuntimeError("model file corrupt")

    registry.register("broken", explode)
    registry.start()

    with pytest.raises(RuntimeError) as excinfo:
        registry.get("broken", timeout=10)
    assert "model file corrupt" in str(excinfo.value.__cause__)
    with pytest.raises(RuntimeError) as excinfo:
        registry.get("broken", timeout=10)
    assert "model file corrupt" in str(excinfo.value.__cause__)


def test_a_failing_loader_does_not_stop_the_others():
    registry = ModelRegistry()
    registry.register("broken", lambda: (_ for _ in ()).throw(RuntimeError("nope")))
    registry.register("fine", lambda: "ok")
    registry.start()

    assert registry.get("fine", timeout=10) == "ok"
    with pytest.raises(RuntimeError):
        registry.get("broken", timeout=10)


def test_is_ready_is_false_for_a_failed_model():
    registry = ModelRegistry()
    registry.register("broken", lambda: (_ for _ in ()).throw(RuntimeError("nope")))
    registry.start()
    with pytest.raises(RuntimeError):
        registry.get("broken", timeout=10)
    assert registry.is_ready("broken") is False


def test_get_times_out_rather_than_hanging_forever():
    release = threading.Event()
    registry = ModelRegistry()
    registry.register("never", lambda: release.wait(30))
    registry.start()

    try:
        with pytest.raises(TimeoutError):
            registry.get("never", timeout=0.3)
    finally:
        release.set()      # do not leak a thread sleeping into the rest of the suite


def test_start_is_idempotent():
    calls = []
    registry = ModelRegistry()
    registry.register("counted", lambda: (calls.append(1), "v")[1])
    registry.start()
    registry.start()
    registry.get("counted", timeout=10)
    time.sleep(0.2)
    assert len(calls) == 1, "the loader ran more than once"


def test_registering_after_start_is_an_error_not_a_silent_hang():
    registry = ModelRegistry()
    registry.register("first", lambda: "a")
    registry.start()
    with pytest.raises(RuntimeError):
        registry.register("late", lambda: "b")


def test_unknown_name_is_an_error_not_a_hang():
    registry = ModelRegistry()
    registry.start()
    with pytest.raises(KeyError):
        registry.get("missing", timeout=1)


def test_failure_is_none_while_loading():
    release = threading.Event()
    registry = ModelRegistry()
    registry.register("gated", lambda: (release.wait(10), "ready")[1])
    registry.start()

    assert registry.failure("gated") is None
    release.set()      # do not leak a thread sleeping into the rest of the suite
    registry.get("gated", timeout=10)


def test_failure_is_none_after_success():
    registry = ModelRegistry()
    registry.register("thing", lambda: "loaded")
    registry.start()
    registry.get("thing", timeout=10)

    assert registry.failure("thing") is None


def test_failure_returns_the_loaders_exception():
    registry = ModelRegistry()

    def explode():
        raise RuntimeError("model file corrupt")

    registry.register("broken", explode)
    registry.start()
    with pytest.raises(RuntimeError):
        registry.get("broken", timeout=10)

    exc = registry.failure("broken")
    assert isinstance(exc, RuntimeError)
    assert "model file corrupt" in str(exc)


def test_failure_raises_for_unknown_name():
    registry = ModelRegistry()
    registry.start()
    with pytest.raises(KeyError):
        registry.failure("missing")


def broken_registry(*names):
    """A registry whose named models have all failed to load."""
    registry = ModelRegistry()
    for name in names:
        registry.register(name, lambda name=name: (_ for _ in ()).throw(RuntimeError(f"no {name}")))
    registry.start()
    for name in names:
        with pytest.raises(RuntimeError):
            registry.get(name, timeout=10)
    return registry


def test_analysis_failure_names_the_model_that_failed():
    """Only "faces" is registered: an unregistered "yolo" has not failed."""
    name, error = broken_registry("faces").analysis_failure()
    assert name == "faces"
    assert "no faces" in str(error)


def test_analysis_failure_reports_the_detector_first():
    name, _ = broken_registry("faces", "yolo").analysis_failure()
    assert name == "yolo"


def test_analysis_can_run_without_the_scene_model():
    assert broken_registry("scene").analysis_failure() is None


def test_analysis_failure_does_not_wait_for_a_model_still_loading():
    release = threading.Event()
    registry = ModelRegistry()
    registry.register("faces", lambda: release.wait(10))
    registry.start()

    assert registry.analysis_failure() is None
    release.set()      # do not leak a thread sleeping into the rest of the suite
    registry.get("faces", timeout=10)


def test_only_models_that_analysis_needs_count_as_loading():
    import threading

    from analyzer.registry import ModelRegistry

    release = threading.Event()
    registry = ModelRegistry()
    registry.register("yolo", lambda: "ready")
    registry.register("tagger", lambda: release.wait(10))
    registry.register("scene", lambda: release.wait(10))
    assert registry.analysis_loading() == [], "nothing loads before start()"
    registry.start()
    registry.get("yolo", timeout=10)
    assert registry.analysis_loading() == ["tagger"]
    release.set()
    registry.get("tagger", timeout=10)
    assert registry.analysis_loading() == []
