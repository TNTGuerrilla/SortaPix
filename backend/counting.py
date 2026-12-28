"""How many photos and videos are in a folder that someone may add, and how
large they are. Reads only the listings, in the background, and also those of
subfolders that are not ticked, so that one can choose by it."""
import threading
import time
from collections import defaultdict

from backend import survey
from database import folders

# A count that nobody looks at any more ends, since it keeps a drive awake.
FORGET_SEC = 90

_counts = {}  # {key of the folder: Count}
_lock = threading.Lock()


class Count:
    def __init__(self, address):
        self.address = address
        self.asked = time.monotonic()
        self._stopped = False
        self._lock = threading.Lock()
        # By the key of each folder: files directly in it, files in all of it
        # as (number, size, number of those only in the cloud), and how many
        # folders in it have not been read yet.
        self._direct = {}
        self._all = defaultdict(lambda: [0, 0, 0])
        self._unread = defaultdict(int, {folders.key(address): 1})
        self._chosen = None, None  # what was ticked, and the rules from that
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _way(self, place):
        """The keys of a folder and of those around it, up to the counted one."""
        top = folders.key(self.address)
        for around in folders.and_above(place):
            yield around
            if around == top:
                return

    def _run(self):
        try:
            for path, files, inside in survey.contents(self.address):
                if self._stopped or time.monotonic() - self.asked > FORGET_SEC:
                    self._stopped = True
                    return
                found = [0, 0, 0]
                for file in files or ():
                    if file.online_only:
                        found[2] += 1
                    else:
                        found[0] += 1
                        found[1] += file.size
                place = folders.key(path)
                with self._lock:
                    self._direct[place] = found
                    for around in self._way(place):
                        self._all[around] = [a + b for a, b in zip(self._all[around], found)]
                        self._unread[around] += len(inside) - 1
                    for one in inside:
                        self._unread[folders.key(one)] = 1
        except Exception as e:
            print(f"[FOLDERS] Could not count {self.address}: {e}")
        with self._lock:
            self._unread.clear()

    def stop(self):
        self._stopped = True

    @property
    def is_usable(self):
        return not self._stopped

    def of(self, path):
        """What is known about one folder. Counted is True once that is all."""
        place = folders.key(path)
        with self._lock:
            items, size, online = self._all.get(place, (0, 0, 0))
            # One that was not reached yet has nothing, which says nothing.
            counted = not self._unread.get(place) and (place in self._direct or not self._unread)
            return {"items": items, "size": size, "only_online": online,
                    "direct": self._direct.get(place, (0,))[0], "counted": counted}

    def chosen(self, choices):
        """The number and size of what would be added with these checkboxes, a
        list of (path, included) in the order they were clicked. Raises
        ValueError if they are not possible."""
        rules = self._rules(choices)
        with self._lock:
            top = folders.key(self.address)
            if not rules.mixed(self.address):
                items, size, _online = self._all.get(top, (0, 0, 0)) if rules.included(self.address) else (0, 0, 0)
            else:
                found = [(items, size) for place, (items, size, _online) in self._direct.items()
                         if items and rules.included(place)]
                items, size = sum(one[0] for one in found), sum(one[1] for one in found)
            return {"items": items, "size": size, "counted": not self._unread.get(top)}

    def _rules(self, choices):
        choices, (known, rules) = list(choices), self._chosen
        if rules is None or known != choices:
            rules = folders.rules_after_adding(self.address, choices)
            self._chosen = choices, rules
        return rules


def start(address):
    """Count a folder anew."""
    with _lock:
        for place, count in list(_counts.items()):
            if place == folders.key(address) or time.monotonic() - count.asked > FORGET_SEC:
                count.stop()
                del _counts[place]
        _counts[folders.key(address)] = count = Count(address)
        return count


def running(address):
    """The count of a folder, or None if there is none, or it has ended early."""
    with _lock:
        count = _counts.get(folders.key(address))
        if count is None or not count.is_usable:
            return None
        count.asked = time.monotonic()
        return count


def stop(address):
    with _lock:
        count = _counts.pop(folders.key(address), None)
        if count is not None:
            count.stop()
