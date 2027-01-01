"""SigLIP 2 embeddings: setting handling (fast) and real ranking (slow)."""
import os
import numpy as np
import pytest

from analyzer import embeddings


@pytest.fixture
def setting(monkeypatch):
    """Set EMBEDDING_SEARCH for one test without touching data/config.json."""
    fake = {}
    monkeypatch.setattr(embeddings, "settings", fake)

    def apply(value):
        if value is None:
            fake.pop("EMBEDDING_SEARCH", None)
        else:
            fake["EMBEDDING_SEARCH"] = value
    return apply


def test_default_is_standard(setting):
    setting(None)
    assert embeddings.current_setting() == "standard"
    assert embeddings.current_model_name() == "siglip2-b16-384"


def test_off_means_no_model(setting):
    setting("off")
    assert embeddings.current_setting() == "off"
    assert embeddings.current_model_name() is None


def test_unknown_value_is_off_not_a_crash(setting, capsys):
    setting("gigantic")
    assert embeddings.current_setting() == "off"
    assert "Unknown EMBEDDING_SEARCH" in capsys.readouterr().out


def test_value_is_case_and_space_insensitive(setting):
    setting("  Large ")
    assert embeddings.current_model_name() == "siglip2-so400m16-384"


def test_active_setting_reports_the_loaded_model_not_the_live_setting(setting, monkeypatch):
    """A live Settings change must not relabel vectors from the still-loaded model."""
    setting("large")
    monkeypatch.setattr(embeddings, "_active_value", "light")
    assert embeddings.active_setting() == "light"
    assert embeddings.active_model_name() == "siglip2-b16-224"
    assert embeddings.current_setting() == "large"
    assert embeddings.current_model_name() == "siglip2-so400m16-384"


@pytest.fixture
def slow_text_loader(setting, monkeypatch):
    """A text tower load that finishes only when the test says so."""
    import threading

    setting("standard")
    monkeypatch.setattr(embeddings, "_active_value", None)
    monkeypatch.setattr(embeddings, "_text", None)
    monkeypatch.setattr(embeddings, "_text_error", None)
    monkeypatch.setattr(embeddings, "_text_thread", None)
    state = {"release": threading.Event(), "calls": 0, "fail": None}

    def load(value):
        state["calls"] += 1
        state["release"].wait(10)
        if state["fail"]:
            raise state["fail"]
        return {"name": MODEL_NAMES[value], "scale": 1.0, "bias": 0.0}

    monkeypatch.setattr(embeddings, "_load_text_model", load)
    yield state
    state["release"].set()
    thread = embeddings._text_thread
    if thread is not None:
        thread.join(10)


MODEL_NAMES = {value: spec[2] for value, spec in embeddings.MODEL_SPECS.items()}


def test_text_tower_loads_in_the_background_without_blocking(slow_text_loader):
    import threading

    assert embeddings.text_model() is None
    assert embeddings.text_model_loading()
    # Concurrent callers during the load neither block nor start a second load.
    results = []
    callers = [threading.Thread(target=lambda: results.append(embeddings.text_model())) for _ in range(4)]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join(2)
    assert results == [None] * 4
    assert embeddings.embed_text("a dog") is None
    # It ends by itself after 10 seconds, so nobody waited for it.
    assert embeddings.text_model_loading()

    slow_text_loader["release"].set()
    embeddings._text_thread.join(10)
    assert slow_text_loader["calls"] == 1
    assert not embeddings.text_model_loading()
    assert embeddings.text_model()["name"] == "siglip2-b16-384"


def test_a_search_does_not_wait_for_torch_while_the_text_tower_loads(slow_text_loader, monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "torch", None)  # importing it fails
    assert embeddings.embed_text("a dog") is None


def test_text_tower_failure_is_remembered(slow_text_loader):
    slow_text_loader["fail"] = RuntimeError("no download")
    slow_text_loader["release"].set()
    embeddings.start_text_model()
    embeddings._text_thread.join(10)
    assert embeddings.text_model() is None
    assert str(embeddings.text_model_error()) == "no download"
    assert not embeddings.text_model_loading()
    assert slow_text_loader["calls"] == 1  # not retried on every search


def test_text_tower_does_not_load_when_off(slow_text_loader, setting):
    setting("off")
    assert embeddings.text_model() is None
    assert not embeddings.text_model_loading()
    assert slow_text_loader["calls"] == 0


def test_wait_blocks_until_loaded_for_scripts(slow_text_loader):
    slow_text_loader["release"].set()
    assert embeddings.text_model(wait=True)["name"] == "siglip2-b16-384"


def test_every_spec_names_a_real_open_clip_checkpoint():
    import open_clip

    available = set(open_clip.list_pretrained())
    for setting_value, (name, pretrained, stored) in embeddings.MODEL_SPECS.items():
        assert (name, pretrained) in available, setting_value
        assert stored.startswith("siglip2-")


