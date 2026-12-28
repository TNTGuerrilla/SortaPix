"""What the Photos page says about a scan and the download of the models."""
import asyncio
import threading

import pytest

import backend.scanner as scanner
from analyzer.registry import models
from backend import progress
from database import folders
from test_scanner_gate import _install_fake_app
from utils import download


@pytest.fixture(autouse=True)
def nothing_yet(monkeypatch):
    monkeypatch.setattr(download, "_files", {})
    monkeypatch.setattr(models, "analysis_failure", lambda: None)
    monkeypatch.setattr(models, "analysis_loading", lambda: [])


@pytest.fixture
def photos_to_add(tmp_path):
    folders.add(tmp_path)
    for name in "abc":
        (tmp_path / f"{name}.jpg").write_bytes(name.encode())


NOTHING = {"failed": None, "loading": False, "download": None, "scan": None,
           "library": {"photos": 0, "videos": 0, "size": 0}}


def count():
    """(whether it still counts, how many are done, of how many)"""
    now = progress.now()
    assert now["library"] is None, "nobody needs that during a scan"
    return tuple(now["scan"][name] for name in ("counting", "done", "total"))


def test_there_is_nothing_to_say_when_nothing_happens():
    assert progress.now() == NOTHING


def test_a_scan_counts_the_files_it_has_looked_at(photos_to_add, monkeypatch):
    seen = []

    def process_files(paths):
        for path in paths:
            seen.append(count())
            yield path, {}, ValueError("broken") if len(seen) == 2 else None

    _install_fake_app(monkeypatch, [])
    monkeypatch.setattr(scanner, "_analyze_files", process_files)
    monkeypatch.setattr(scanner, "survey", lambda *args, real=scanner.survey: seen.append(count()) or real(*args))
    asyncio.run(scanner.scan_unprocessed())
    assert seen[0] == (True, 0, 0)
    assert [(done, total) for _counting, done, total in seen[1:]] == [(done, 3) for done in range(3)]
    assert progress.now() == NOTHING


def test_a_scan_that_waits_for_the_models_says_how_much_there_is(photos_to_add, monkeypatch):
    _install_fake_app(monkeypatch, [])
    seen = []

    async def wait_for_models():
        seen.append(count()[1:])

    monkeypatch.setattr(scanner, "wait_for_models", wait_for_models)
    asyncio.run(scanner.scan_unprocessed())
    assert seen == [(0, 3)]


def test_a_scan_that_fails_is_over(photos_to_add, monkeypatch):
    async def fail(*folder):
        raise RuntimeError("no")

    monkeypatch.setattr(scanner, "_analyze", fail)
    asyncio.run(asyncio.wait_for(scanner.scan_unprocessed(), 5))
    assert progress.now() == NOTHING


def test_downloads_are_added_up_until_the_last_one_ends():
    download.report("a", 10, 100)
    download.report("b", 0, 900)
    assert progress.now()["download"] == {"done": 10, "total": 1000}
    download.report("a", 100, 100)
    download.ended("a")
    download.report("b", 450, 900)
    assert progress.now()["download"] == {"done": 550, "total": 1000}, "what is there already still counts"
    download.ended("b")
    assert progress.now()["download"] is None


def test_a_failed_download_does_not_count():
    download.report("a", 100, 100)
    download.ended("a")
    download.report("b", 10, 900)
    download.ended("b", failed=True)
    download.report("c", 0, 50)
    assert progress.now()["download"] == {"done": 100, "total": 150}


def test_a_scan_that_tidies_up_first_is_a_scan(photos_to_add, monkeypatch):
    seen = []
    _install_fake_app(monkeypatch, [])
    monkeypatch.setattr(scanner, "_tidy_trash", lambda: seen.append(count()))

    async def scan():
        await scanner.request_scan()

    asyncio.run(scan())
    assert seen == [(False, 0, 0)] and progress.now() == NOTHING


