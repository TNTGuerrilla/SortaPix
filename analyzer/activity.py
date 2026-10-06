"""Whether a full analysis is running, so background work can stay out of its way."""
import threading
from contextlib import contextmanager

_lock = threading.Lock()
_running = 0


@contextmanager
def analysis_running():
    global _running
    with _lock:
        _running += 1
    try:
        yield
    finally:
        with _lock:
            _running -= 1


def is_busy():
    with _lock:
        return _running > 0
