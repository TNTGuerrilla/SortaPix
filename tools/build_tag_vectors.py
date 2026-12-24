"""Precompute what SigLIP 2 needs to tag photos, for every size.

    python tools/build_tag_vectors.py PHOTOS [--size light|standard|large]

PHOTOS is a folder of ordinary, varied photos. Only averages over them are
stored: how strongly each tag matches photos in general, and the strength from
which a tag is shown. Run this after changing the vocabulary, and commit the
files it writes to data/tag_vectors/.

Use public photos, never anyone's own library, because the result is published.
The shipped files were made from 395 random photos of the Open Images V7
validation set (https://storage.googleapis.com/openimages/web/index.html).
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

# Share of the best tags on PHOTOS that are too weak to show. Leaving these out
# removed about twice as many wrong tags as right ones.
HIDDEN_SHARE = 0.3
MIN_PHOTOS = 30


def build(text, photos):
    """The stored numbers, from tag and photo embeddings (one per row)."""
    from analyzer import semantic_tags

    text = text.astype(np.float16)  # half the size, and the same tags win
    similarity = photos @ text.astype(np.float32).T
    table = {"text": text, "mean": similarity.mean(axis=0), "std": similarity.std(axis=0), "scale": similarity.std()}
    loaded = {**table, "text": text.astype(np.float32)}
    best = [np.sort(semantic_tags.strengths(loaded, [photo]))[-semantic_tags.TAGS_PER_MEDIA:] for photo in photos]
    return {**table, "line": np.quantile(best, HIDDEN_SHARE)}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("photos", type=Path)
    parser.add_argument("--size", choices=["light", "standard", "large"], action="append")
    args = parser.parse_args()

    from analyzer import embeddings, semantic_tags
    from analyzer.media_frames import is_video_path, load_oriented_bgr, is_supported_media

    files = sorted(p for p in args.photos.rglob("*") if is_supported_media(p.name) and not is_video_path(p.name))
    if len(files) < MIN_PHOTOS:
        sys.exit(f"{args.photos} has {len(files)} photos; at least {MIN_PHOTOS} are needed.")
    with open(REPO / "data" / "clip_vocabulary.json", encoding="utf-8") as f:
        tags = json.load(f)

    for size in args.size or ["light", "standard", "large"]:
        tower = embeddings.load_image_tower(size)
        photos = np.stack([embeddings.embed_image(load_oriented_bgr(str(path)), tower) for path in files])
        text_tower = embeddings._load_text_model(size)
        text = np.stack([embeddings.embed_text(f"a photo of a {tag}", text_tower) for tag in tags])
        out = REPO / semantic_tags.VECTORS_DIR / f"{tower['name']}.npz"
        out.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(out, tags=np.array(tags), **build(text, photos))
        print(f"{out.name}: {len(tags)} tags, from {len(files)} photos")


if __name__ == "__main__":
    main()
