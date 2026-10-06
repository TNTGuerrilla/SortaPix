"""Persist YOLOE vocabulary text embeddings.

Encoding the vocabulary runs every term through YOLOE's text model, which is a
large download on first use, several seconds on every start, and a few hundred
MB of RAM while loaded. The result is deterministic for a given model and
vocabulary, so it is cached to disk and replayed, and the text model is then
never loaded at all.

Ultralytics 8.4 saves and loads these embeddings itself, as an .npz file that
is bound to the model architecture and read without pickle. This module only
decides where that file lives and when it is stale.
"""
import hashlib
import json
from pathlib import Path

from ultralytics import YOLOE

CACHE_DIR = Path("data")
CACHE_VERSION = 2


def cache_path(weights_path, vocab):
    """Path for this weights file and this exact vocabulary, in this exact order."""
    payload = json.dumps([Path(weights_path).name, list(vocab)]).encode("utf-8")
    digest = hashlib.sha1(payload).hexdigest()[:12]
    return CACHE_DIR / f"yoloe-vocab-v{CACHE_VERSION}-{digest}.npz"


def _names(model):
    names = model.names
    return list(names.values()) if isinstance(names, dict) else list(names)


def load_model_with_vocab(weights_path, vocab):
    """Return a YOLOE model configured for vocab, using the cache if valid.

    Any cache problem falls back to a full encode, so a corrupt or stale file
    costs a few seconds rather than a crash.
    """
    vocab = list(vocab)
    model = YOLOE(weights_path)
    path = cache_path(weights_path, vocab)

    if path.exists():
        try:
            model.load_prompt_embeddings(path)
            if _names(model) == vocab:
                print(f"[YOLOE] Vocabulary restored from {path.name}.")
                return model
            print(f"[YOLOE WARN] {path.name} holds a different vocabulary; re-encoding.")
        except Exception as exc:
            print(f"[YOLOE WARN] Could not read {path.name} ({exc}); re-encoding.")

    model.set_classes(vocab)
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        model.save_prompt_embeddings(path)
        print(f"[YOLOE] Vocabulary encoded and cached to {path.name}.")
    except Exception as exc:
        print(f"[YOLOE WARN] Could not write {path.name} ({exc}); continuing.")
    return model
