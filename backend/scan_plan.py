"""What a scan has to analyze, what it has done, and how long the rest takes.

Filled by the comparison of the folders while the analysis already works on it,
so it is used from several threads. Knows nothing of the disk or the library.
"""
import os
import threading
from collections import deque
from dataclasses import dataclass

from analyzer.media_frames import is_video_path
from database import folders

# How long a megabyte of video takes, compared to a photo. A guess, which
# counts less with every video that is measured.
VIDEO_MB_IN_PHOTOS = 0.12
GUESS_COUNTS_AS_MB = 50
# How much older measurements count with each new one, as the speed changes.
KEEP = 0.995
# Before that, a time would be a guess.
MEASURE_FILES, MEASURE_SEC = 10, 3
# How many parts of a folder an overview names.
SHOWN_DONE, SHOWN_ACTIVE, SHOWN_WAITING = 2, 4, 3


def _is_in(place, top):
    """Whether a place is a folder or something in it. Both are keys."""
    return place == top or place.startswith(top if top.endswith(os.sep) else top + os.sep)


@dataclass
class Amount:
    photos: int = 0
    videos: int = 0
    photo_bytes: int = 0
    video_bytes: int = 0

    def add(self, file, times=1):
        if is_video_path(file.path):
            self.videos += times
            self.video_bytes += times * file.size
        else:
            self.photos += times
            self.photo_bytes += times * file.size

    def __add__(self, other):
        return Amount(self.photos + other.photos, self.videos + other.videos,
                      self.photo_bytes + other.photo_bytes, self.video_bytes + other.video_bytes)

    @property
    def items(self):
        return self.photos + self.videos

    @property
    def size(self):
        return self.photo_bytes + self.video_bytes


class _Speed:
    def __init__(self):
        self.files = 0
        self.seconds = 0
        self._photos = self._photo_sec = self._video_mb = self._video_sec = 0

    def measure(self, file, seconds):
        self.files += 1
        self.seconds += seconds
        if is_video_path(file.path):
            self._video_mb = self._video_mb * KEEP + file.size / 1e6
            self._video_sec = self._video_sec * KEEP + seconds
        else:
            self._photos = self._photos * KEEP + 1
            self._photo_sec = self._photo_sec * KEEP + seconds

    @property
    def is_known(self):
        return self.files >= MEASURE_FILES and self.seconds >= MEASURE_SEC

    def seconds_for(self, amount):
        """How long an amount takes. Without any measurement, only good to
        compare amounts with each other."""
        photo = self._photo_sec / self._photos if self._photo_sec else None
        if photo is None:
            photo = self._video_sec / self._video_mb / VIDEO_MB_IN_PHOTOS if self._video_sec and self._video_mb else 1
        guess = photo * VIDEO_MB_IN_PHOTOS
        megabyte = (self._video_sec + guess * GUESS_COUNTS_AS_MB) / (self._video_mb + GUESS_COUNTS_AS_MB)
        return amount.photos * photo + amount.video_bytes / 1e6 * megabyte


class _Folder:
    def __init__(self, folder_id, path):
        self.id, self.path = folder_id, path
        self.counted = False
        self.waiting = deque()
        self.working = {}  # {key of a file's place: file} for those being analyzed
        self.known = set()  # keys of every file that was added
        self.left_out = []  # keys of folders that were unticked since it was begun
        self.parts = {}  # {name of the subfolder, or "" for the folder itself: [to do, done]}
        self.new_in = {}  # {key of a folder: [items, size]} for new files that still wait

    def part_name(self, file):
        way = file.path[len(self.path):].lstrip(os.sep)
        return way.split(os.sep)[0] if os.sep in way else ""

    def part(self, file):
        return self.parts.setdefault(self.part_name(file), [Amount(), Amount()])

    def count_new(self, file, times):
        place = self.new_in.setdefault(folders.key(os.path.dirname(file.path)), [0, 0])
        place[0] += times
        place[1] += times * file.size

    @property
    def is_open(self):
        return not self.counted or bool(self.waiting) or bool(self.working)