# Photos in the local sample folder, keyed by what each one shows.
SAMPLES = {key: f"{key}.jpg" for key in ("desk", "car", "tractor", "santa")}


@pytest.mark.slow
def test_real_model_ranks_the_right_photo_first(setting, monkeypatch, sample_photo):
    """English and French queries both find the right photo among samples."""
    import cv2

    paths = {key: sample_photo(name) for key, name in SAMPLES.items()}
    # The loads below set module state; monkeypatch restores it afterwards so
    # later tests see active_setting() follow their own fake setting again.
    monkeypatch.setattr(embeddings, "_active_value", None)
    monkeypatch.setattr(embeddings, "_text", None)
    monkeypatch.setattr(embeddings, "_text_error", None)
    monkeypatch.setattr(embeddings, "_text_thread", None)
    setting("standard")
    loaded_image = embeddings._load_image_model()
    assert embeddings.text_model(wait=True) is not None
    vectors = {key: embeddings.embed_image(cv2.imread(path), loaded_image) for key, path in paths.items()}
    for vector in vectors.values():
        assert vector.shape == (768,)
        assert np.linalg.norm(vector) == pytest.approx(1.0, abs=1e-3)

    keys = list(vectors)
    matrix = np.stack([vectors[k] for k in keys])
    for query, expected in [
        ("a photo of a desk with computer monitors.", "desk"),
        ("a photo of an old rusty tractor.", "tractor"),
        ("un vieux tracteur rouille", "tractor"),
        ("a photo of santa claus.", "santa"),
    ]:
        scores = matrix @ embeddings.embed_text(query)
        assert keys[int(np.argmax(scores))] == expected, query
    probs = embeddings.probabilities(np.array([1.0, 0.0]))
    assert probs[0] > probs[1]


def test_config_defaults_to_standard(tmp_path, monkeypatch):
    import config

    monkeypatch.setattr(config, "CONFIG_FILE", str(tmp_path / "missing.json"))
    assert config.load_settings()["EMBEDDING_SEARCH"] == "standard"


@pytest.mark.slow
def test_settings_form_saves_a_valid_choice_and_ignores_junk(monkeypatch):
    from fastapi.testclient import TestClient
    from analyzer.registry import models

    def refuse(name, timeout=None):
        raise TimeoutError(f"{name} deliberately withheld")

    monkeypatch.setattr(models, "get", refuse)
    import backend.api as api

    saved = []
    monkeypatch.setattr(api, "save_settings", lambda new: saved.append(new))
    monkeypatch.setattr(api, "settings", {"EMBEDDING_SEARCH": "standard"})
    client = TestClient(api.app)
    form = {"tesseract_path": ""}

    client.post("/settings", data={**form, "embedding_search": "light"}, follow_redirects=False)
    assert saved[-1]["EMBEDDING_SEARCH"] == "light"

    client.post("/settings", data={**form, "embedding_search": "enormous"}, follow_redirects=False)
    assert saved[-1]["EMBEDDING_SEARCH"] == "standard"  # unchanged, not saved as junk


@pytest.mark.slow
def test_tower_only_build_matches_the_full_checkpoint(sample_photo):
    """Building one tower from its own tensors gives the same embeddings as
    building the whole checkpoint, for the image and the text tower."""
    import open_clip
    import torch
    from PIL import Image

    name, pretrained, _ = embeddings.MODEL_SPECS["standard"]
    full, _, full_preprocess = open_clip.create_model_and_transforms(name, pretrained=pretrained)
    full.eval()
    tokenizer = open_clip.get_tokenizer(name)
    image = Image.open(sample_photo(SAMPLES["desk"])).convert("RGB")
    query = tokenizer(["a photo of a desk with computer monitors."])
    with torch.no_grad():
        full_image = full.encode_image(full_preprocess(image).unsqueeze(0), normalize=True)[0]
        full_text = full.encode_text(query, normalize=True)[0]
    full_scale, full_bias = float(full.logit_scale.detach()), float(full.logit_bias.detach())
    del full

    image_tower, preprocess = embeddings._build("standard", keep="image")
    assert image_tower.text is None
    assert not any(p.is_meta for p in image_tower.parameters())
    with torch.no_grad():
        tower_image = image_tower.encode_image(preprocess(image).unsqueeze(0), normalize=True)[0]
    del image_tower
    text_tower, _ = embeddings._build("standard", keep="text")
    assert text_tower.visual is None
    assert not any(p.is_meta for p in text_tower.parameters())
    with torch.no_grad():
        tower_text = text_tower.encode_text(query, normalize=True)[0]

    assert float(tower_image @ full_image) >= 0.999
    assert float(tower_text @ full_text) >= 0.999
    assert float(text_tower.logit_scale.detach()) == pytest.approx(full_scale)
    assert float(text_tower.logit_bias.detach()) == pytest.approx(full_bias)


