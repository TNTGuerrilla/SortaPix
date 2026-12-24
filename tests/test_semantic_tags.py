"""Tags that SigLIP 2 adds to what the object detector finds."""
import json
from pathlib import Path

import numpy as np
import pytest

from analyzer import embeddings, semantic_tags
from utils import tag_policy

SIZES = sorted(name for _, _, name in embeddings.MODEL_SPECS.values())


def table(line=0.0):
    """Four tags, each matching one direction, that all fit photos equally."""
    return {"tags": ["cat", "tractor", "table", "moon"], "text": np.eye(4, dtype=np.float32),
            "mean": np.zeros(4), "std": np.ones(4), "scale": 1.0, "line": line}


def shown(tags):
    return {tag for tag, score in tags.items() if tag_policy.is_displayed(tag, score, "ai")}


def test_the_two_best_tags_are_suggested():
    assert set(semantic_tags.suggest(table(), [[0.1, 0.9, 0.5, 0.0]])) == {"tractor", "table"}


def test_a_weak_tag_is_kept_for_search_but_not_shown():
    tags = semantic_tags.suggest(table(line=1.0), [[0.0, 0.9, 0.5, 0.0]])
    assert shown(tags) == {"tractor"}
    assert tag_policy.STORE_FLOOR <= tags["table"] < 0.5


def test_a_tag_that_fits_every_photo_has_to_fit_better_than_usual():
    common = {**table(), "mean": np.array([0.0, 0.0, 0.8, 0.0]), "std": np.full(4, 0.1)}
    assert next(iter(semantic_tags.suggest(common, [[0.3, 0.0, 0.8, 0.2]]))) == "cat"


def test_a_video_is_judged_as_a_whole():
    """One odd frame must not add a tag that the rest does not support."""
    frames = [[0.0, 0.6, 0.5, 0.0]] * 9 + [[0.0, 0.0, 0.0, 1.0]]
    assert set(semantic_tags.suggest(table(), frames)) == {"tractor", "table"}
    assert semantic_tags.suggest(table(), []) == {}


def test_a_strict_tag_is_shown_once_it_clears_the_line(monkeypatch):
    monkeypatch.setattr(tag_policy, "_overrides", {"cat": 0.7})
    assert "cat" in shown(semantic_tags.suggest(table(), [[1.0, 0.0, 0.0, 0.0]]))


@pytest.mark.parametrize("name", SIZES)
def test_the_shipped_tables_fit_the_vocabulary(name):
    """After changing the vocabulary, run tools/build_tag_vectors.py."""
    with open("data/clip_vocabulary.json", encoding="utf-8") as f:
        vocabulary = json.load(f)
    loaded = semantic_tags.load_table(name)
    assert loaded["tags"] == vocabulary
    assert loaded["text"].shape[0] == len(vocabulary)
    assert np.linalg.norm(loaded["text"], axis=1) == pytest.approx(np.ones(len(vocabulary)), abs=1e-2)
    assert (loaded["std"] > 0).all() and float(loaded["scale"]) > 0


def test_every_size_has_a_table():
    assert sorted(path.stem for path in Path("data/tag_vectors").glob("*.npz")) == SIZES


@pytest.mark.parametrize("content", [None, b"", b"not an archive"])
def test_a_missing_or_damaged_table_stops_the_load(tmp_path, monkeypatch, content):
    monkeypatch.setattr(semantic_tags, "VECTORS_DIR", tmp_path)
    if content is not None:
        (tmp_path / "x.npz").write_bytes(content)
    with pytest.raises(RuntimeError, match="ships with the app"):
        semantic_tags.load_table("x")


def fake_registry(monkeypatch, get):
    monkeypatch.setattr(semantic_tags.model_registry, "get", get)


def test_tagging_shares_the_model_of_description_search(monkeypatch):
    tower = {"name": "siglip2-b16-384"}
    fake_registry(monkeypatch, lambda name, timeout: tower)
    monkeypatch.setattr(embeddings, "load_image_tower", lambda size: pytest.fail("loaded a second model"))
    assert semantic_tags._load()["image_model"] is tower


def test_tagging_loads_the_smallest_model_while_search_is_off(monkeypatch):
    fake_registry(monkeypatch, lambda name, timeout: None)
    monkeypatch.setattr(embeddings, "load_image_tower", lambda size: {"name": embeddings.MODEL_SPECS[size][2]})
    assert semantic_tags._load()["image_model"]["name"] == "siglip2-b16-224"


def test_a_failed_download_says_what_went_wrong(monkeypatch):
    def get(name, timeout):
        raise RuntimeError("model 'embed_image' failed to load") from OSError("no connection")

    fake_registry(monkeypatch, get)
    with pytest.raises(RuntimeError, match="SigLIP 2 could not be loaded: no connection"):
        semantic_tags._load()


def test_the_build_tool_hides_the_weakest_tags():
    import sys

    sys.path.insert(0, "tools")
    try:
        from build_tag_vectors import build
    finally:
        sys.path.pop(0)
    rng = np.random.default_rng(0)
    unit = lambda rows: rows / np.linalg.norm(rows, axis=1, keepdims=True)
    text, photos = unit(rng.normal(size=(20, 16))), unit(rng.normal(size=(50, 16))).astype(np.float32)
    made = {**build(text, photos), "tags": [f"tag {i}" for i in range(20)]}
    made["text"] = made["text"].astype(np.float32)
    tags = [score for photo in photos for score in semantic_tags.suggest(made, [photo]).values()]
    assert len(tags) == 100
    assert sum(score >= 0.5 for score in tags) == 70