def test_a_download_is_followed(tmp_path, monkeypatch):
    content, seen = b"model" * 1000, []
    source = tmp_path / "source.bin"
    source.write_bytes(content)
    monkeypatch.setattr(download, "CHUNK_BYTES", 2000)
    monkeypatch.setattr(download, "report", lambda *args, real=download.report: real(*args) or seen.append(download.progress()))
    download.download_if_missing(source.as_uri(), tmp_path / "model.bin")
    assert seen == [{"done": done, "total": 5000} for done in (0, 2000, 4000, 5000)]
    assert download.progress() is None


def test_a_broken_download_is_over(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"model")
    with pytest.raises(ValueError):
        download.download_if_missing(source.as_uri(), tmp_path / "model.bin", sha256="0" * 64)
    assert download.progress() is None
    with pytest.raises(OSError):
        download.download_if_missing((tmp_path / "gone").as_uri(), tmp_path / "model.bin")
    assert download.progress() is None


def test_the_large_model_is_followed_too(monkeypatch):
    """huggingface_hub downloads it, and tells a progress bar about it."""
    import huggingface_hub
    import open_clip  # noqa: F401 - before the stand-in, as it keeps the function it finds

    from analyzer import embeddings

    asked, seen = [], []

    def hf_hub_download(repo, filename, tqdm_class):
        asked.append((repo, filename))
        with tqdm_class(total=1000, initial=100, unit="B", unit_scale=True, desc=filename, disable=True) as bar:
            for part in (300, 600.0):
                seen.append(download.progress())
                bar.update(part)
            seen.append(download.progress())

    monkeypatch.setattr(huggingface_hub, "hf_hub_download", hf_hub_download)
    monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache", lambda repo, filename: None)
    embeddings._download({"hf_hub": "timm/ViT-B-16-SigLIP2/"})
    assert asked == [("timm/ViT-B-16-SigLIP2", "open_clip_model.safetensors")]
    assert seen == [{"done": done, "total": 1000} for done in (100, 400, 1000)]
    assert download.progress() is None

    monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache", lambda repo, filename: "C:/cache/model")
    embeddings._download({"hf_hub": "timm/ViT-B-16-SigLIP2/"})
    assert len(asked) == 1, "it is there already"


def test_a_failed_download_of_the_large_model_is_left_to_open_clip(monkeypatch):
    import huggingface_hub
    import open_clip  # noqa: F401 - before the stand-in, as it keeps the function it finds

    from analyzer import embeddings

    def hf_hub_download(repo, filename, tqdm_class):
        with tqdm_class(total=1000, disable=True):
            raise ConnectionError("no internet")

    monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache", lambda repo, filename: None)
    monkeypatch.setattr(huggingface_hub, "hf_hub_download", hf_hub_download)
    embeddings._download({"hf_hub": "timm/ViT-B-16-SigLIP2/"})
    assert download.progress() is None


def test_downloads_at_the_same_time_are_not_mixed_up():
    def load(name):
        for done in range(200):
            download.report(name, done, 200)
        download.ended(name)

    threads = [threading.Thread(target=load, args=(str(number),)) for number in range(8)]
    download.report("last", 1, 2)
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert download.progress()["total"] == 8 * 200 + 2


def test_models_that_cannot_be_loaded_are_explained(photos_to_add, monkeypatch):
    monkeypatch.setattr(models, "analysis_failure", lambda: ("tagger", RuntimeError("no internet")))
    message = progress.now()["failed"]
    assert message.startswith("SortaPix cannot add photos yet") and "restart SortaPix once" in message and "no internet" in message


@pytest.mark.slow
def test_the_photos_page_asks_for_it(photo_library):
    from fastapi.testclient import TestClient

    import backend.api as api

    client = TestClient(api.app)
    page = client.get("/").text
    assert 'id="progress"' in page and "/static/progress.js" in page
    assert client.get("/api/progress").json() == NOTHING


@pytest.mark.slow
def test_an_empty_page_says_what_happens_next(photo_library):
    from fastapi.testclient import TestClient

    import backend.api as api

    client = TestClient(api.app)
    assert "Photos appear here" in client.get("/").text
    folders.remove(folders.listed()[0].id)
    assert "Choose the folders they are in" in client.get("/").text