def test_a_live_change_from_off_waits_for_a_restart(setting, monkeypatch):
    """Started with search off, switching to a size in Settings must not load
    the text tower for an index that will not be built until a restart."""
    monkeypatch.setattr(embeddings, "_active_value", None)
    setting("off")
    assert embeddings._load_image_model() is None
    setting("standard")
    assert embeddings.active_setting() == "off"
    assert embeddings.active_model_name() is None


def test_the_size_is_fixed_as_soon_as_the_image_load_starts(setting, monkeypatch):
    """A Settings change during the image load must not pick a different text tower."""
    monkeypatch.setattr(embeddings, "_active_value", None)
    setting("light")
    seen = {}

    def build(value, keep):
        setting("large")  # the user changes the size mid-load
        seen["active"] = embeddings.active_setting()
        return object(), object()

    monkeypatch.setattr(embeddings, "_build", build)
    monkeypatch.setattr(embeddings.graphics_card, "place", lambda model: model)
    embeddings._load_image_model()
    assert seen["active"] == "light"
    assert embeddings.active_setting() == "light"


@pytest.mark.slow
@pytest.mark.parametrize("stored, selected", [(" Standard ", "standard"), ("LARGE", "large"), ("off", "off")])
def test_settings_page_selects_the_normalized_size(monkeypatch, stored, selected):
    """A hand-edited "Standard" must not show as Off, or saving any other
    setting would switch search off and delete the index at the next start."""
    import re

    from fastapi.testclient import TestClient
    from analyzer.registry import models

    def refuse(name, timeout=None):
        raise TimeoutError(f"{name} deliberately withheld")

    monkeypatch.setattr(models, "get", refuse)
    import backend.api as api

    fake = {"EMBEDDING_SEARCH": stored}
    monkeypatch.setattr(api, "settings", fake)
    monkeypatch.setattr(embeddings, "settings", fake)
    page = TestClient(api.app).get("/settings").text
    page = page[page.index('id="embedding_search"'):page.index('id="use_gpu"')]
    chosen = re.findall(r'<option value="(\w+)"\s+selected', page)
    assert chosen == [selected]
    assert "Large (slowest, needs 7 GB or more of RAM)" in page
    assert "Off removes what was prepared" in page


class FakeRegistry:
    """The model registry as the preload sees it: loading, ready, or failed."""

    def __init__(self):
        self.ready = False
        self.value = None
        self.error = None

    def is_ready(self, name):
        return self.ready and self.error is None

    def get(self, name, timeout=None):
        return self.value

    def failure(self, name):
        return self.error


@pytest.fixture
def preload(monkeypatch):
    """Run preload_text_model on a thread against a fake registry."""
    import threading

    registry = FakeRegistry()
    started = []
    monkeypatch.setattr(embeddings, "model_registry", registry)
    monkeypatch.setattr(embeddings, "start_text_model", lambda: started.append(True))
    monkeypatch.setattr(embeddings, "PRELOAD_POLL_SEC", 0.01)
    stop = threading.Event()
    thread = threading.Thread(target=embeddings.preload_text_model, args=(stop,), daemon=True)
    yield {"registry": registry, "started": started, "stop": stop, "thread": thread}
    stop.set()
    thread.join(5)


def test_text_tower_preloads_once_the_image_tower_is_ready(preload):
    import time

    preload["thread"].start()
    time.sleep(0.1)
    assert preload["started"] == []          # not while the image tower loads
    preload["registry"].value = {"name": "siglip2-b16-384"}
    preload["registry"].ready = True
    preload["thread"].join(5)
    assert not preload["thread"].is_alive()
    assert preload["started"] == [True]


def test_no_preload_when_search_is_off(preload):
    preload["registry"].ready = True         # the loader returned None: off
    preload["thread"].start()
    preload["thread"].join(5)
    assert not preload["thread"].is_alive()
    assert preload["started"] == []


def test_no_preload_when_the_image_tower_failed(preload):
    preload["registry"].error = RuntimeError("weights missing")
    preload["thread"].start()
    preload["thread"].join(5)
    assert not preload["thread"].is_alive()
    assert preload["started"] == []


def test_preload_gives_up_at_shutdown(preload):
    preload["thread"].start()
    preload["stop"].set()
    preload["thread"].join(5)
    assert not preload["thread"].is_alive()
    preload["registry"].value = {"name": "siglip2-b16-384"}
    preload["registry"].ready = True
    assert preload["started"] == []


