"""Several photos are analyzed at once, with the result of doing them in turn."""
import os
import subprocess
import sys
import threading
import time

import numpy as np
import pytest

from analyzer.workers import WorkerPool
from config import resolve_analysis_workers

GB = 1024 ** 3


@pytest.fixture
def pool():
    pool = WorkerPool(4)
    yield pool
    pool.shutdown()


@pytest.mark.parametrize("cpus, memory_gb, expected", [
    (2, 32, 1), (4, 32, 1),  # measured: no gain, and nothing left for the website
    (8, 32, 3), (12, 32, 5), (24, 64, 8), (64, 256, 8),
    (24, 8, 4), (24, 6, 2), (24, 4, 1), (24, 2, 1),
])
def test_the_number_of_workers_fits_the_pc(cpus, memory_gb, expected):
    assert resolve_analysis_workers(0, cpus, memory_gb * GB) == expected


@pytest.mark.parametrize("cpus, memory_gb, expected", [(2, 32, 1), (4, 32, 3), (8, 32, 6), (24, 64, 8), (24, 6, 2)])
def test_a_graphics_card_leaves_room_for_more_workers(cpus, memory_gb, expected):
    assert resolve_analysis_workers(0, cpus, memory_gb * GB, graphics_card=True) == expected


def test_a_configured_number_of_workers_is_used():
    assert resolve_analysis_workers(6, 4, 4 * GB) == 6
    assert resolve_analysis_workers("two", 8, 32 * GB) == 3


def test_results_come_in_order_though_later_ones_finish_first(pool):
    def work(delay):
        time.sleep(delay)
        return delay

    delays = [0.2, 0.1, 0.0, 0.05, 0.0, 0.0]
    assert list(pool.in_order(work, delays)) == delays


def test_work_runs_at_once_but_never_more_than_the_pool_holds(pool):
    lock, running, most = threading.Lock(), set(), []

    def work(i):
        with lock:
            running.add(i)
            most.append(len(running))
        time.sleep(0.03)
        with lock:
            running.discard(i)

    list(pool.in_order(work, range(16)))
    assert max(most) == 4


def test_items_are_not_read_far_ahead(pool):
    """Each item can be a decoded 4K frame."""
    release = threading.Event()
    read = []

    def items():
        for i in range(50):
            read.append(i)
            yield i

    consumer = threading.Thread(target=lambda: list(pool.in_order(lambda i: release.wait(5), items())))
    consumer.start()
    time.sleep(0.3)
    assert len(read) <= 4 + 2
    release.set()
    consumer.join(5)
    assert len(read) == 50


def test_a_failure_is_raised_and_the_rest_is_dropped(pool):
    done = []

    def work(i):
        if i == 0:
            raise ValueError("broken")
        time.sleep(0.02)
        done.append(i)

    with pytest.raises(ValueError, match="broken"):
        list(pool.in_order(work, range(100)))
    assert len(done) < 20


@pytest.fixture
def library(categorize, tmp_path, monkeypatch):
    """An empty library. Each photo named N.png in it shows one face, whose
    embedding is faces[N], and takes delays[N] seconds to look at."""
    from types import SimpleNamespace

    from PIL import Image

    from analyzer import identities
    from analyzer.faces import Face
    from database import db

    media = tmp_path / "media"
    media.mkdir()
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "metadata.db"))
    monkeypatch.setattr(db, "PERMANENT_MEDIA_DIR", str(media))
    monkeypatch.setattr(categorize, "PERMANENT_MEDIA_DIR", str(media))
    monkeypatch.setattr(categorize, "save_identity", lambda *a, **k: None)
    monkeypatch.setattr(categorize, "detect_objects", lambda image: {})
    monkeypatch.setattr(categorize.ocr_extractor, "classify", lambda image: [])
    pool = WorkerPool(4)
    monkeypatch.setattr(categorize, "pool", pool)
    db.init_db()

    library = SimpleNamespace(faces={}, delays={}, media=media, db=db)

    def extract_faces(image, min_size=0):
        number = int(image[0, 0, 0])
        time.sleep(library.delays.get(number, 0))
        face = Face(box=np.array([10, 10, 60, 60]), score=0.9, row=None)
        return [(image[10:60, 10:60], np.array(library.faces[number], np.float32), face)]

    def add(number):
        path = media / f"{number}.png"
        pixels = np.random.default_rng(0).integers(0, 255, (80, 80, 3), dtype=np.uint8)
        pixels[0, 0] = number
        Image.fromarray(pixels).save(path)
        return str(path)

    def empty():
        monkeypatch.setattr(categorize, "identity_registry", identities.IdentityRegistry())
        monkeypatch.setattr(categorize, "taken_person_indices", set())
        for name in [p.name for p in media.iterdir()]:
            db.delete_metadata(name)

    monkeypatch.setattr(categorize, "extract_faces", extract_faces)
    library.add, library.empty = add, empty
    empty()
    yield library
    pool.shutdown()


