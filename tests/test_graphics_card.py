"""The models run on an NVIDIA card when there is a usable one, and on the
processor otherwise, with the same tags either way."""
import json
import weakref

import numpy as np
import pytest
import torch

from analyzer import graphics_card


@pytest.fixture(autouse=True)
def undecided(monkeypatch):
    """As at startup, before anything asked for the card. Models that other
    tests share must not lose the card when it "fails" here."""
    monkeypatch.setattr(graphics_card, "_placed", weakref.WeakSet())
    monkeypatch.setattr(graphics_card, "_name", None)
    monkeypatch.setattr(graphics_card, "_problem", None)
    monkeypatch.setattr(graphics_card, "settings", {"USE_GPU": True})


@pytest.fixture
def pc(monkeypatch):
    """A PC with a working card and the GPU version of torch. The "card" is
    really the processor."""
    monkeypatch.setattr(torch.version, "cuda", "12.6")
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "get_device_name", lambda index: "Test Card")
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: None)
    monkeypatch.setattr(graphics_card, "CARD", "cpu")


def test_a_working_card_is_used(pc, capsys):
    assert graphics_card.in_use()
    assert graphics_card.status() == "In use: Test Card."
    assert graphics_card.in_use() and capsys.readouterr().out.count("Test Card") == 1


def test_the_card_can_be_turned_off(pc, monkeypatch):
    monkeypatch.setattr(graphics_card, "settings", {"USE_GPU": False})
    assert not graphics_card.in_use()
    assert "turned off" in graphics_card.status()


def test_the_processor_version_of_torch_has_no_card(pc, monkeypatch):
    monkeypatch.setattr(torch.version, "cuda", None)
    assert not graphics_card.in_use()
    assert "without graphics card support" in graphics_card.status()


def test_a_pc_without_a_card_uses_the_processor(pc, monkeypatch):
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    assert not graphics_card.in_use()
    assert "no NVIDIA card" in graphics_card.status()


def test_a_card_that_cannot_calculate_is_not_used(pc, monkeypatch):
    """torch reports a card as available even when it is too new or too old for it."""
    def fail():
        raise RuntimeError("no kernel image is available for execution on the device\nmore")

    monkeypatch.setattr(graphics_card, "_try_out", fail)
    assert not graphics_card.in_use()
    assert "Test Card" in graphics_card.status() and "no kernel image" in graphics_card.status()
    assert "more" not in graphics_card.status()


def test_the_status_says_when_it_is_not_known_yet():
    assert "models have loaded" in graphics_card.status()


def fails_on_card(*args):
    raise torch.cuda.OutOfMemoryError("CUDA out of memory. Tried to allocate 2.00 MiB. GPU 0 has")


def loses_the_card(*args):
    raise RuntimeError("CUDA error: device lost\nmore")


def test_a_failure_on_the_card_is_redone_on_the_processor_for_good(pc, capsys):
    tried = []
    assert graphics_card.run(lambda: tried.append("card") or fails_on_card(), lambda: "tags") == "tags"
    assert graphics_card.run(lambda: tried.append("card"), lambda: "more tags") == "more tags"
    assert tried == ["card"]
    assert not graphics_card.in_use()
    assert graphics_card.status() == ("Not in use: its memory was full. SortaPix tries it again after a restart.")
    assert "its memory was full" in capsys.readouterr().out


def test_any_other_failure_is_named(pc):
    graphics_card.run(loses_the_card, lambda: "tags")
    assert "it stopped working (CUDA error: device lost)." in graphics_card.status()


def test_a_photo_that_fails_everywhere_is_not_blamed_on_the_card(pc):
    def broken():
        raise RuntimeError("bad photo")

    with pytest.raises(RuntimeError, match="bad photo"):
        graphics_card.run(broken, broken)
    assert graphics_card.in_use()


def test_a_model_without_a_card_is_left_alone(pc, monkeypatch):
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    model = torch.nn.Linear(2, 1)
    assert graphics_card.place(model) is model


def test_a_placed_model_gives_the_same_answer_on_card_and_processor(pc, monkeypatch):
    model = torch.nn.Linear(2, 1)
    placed = graphics_card.place(model)
    batch = torch.ones(1, 2)
    assert placed is not model
    with torch.no_grad():
        assert torch.equal(placed(batch), model(batch))
        placed._on_card.forward = fails_on_card
        assert torch.equal(placed(batch), model(batch))
    assert not graphics_card.in_use()