def test_tokenizer_comes_from_the_cache_when_it_is_there(monkeypatch, tmp_path):
    """Offline after the first download: a cached tokenizer is loaded from its
    folder, which never asks the Hub for anything."""
    import open_clip

    (tmp_path / "tokenizer.json").write_text("{}")
    made = {}

    class FakeHFTokenizer:
        def __init__(self, source, **kwargs):
            made.update(source=source, **kwargs)

    monkeypatch.setattr(embeddings, "_cached_tokenizer_file",
                        lambda repo, filename: str(tmp_path / filename))
    monkeypatch.setattr(open_clip.tokenizer, "HFTokenizer", FakeHFTokenizer)
    monkeypatch.setattr(open_clip, "get_tokenizer", lambda name: pytest.fail("went to the Hub"))
    embeddings._tokenizer("ViT-B-16-SigLIP2-384")
    assert made["source"] == str(tmp_path)
    assert made["context_length"] == 64
    assert made["clean"] == "canonicalize"


def test_tokenizer_downloads_on_the_first_run(monkeypatch):
    import open_clip

    monkeypatch.setattr(embeddings, "_cached_tokenizer_file", lambda repo, filename: None)
    monkeypatch.setattr(open_clip, "get_tokenizer", lambda name: ("downloaded", name))
    assert embeddings._tokenizer("ViT-B-16-SigLIP2-384") == ("downloaded", "ViT-B-16-SigLIP2-384")


@pytest.mark.slow
def test_text_tower_loads_offline_from_the_cache(monkeypatch):
    """HF_HUB_OFFLINE=1 after the first download must still load the text tower.

    Run in a child process: huggingface_hub reads HF_HUB_OFFLINE once, at
    import, so setting it in this already-importing process would test nothing.
    """
    import os
    import subprocess
    import sys

    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    script = (
        "from analyzer import embeddings\n"
        "loaded = embeddings._load_text_model('standard')\n"
        "vector = embeddings.embed_text('a photo of a dog.', loaded)\n"
        "print('shape', vector.shape)\n"
    )
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    result = subprocess.run([sys.executable, "-c", script], cwd=root, capture_output=True,
                            text=True, timeout=300)
    assert result.returncode == 0, result.stderr[-3000:]
    assert "shape (768,)" in result.stdout


@pytest.fixture
def linked_cache(tmp_path, monkeypatch):
    """A Hugging Face cache laid out as the Hub library does: the snapshot file
    is a link to a blob. Links need Developer Mode on Windows, so the link layer
    is simulated: the snapshot file is a plain file that os reports as a link
    until something replaces it. Returns (cache root, link, blob)."""
    repo = tmp_path / "models--timm--Some-Model"
    blob = repo / "blobs" / "abc123"
    link = repo / "snapshots" / "rev" / "open_clip_model.safetensors"
    blob.parent.mkdir(parents=True)
    link.parent.mkdir(parents=True)
    blob.write_bytes(b"weights")
    link.write_bytes(b"")  # what a followed-but-unreadable link looks like
    links = {os.fspath(link)}
    target = os.path.join("..", "..", "blobs", "abc123")
    real_replace = os.replace

    def replace(src, dst, *args, **kwargs):
        links.discard(os.fspath(dst))
        return real_replace(src, dst, *args, **kwargs)
    monkeypatch.setattr(os.path, "islink", lambda path: os.fspath(path) in links)
    monkeypatch.setattr(os, "readlink", lambda path: target)
    monkeypatch.setattr(os, "replace", replace)
    return tmp_path, link, blob, links


def test_cache_links_become_real_files(linked_cache):
    """Windows can refuse to follow a link in the cache ("untrusted mount
    point", which Python reports as Errno 22) even though the download is
    whole. The snapshot file must be a plain file that holds the same bytes."""
    root, link, blob, links = linked_cache
    assert embeddings.repair_cache_links("timm/Some-Model", root) == 1
    assert not links
    assert link.read_bytes() == b"weights"
    assert blob.read_bytes() == b"weights"  # the blob stays for the library
    assert embeddings.repair_cache_links("timm/Some-Model", root) == 0


def test_a_link_that_points_nowhere_is_left_alone(linked_cache):
    root, link, blob, links = linked_cache
    blob.unlink()
    assert embeddings.repair_cache_links("timm/Some-Model", root) == 0
    assert links


def test_repair_copes_when_hard_links_are_not_possible(linked_cache, monkeypatch):
    root, link, _, links = linked_cache

    def refuse(*args, **kwargs):
        raise OSError("no hard links here")
    monkeypatch.setattr(os, "link", refuse)
    assert embeddings.repair_cache_links("timm/Some-Model", root) == 1
    assert not links and link.read_bytes() == b"weights"


def test_models_of_other_programs_in_a_shared_cache_are_left_alone(linked_cache):
    root, _link, _blob, links = linked_cache
    assert embeddings.repair_cache_links("timm/Another-Model", root) == 0
    assert links
