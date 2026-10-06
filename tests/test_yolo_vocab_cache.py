"""YOLOE vocabulary embedding cache.

Encoding the vocabulary loads a large text model, so the embeddings are cached
per weights file and vocabulary, through Ultralytics' own save and load.
"""
import pytest

from analyzer.vocab_cache import cache_path

WEIGHTS = "yoloe-26s-seg.pt"


def test_same_model_and_vocabulary_give_the_same_path():
    vocab = ["cat", "dog", "tree"]
    assert cache_path(WEIGHTS, vocab) == cache_path(WEIGHTS, list(vocab))


def test_different_vocabulary_gives_a_different_path():
    assert cache_path(WEIGHTS, ["cat", "dog"]) != cache_path(WEIGHTS, ["cat", "dog", "tree"])


def test_order_matters_because_class_indices_depend_on_it():
    assert cache_path(WEIGHTS, ["cat", "dog"]) != cache_path(WEIGHTS, ["dog", "cat"])


def test_different_weights_give_a_different_path():
    """Embeddings from one model are meaningless to another."""
    assert cache_path("yoloe-26s-seg.pt", ["cat"]) != cache_path("yoloe-26m-seg.pt", ["cat"])


def test_path_lives_under_data_and_is_npz():
    path = cache_path(WEIGHTS, ["cat"])
    assert path.parent.name == "data"
    assert path.suffix == ".npz"


def names_of(model):
    names = model.names
    return list(names.values()) if isinstance(names, dict) else list(names)


def detections(model, image):
    found = {}
    for result in model(image, verbose=False, conf=0.1):
        for box in result.boxes:
            label = result.names[int(box.cls)]
            found[label] = max(found.get(label, 0.0), float(box.conf))
    return found


@pytest.mark.slow
def test_cached_model_detects_exactly_what_a_fresh_encode_detects(tmp_path, monkeypatch, sample_images):
    """The cache is only worth having if it is indistinguishable from encoding."""
    from ultralytics import YOLOE
    import analyzer.vocab_cache as vc

    monkeypatch.setattr(vc, "CACHE_DIR", tmp_path)
    vocab = ["cat", "dog", "chair", "keyboard", "monitor", "bottle", "person"]

    fresh = YOLOE(WEIGHTS)
    fresh.set_classes(vocab)

    assert not vc.cache_path(WEIGHTS, vocab).exists()
    built = vc.load_model_with_vocab(WEIGHTS, vocab)     # writes the cache
    assert vc.cache_path(WEIGHTS, vocab).exists(), "cache file was not written"
    cached = vc.load_model_with_vocab(WEIGHTS, vocab)    # reads it back

    assert names_of(built) == names_of(cached) == vocab
    for name, image in list(sample_images.items())[:3]:
        want = detections(fresh, image)
        got = detections(cached, image)
        assert got.keys() == want.keys(), f"{name}: labels differ"
        for label in want:
            assert got[label] == pytest.approx(want[label], abs=1e-4), f"{name}: {label} score differs"


@pytest.mark.slow
def test_unreadable_cache_is_replaced(tmp_path, monkeypatch):
    import analyzer.vocab_cache as vc

    monkeypatch.setattr(vc, "CACHE_DIR", tmp_path)
    vocab = ["cat", "dog", "tree"]
    vc.cache_path(WEIGHTS, vocab).write_bytes(b"not an npz file")

    model = vc.load_model_with_vocab(WEIGHTS, vocab)

    assert names_of(model) == vocab
    again = vc.load_model_with_vocab(WEIGHTS, vocab)  # the rewritten file must now load
    assert names_of(again) == vocab


@pytest.mark.slow
def test_cache_holding_another_vocabulary_is_not_applied(tmp_path, monkeypatch):
    """A file at the right path but for different names must be re-encoded."""
    from ultralytics import YOLOE
    import analyzer.vocab_cache as vc

    monkeypatch.setattr(vc, "CACHE_DIR", tmp_path)
    vocab = ["cat", "dog", "tree"]
    other = YOLOE(WEIGHTS)
    other.set_classes(["car", "bus", "boat"])
    other.save_prompt_embeddings(vc.cache_path(WEIGHTS, vocab))

    model = vc.load_model_with_vocab(WEIGHTS, vocab)

    assert names_of(model) == vocab