def test_a_card_that_failed_gets_its_memory_back(pc, monkeypatch):
    """Something else, such as a game, needed it."""
    first, second = graphics_card.place(torch.nn.Linear(2, 1)), graphics_card.place(torch.nn.Linear(2, 1))
    first._on_card.forward = fails_on_card
    on_card = [weakref.ref(first._on_card), weakref.ref(second._on_card)]
    freed = []
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: freed.extend(model() is None for model in on_card))
    first(torch.ones(1, 2))
    assert freed == [True, True], "something still held a model when its memory was handed back"
    second(torch.ones(1, 2))


def test_a_model_that_does_not_fit_on_the_card_stays_on_the_processor(pc, monkeypatch):
    monkeypatch.setattr(graphics_card.copy, "deepcopy", fails_on_card)
    model = torch.nn.Linear(2, 1)
    assert graphics_card.place(model) is model
    assert not graphics_card.in_use()


@pytest.mark.slow
@pytest.mark.parametrize("card", [True, False])
def test_the_detector_is_told_where_to_run(pc, monkeypatch, card):
    """Left to itself, Ultralytics uses any card it sees, even one turned off."""
    import analyzer.categorize as categorize

    monkeypatch.setattr(torch.cuda, "is_available", lambda: card)
    used = []

    class FakeYolo:
        names = {0: "Cat"}

        def __init__(self, weights):
            pass

        def __call__(self, image, **options):
            used.append(options["device"])
            return []

    import ultralytics
    monkeypatch.setattr(ultralytics, "YOLO", FakeYolo)
    monkeypatch.setattr(categorize, "download_if_missing", lambda *args: "weights")
    monkeypatch.setattr(categorize.json, "load", lambda f: {"Cat": "cat"})
    monkeypatch.setattr(graphics_card, "CARD", "the card")
    monkeypatch.setattr(graphics_card, "_try_out", lambda: None)
    model, _ = categorize._load_yolo()
    model(np.zeros((8, 8, 3), np.uint8), verbose=False)
    assert used == ["the card" if card else "cpu"]


@pytest.mark.slow
def test_the_settings_page_shows_and_changes_the_card(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import backend.api as api
    import config

    file = tmp_path / "config.json"
    monkeypatch.setattr(config, "CONFIG_FILE", str(file))
    client = TestClient(api.app)
    form = {"upload_dir": "u", "media_dir": "m", "thumb_dir": "t", "scan_dir": "s"}
    before = dict(config.settings)
    try:
        client.post("/settings", data={**form, "use_gpu": "no"}, follow_redirects=False)
        assert json.loads(file.read_text())["USE_GPU"] is False
        client.post("/settings", data=form, follow_redirects=False)
        assert json.loads(file.read_text())["USE_GPU"] is False, "a form without it changed it"
        assert '<option value="no" selected>' in client.get("/settings").text
        client.post("/settings", data={**form, "use_gpu": "yes"}, follow_redirects=False)
        assert json.loads(file.read_text())["USE_GPU"] is True
        monkeypatch.setattr(graphics_card, "status", lambda: "In use: Test Card.")
        assert "In use: Test Card." in client.get("/settings").text
    finally:
        config.settings.clear()
        config.settings.update(before)


@pytest.mark.slow
def test_a_real_card_finds_the_same_tags(categorize, sample_images, monkeypatch):
    if not torch.cuda.is_available():
        pytest.skip("needs an NVIDIA card and the GPU version of torch")
    monkeypatch.undo()
    assert graphics_card.in_use()
    image = next(iter(sample_images.values()))
    tower = categorize.get_tagger()["image_model"]

    def look():
        return (categorize.detect_objects(image), categorize.embeddings.embed_image(image, tower),
                categorize.get_scene()[0](torch.ones(1, 3, 224, 224)).detach().numpy())

    on_card = look()
    assert graphics_card.in_use(), graphics_card.status()
    monkeypatch.setattr(graphics_card, "_problem", "turned off by this test")
    on_processor = look()

    assert on_card[0].keys() == on_processor[0].keys()
    assert all(abs(on_card[0][tag] - on_processor[0][tag]) < 0.01 for tag in on_card[0])
    assert float(on_card[1] @ on_processor[1]) > 0.9999
    assert np.abs(on_card[2] - on_processor[2]).max() < 0.01
