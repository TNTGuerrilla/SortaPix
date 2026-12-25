"""The threads that photos and video frames are analyzed on.

One photo spends much of its time on steps that use a single core, such as
reading text, so several at once finish far sooner than one after another.
Threads are enough: the models and Tesseract do their work outside Python's
interpreter lock, and all of them share one copy of the models.
"""
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor


class WorkerPool:
    def __init__(self, size):
        self.size = size
        self._threads = ThreadPoolExecutor(size, thread_name_prefix="analyze")

    def submit(self, fn, *args):
        return self._threads.submit(fn, *args)

    def shutdown(self):
        self._threads.shutdown(cancel_futures=True)

    def in_order(self, fn, items):
        """fn(item) for each item, worked on at once but yielded in order.

        Items are read only as fast as they are used, since each can be a
        decoded video frame. Must not be called from one of the pool's own
        threads, which would wait for itself.
        """
        room = threading.Semaphore(self.size + 1)

        def run(item):
            try:
                return fn(item)
            finally:
                room.release()

        waiting = deque()
        try:
            for item in items:
                room.acquire()
                waiting.append(self.submit(run, item))
                while waiting and waiting[0].done():
                    yield waiting.popleft().result()
            while waiting:
                yield waiting.popleft().result()
        finally:
            for future in waiting:
                future.cancel()