@pytest.mark.slow
def test_people_are_named_as_if_photos_were_analyzed_in_turn(categorize, library):
    """Which face is seen first decides who becomes "Person 1", and what later
    faces are compared with."""
    # 1 matches 0 and 2 matches 1, but 2 does not match 0.
    library.faces = {0: [1, 0, 0], 1: [0.6, 0.8, 0], 2: [0, 1, 0], 3: [0, 0, 1], 4: [0, 0.3, 0.95]}
    library.delays = {0: 0.3, 1: 0.1, 3: 0.2}
    paths = [library.add(number) for number in library.faces]

    def labels(results):
        return [[face["label"] for face in result["faces"]] for result in results]

    in_turn = labels(categorize.process_file(path) for path in paths)
    library.empty()
    done = list(categorize.process_files(paths))

    assert [path for path, _, _ in done] == paths
    assert [error for _, _, error in done] == [None] * 5
    assert labels(result for _, result, _ in done) == in_turn
    assert in_turn == [["Person 1"], ["Person 1"], ["Person 2"], ["Person 3"], ["Person 3"]]


@pytest.mark.slow
def test_photos_are_looked_at_at_the_same_time(categorize, library):
    library.faces = {number: [1, 0, 0] for number in range(4)}
    everyone = threading.Barrier(4)
    look = categorize.extract_faces
    categorize.extract_faces = lambda *args: (everyone.wait(10), look(*args))[1]
    try:
        done = list(categorize.process_files([library.add(number) for number in range(4)]))
    finally:
        categorize.extract_faces = look
    assert [error for _, _, error in done] == [None] * 4


@pytest.mark.slow
def test_one_broken_photo_does_not_stop_the_others(categorize, library):
    library.faces = {0: [1, 0, 0], 2: [1, 0, 0]}  # looking up 1 raises
    done = list(categorize.process_files([library.add(number) for number in range(3)]))
    assert [bool(result) for _, result, _ in done] == [True, False, True]
    assert isinstance(done[1][2], KeyError)


@pytest.mark.slow
def test_a_file_picked_up_twice_is_saved_once(categorize, library):
    """An upload is moved into the library before it is analyzed, so a scan can
    come across it too."""
    library.faces, library.delays = {0: [1, 0, 0]}, {0: 0.2}
    path = library.add(0)
    done = list(categorize.process_files([path, path]))
    assert [bool(result) for _, result, _ in done] == [True, False]


@pytest.mark.slow
def test_stopping_a_scan_drops_what_has_not_started(categorize, library):
    library.faces = {number: [1, 0, 0] for number in range(30)}
    library.delays = {number: 0.1 for number in range(30)}
    looked = []
    look = categorize.look_at_file
    categorize.look_at_file = lambda path: (looked.append(path), look(path))[1]
    try:
        results = categorize.process_files([library.add(number) for number in range(30)])
        next(results)
        results.close()
        time.sleep(0.5)
    finally:
        categorize.look_at_file = look
    assert len(looked) <= 9


@pytest.mark.slow
def test_huge_photos_are_looked_at_one_at_a_time(categorize, library, monkeypatch):
    """Each can need several gigabytes."""
    monkeypatch.setattr(categorize, "HUGE_PHOTO_PIXELS", 1000)
    library.faces = {number: [1, 0, 0] for number in range(4)}
    lock, running, most = threading.Lock(), [], []
    look = categorize.extract_faces

    def counted(*args):
        with lock:
            running.append(1)
            most.append(len(running))
        time.sleep(0.05)
        found = look(*args)
        with lock:
            running.pop()
        return found

    monkeypatch.setattr(categorize, "extract_faces", counted)
    list(categorize.process_files([library.add(number) for number in range(4)]))
    assert max(most) == 1 and len(most) == 4


@pytest.mark.slow
def test_the_detector_never_runs_twice_at_once(categorize, monkeypatch):
    """Ultralytics keeps the photo it is working on inside the model."""
    lock, running, most = threading.Lock(), [], []

    def model(image, **options):
        with lock:
            running.append(1)
            most.append(len(running))
        time.sleep(0.03)
        with lock:
            running.pop()
        return []

    monkeypatch.setattr(categorize, "get_yolo", lambda: (model, {}))
    threads = [threading.Thread(target=categorize.detect_objects, args=(None,)) for _ in range(4)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert max(most) == 1 and len(most) == 4


def test_tag_thresholds_are_never_seen_half_loaded(tmp_path, monkeypatch):
    """Another thread asking meanwhile would get the wrong threshold."""
    from utils import tag_policy

    path = tmp_path / "thresholds.json"
    path.write_text('{"wheel": 0.9, "tire": 0.8}')
    monkeypatch.setattr(tag_policy, "OVERRIDES_PATH", str(path))
    monkeypatch.setattr(tag_policy, "_overrides", None)
    seen = []
    monkeypatch.setattr(tag_policy, "_valid_override", lambda value: seen.append(tag_policy._overrides) or True)
    assert tag_policy.display_threshold("wheel") == 0.9
    assert seen == [None, None]


@pytest.mark.parametrize("chosen, expected", [(None, "0"), ("50", "50")])
def test_idle_model_threads_sleep_instead_of_spinning(chosen, expected):
    """Set before torch is loaded, which reads it only once."""
    env = {key: value for key, value in os.environ.items() if key != "KMP_BLOCKTIME"}
    if chosen is not None:
        env["KMP_BLOCKTIME"] = chosen
    code = "import sys, os, analyzer; print(os.environ.get('KMP_BLOCKTIME'), 'torch' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    assert out.stdout.split() == [expected, "False"]
