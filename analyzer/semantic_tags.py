"""Tags from SigLIP 2, for what the object detector misses.

The detector knows a fixed list of things and mostly finds general ones. SigLIP
2 compares a photo with the name of every tag in the vocabulary, so it also
recognizes a tractor or Santa Claus. It judges the photo as a whole and cannot
say where something is.

It is the same image tower that description search uses. With search turned off
the smallest size is loaded just for this, because without it more than a third
of the correct tags would be missing.

Everything about the tags is precomputed by tools/build_tag_vectors.py: their
text embeddings, and how strongly each one matches photos in general. Without
the second part, tags such as "table" would win on almost every photo.
"""
import zipfile
from pathlib import Path

import numpy as np

from analyzer import embeddings
from analyzer.custom_tag_scoring import to_confidence
from analyzer.registry import models as model_registry
from utils import tag_policy

VECTORS_DIR = Path("data/tag_vectors")
REGISTRY_NAME = "tagger"
SIZE_WITHOUT_SEARCH = "light"
# More than two adds more wrong tags than right ones.
TAGS_PER_MEDIA = 2


def load_table(model_name):
    """The precomputed tags for one SigLIP 2 size."""
    path = VECTORS_DIR / f"{model_name}.npz"
    try:
        with np.load(path) as stored:
            table = {key: stored[key] for key in ("tags", "text", "mean", "std", "scale", "line")}
    except (OSError, EOFError, KeyError, ValueError, zipfile.BadZipFile) as e:
        raise RuntimeError(f"Could not read {path}, which ships with the app: {e}") from e
    table["tags"] = [str(tag) for tag in table["tags"]]
    table["text"] = table["text"].astype(np.float32)
    return table


def strengths(table, vectors):
    """How well each tag fits one photo, or the frames of one video together.

    Half of it is the plain similarity, half is how unusual that similarity is
    for the tag.
    """
    similarity = np.asarray(vectors, dtype=np.float32) @ table["text"].T
    unusual = (similarity - table["mean"]) / table["std"]
    return (similarity / table["scale"] + 0.5 * unusual).mean(axis=0)


def suggest(table, vectors):
    """{tag: confidence} for the best tags. The ones that clear the line are
    shown, and the weaker ones can only be found by searching for them."""
    if not len(vectors):
        return {}
    strength = strengths(table, vectors)
    best = np.argsort(-strength)[:TAGS_PER_MEDIA]
    return {tag: float(to_confidence(strength[i], float(table["line"]), tag_policy.display_threshold(tag)))
            for i in best for tag in [table["tags"][i]]}


def _load():
    try:
        # Waits as long as it takes: the first start downloads 1.5 GB or more.
        image_model = model_registry.get(embeddings.REGISTRY_NAME, timeout=None)
        if image_model is None:  # description search is off
            image_model = embeddings.load_image_tower(SIZE_WITHOUT_SEARCH)
    except Exception as e:
        raise RuntimeError(f"SigLIP 2 could not be loaded: {e.__cause__ or e}") from e
    return {"image_model": image_model, "table": load_table(image_model["name"])}


model_registry.register(REGISTRY_NAME, _load)
