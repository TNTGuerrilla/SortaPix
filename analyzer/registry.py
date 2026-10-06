"""Load heavy models on background threads.

Importing them at module scope kept the web server from binding for about ten
seconds. Each loader runs on its own daemon thread. Callers either wait for one
or ask whether it is ready yet, and waiting starts the loaders if nobody has,
so a CLI or a standalone test run does not block forever.
"""
import threading

# Long enough for a cold model load on a slow disk, short enough that a hung
# loader does not hold up process exit: asyncio.to_thread workers are joined at
# interpreter shutdown, so a worker parked here delays Ctrl-C by this long.
DEFAULT_TIMEOUT = 60


class ModelRegistry:
    def __init__(self):
        self._lock = threading.Lock()
        self._loaders = {}
        self._events = {}
        self._values = {}
        self._errors = {}
        self._started = False

    def register(self, name, loader):
        with self._lock:
            if self._started:
                raise RuntimeError(
                    f"cannot register {name!r} after start(); it would never load"
                )
            self._loaders[name] = loader
            self._events[name] = threading.Event()

    def start(self):
        """Spawn one thread per loader and return immediately."""
        with self._lock:
            if self._started:
                return
            self._started = True
            pending = list(self._loaders.items())

        for name, loader in pending:
            threading.Thread(target=self._run, args=(name, loader),
                             name=f"load-{name}", daemon=True).start()

    def _run(self, name, loader):
        try:
            value = loader()
        except BaseException as exc:      # noqa: BLE001 - re-raised to callers
            with self._lock:
                self._errors[name] = exc
            print(f"[MODEL ERROR] {name} failed to load: {exc}")
        else:
            with self._lock:
                self._values[name] = value
            print(f"[MODEL] {name} ready.")
        finally:
            self._events[name].set()

    def is_ready(self, name):
        with self._lock:
            if name not in self._events:
                raise KeyError(name)
            event = self._events[name]
            return event.is_set() and name in self._values

    def failure(self, name):
        """Return the loader's recorded exception, or None if it has not failed.

        Non-blocking, unlike get(): still loading counts as not failed (yet),
        so a caller that only wants to gate on a known failure never waits on
        a slow load just to ask.
        """
        with self._lock:
            if name not in self._events:
                raise KeyError(name)
            return self._errors.get(name)

    def get(self, name, timeout=DEFAULT_TIMEOUT):
        """Block until the model is loaded, then return it.

        Starts the loaders if nobody has yet. Raises the loader's own exception
        if it failed, so a broken model file surfaces at the call site rather
        than as a mysterious None.
        """
        with self._lock:
            if name not in self._events:
                raise KeyError(name)
            event = self._events[name]
            started = self._started

        if not started:
            self.start()

        if not event.wait(timeout):
            raise TimeoutError(f"model {name!r} was not ready within {timeout}s")

        with self._lock:
            if name in self._errors:
                raise RuntimeError(f"model {name!r} failed to load") from self._errors[name]
            return self._values[name]

    def wait_all(self, timeout=DEFAULT_TIMEOUT):
        for name in list(self._events):
            self.get(name, timeout=timeout)


models = ModelRegistry()