class Plan:
    def __init__(self):
        self._lock = threading.Lock()
        self._folders = {}  # {number: _Folder}
        self._changed = set()  # keys of files that the library has already, with other content
        self._speed = _Speed()
        self._gave_up = False

    # The comparison

    def begin(self, folder_id, path):
        """A folder is about to be compared with the library, maybe again."""
        with self._lock:
            folder = self._folders.setdefault(folder_id, _Folder(folder_id, path))
            folder.counted, folder.left_out = False, []

    def add(self, folder_id, files, changed=False):
        """Files to analyze, which may have been added before."""
        with self._lock:
            folder = self._folders.get(folder_id)
            if folder is None or self._gave_up:
                return
            for file in files:
                place = folders.key(file.path)
                if place in folder.known or any(_is_in(place, top) for top in folder.left_out):
                    continue
                folder.known.add(place)
                folder.waiting.append(file)
                folder.part(file)[0].add(file)
                if changed:
                    self._changed.add(place)
                else:
                    folder.count_new(file, 1)

    def counted(self, folder_id):
        with self._lock:
            if folder_id in self._folders:
                self._folders[folder_id].counted = True

    # The analysis

    def next_folder(self):
        """(number, path) of the first folder with files to analyze, or None."""
        with self._lock:
            return next(((folder.id, folder.path) for folder in self._folders.values() if folder.waiting), None)

    def take(self, folder_id):
        """The path of the next file of a folder, or None."""
        with self._lock:
            folder = self._folders.get(folder_id)
            if folder is None or not folder.waiting:
                return None
            file = folder.waiting.popleft()
            folder.working[folders.key(file.path)] = file
            return file.path

    def finished(self, folder_id, path, seconds):
        """A file is analyzed, or cannot be. `seconds` since the one before."""
        with self._lock:
            folder = self._folders.get(folder_id)
            file = folder and folder.working.pop(folders.key(path), None)
            if file is None:
                return
            self._speed.measure(file, seconds)
            self._forget_waiting(folder, file)
            folder.part(file)[1].add(file)

    def _forget_waiting(self, folder, file):
        folder.part(file)[0].add(file, -1)
        if folders.key(file.path) not in self._changed:
            folder.count_new(file, -1)

    # What is not analyzed after all

    def leave_out(self, path):
        """Nothing in the folder at `path` is wanted any more."""
        top = folders.key(path)
        with self._lock:
            for folder in self._folders.values():
                kept = deque()
                for file in folder.waiting:
                    place = folders.key(file.path)
                    if _is_in(place, top):
                        folder.known.discard(place)
                        self._forget_waiting(folder, file)
                    else:
                        kept.append(file)
                folder.waiting = kept
                folder.left_out.append(top)

    def drop(self, folder_id, path):
        """Skip the rest of a folder, as the file at `path` and others cannot
        be read any more. They may be added again."""
        with self._lock:
            folder = self._folders.get(folder_id)
            if folder is not None:
                folder.known.difference_update(folder.working, (folders.key(file.path) for file in folder.waiting),
                                               (folders.key(path),))
                self._drop(folder)

    def give_up(self):
        """Skip everything, now and later."""
        with self._lock:
            self._gave_up = True
            for folder in self._folders.values():
                self._drop(folder)

    def _drop(self, folder):
        for file in [*folder.waiting, *folder.working.values()]:
            self._forget_waiting(folder, file)
        folder.waiting.clear()
        folder.working.clear()

    # What pages show

    def is_open(self, folder_id):
        with self._lock:
            return folder_id in self._folders and self._folders[folder_id].is_open

    def waiting_in(self, path):
        """(number, size) of the new files in a folder that are not in the
        library yet."""
        top, items, size = folders.key(path), 0, 0
        with self._lock:
            for folder in self._folders.values():
                for place, (its_items, its_size) in folder.new_in.items():
                    if its_items and _is_in(place, top):
                        items, size = items + its_items, size + its_size
        return items, size

    def overview(self):
        with self._lock:
            found = [self._describe(folder) for folder in self._folders.values()]
            to_do, done = self._sums(self._folders.values())
            current = next((folder.id for folder in self._folders.values() if folder.waiting or folder.working), None)
            for one in found:
                one["state"] = ("adding" if one["id"] == current else "waiting" if one["done"] < one["total"]
                                else "counting" if one["counting"] else "done")
            return {**self._numbers(to_do, done, all(folder.counted for folder in self._folders.values())),
                    "folders": found}

    @staticmethod
    def _sums(some):
        to_do, done = Amount(), Amount()
        for folder in some:
            for its_to_do, its_done in folder.parts.values():
                to_do, done = to_do + its_to_do, done + its_done
        return to_do, done

    def _numbers(self, to_do, done, counted):
        left, spent = self._speed.seconds_for(to_do), self._speed.seconds_for(done)
        return {"counting": not counted, "done": done.items, "total": to_do.items + done.items,
                "size": to_do.size + done.size,
                # Nobody knows how much of a folder is done before it is counted.
                "part": spent / (left + spent) if counted and left + spent else None,
                "left": left if counted and to_do.items and self._speed.is_known else None}

    def _describe(self, folder):
        working = {folder.part_name(file) for file in folder.working.values()}
        done, active, waiting = [], [], []
        for name, (its_to_do, its_done) in folder.parts.items():
            if not its_to_do.items and not its_done.items:
                continue  # it was left out
            state = "done" if not its_to_do.items else "adding" if name in working or its_done.items else "waiting"
            {"done": done, "adding": active, "waiting": waiting}[state].append(
                {"name": name, "state": state, **self._numbers(its_to_do, its_done, folder.counted)})
        active, waiting = active[:SHOWN_ACTIVE], active[SHOWN_ACTIVE:] + waiting
        shown = done[-SHOWN_DONE:] + active + waiting[:SHOWN_WAITING]
        return {"id": folder.id, "address": folder.path, **self._numbers(*self._sums([folder]), folder.counted),
                "parts": shown if len(done) + len(active) + len(waiting) > 1 or any(part["name"] for part in shown) else [],
                "more_done": max(0, len(done) - SHOWN_DONE), "more_waiting": max(0, len(waiting) - SHOWN_WAITING)}
