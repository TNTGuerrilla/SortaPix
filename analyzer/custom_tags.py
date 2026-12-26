"""Custom tags: scoring the library, applying the user's line, boxed
examples, scoring new photos, and background maintenance.
"""
import json

import numpy as np

from analyzer import custom_tag_scoring as scoring
from analyzer import embeddings, semantic_index
from analyzer.media_frames import is_video_path, load_oriented_bgr
from database import db, photos
from utils import tag_policy

RANKING_LIMIT = 300
STATS_GROWTH = 0.10
MIN_BOX_PX = 8
MAX_PHRASE_LENGTH = 200

# (example id, model) pairs whose re-embedding failed in this run, so that
# maintenance does not decode and log an unreadable example every round. A
# restart tries them again, as the indexer does with its failed media.
_failed_examples = set()


def label(model):
    return db.CUSTOM_MODEL_PREFIX + model


def _clean_phrase(phrase, fallback):
    phrase = " ".join(str(phrase or "").split())[:MAX_PHRASE_LENGTH]
    return phrase or fallback


def _embed_phrase(tag_id):
    """Embed the tag's phrase with the loaded text tower. False if not ready.

    Changing the phrase's model makes the stored statistics meaningless, so
    they are cleared and refitted by the next scoring pass.
    """
    tag = db.get_custom_tag(tag_id)
    loaded = embeddings.text_model()
    if tag is None or loaded is None:
        return False
    vector = embeddings.embed_text(semantic_index.QUERY_TEMPLATE.format(query=tag["phrase"]), loaded)
    if vector is None:
        return False
    db.update_custom_tag(tag_id, phrase_vector=vector, model=loaded["name"], stats_media_count=None,
                         stats_model=None, text_mean=None, text_std=None, example_mean=None, example_std=None)
    return True


def applied_key(tag, model, examples=None):
    """Everything a tag's applied rows depend on, as a string, for the tag's
    current state. rescore_tag stores the key of the state it actually scored
    together with the rows; when the stored key no longer matches the current
    one (an apply that failed or never ran, an example whose photo was
    deleted, statistics refitted elsewhere, an edit or rename made while the
    tag was being scored), maintenance applies the tag again."""
    if examples is None:
        examples = db.list_custom_tag_examples(tag["id"])
    return _key(tag, model, [e["id"] for e in examples if e["model"] == model and e["vector"] is not None])


def _norm(value):
    """`value`, with a float's sign-zero normalized: SQLite stores -0.0 as
    0.0, so a key built from a value fresh out of a calculation must match
    the key rebuilt later from what the database returns."""
    return value + 0.0 if isinstance(value, float) else value


def _key(tag, model, example_ids):
    return json.dumps({
        "model": model,
        "name": tag["name"],
        "phrase": [tag["phrase"], tag["model"] if tag["phrase_vector"] is not None else None],
        "examples": sorted(example_ids),
        "stats": [tag["stats_model"], tag["stats_media_count"], _norm(tag["text_mean"]), _norm(tag["text_std"]),
                  _norm(tag["example_mean"]), _norm(tag["example_std"])],
        "line": [tag["line_media_id"], _norm(tag["threshold"])],
    }, sort_keys=True)


def _tag_name(name):
    """The name a new custom tag gets: the user's name, cleaned, in the exact
    spelling of an existing object tag that differs only in case, so that
    "Tractor" combines with the detector's "tractor"."""
    clean = tag_policy.normalize_user_tag(name)
    if clean is None:
        raise ValueError("a tag name of 1 to 64 characters, with no comma, is required")
    return db.object_name_ignoring_case(clean) or clean


def create_tag(name, phrase=None):
    """Raises db.DuplicateTagError if a custom tag has this name in any case."""
    clean = _tag_name(name)
    existing = db.get_custom_tag_by_name(clean)
    if existing is not None:
        raise db.DuplicateTagError(f"a custom tag named {existing['name']!r} already exists")
    tag_id = db.create_custom_tag(clean, _clean_phrase(phrase, clean))
    _embed_phrase(tag_id)
    return tag_id


def update_phrase(tag_id, phrase):
    tag = db.get_custom_tag(tag_id)
    if tag is None:
        return False
    db.update_custom_tag(tag_id, phrase=_clean_phrase(phrase, tag["name"]), phrase_vector=None)
    _embed_phrase(tag_id)
    rescore_tag(tag_id, refit=True)
    return True


def _crop_vector(media_path, box, loaded):
    try:
        image = load_oriented_bgr(media_path)
    except Exception as e:
        raise ValueError("This photo could not be read.") from e
    height, width = image.shape[:2]
    x1, y1, x2, y2 = [int(round(c)) for c in box]
    x1, x2 = sorted((max(0, min(width, x1)), max(0, min(width, x2))))
    y1, y2 = sorted((max(0, min(height, y1)), max(0, min(height, y2))))
    if x2 - x1 < MIN_BOX_PX or y2 - y1 < MIN_BOX_PX:
        raise ValueError(f"the box must be at least {MIN_BOX_PX} pixels on each side")
    return embeddings.embed_image(image[y1:y2, x1:x2], loaded), [x1, y1, x2, y2]


def _tag_names(names):
    """The cleaned names typed for one box, in order: split at commas, blanks
    dropped, and a name repeated in another case kept once, in its first
    spelling. Raises ValueError, before anything is written, if any name is
    invalid or none is left."""
    if isinstance(names, str):
        names = [names]
    if not all(isinstance(name, str) for name in names):
        raise ValueError("tag names must be text")
    unique = {}
    for part in (part for name in names for part in name.split(",")):
        if part.strip():
            clean = _tag_name(part)
            unique.setdefault(clean.casefold(), clean)
    if not unique:
        raise ValueError("a tag name of 1 to 64 characters, with no comma, is required")
    return list(unique.values())


def add_example(name, media_id, box):
    """add_examples for callers that want the first tag's id only."""
    return add_examples(name, media_id, box)[0][0]


def add_examples(names, media_id, box):
    """Box an object on one photo under one or more names ("Farmall, tractor",
    or a list). For each name: creates the tag if new, stores the example, and
    tags that photo as the user's own decision. Every name and the photo are
    checked before anything is written, and the box is embedded once for all.
    Returns [(tag id, stored name), ...] in the order given."""
    cleaned = _tag_names(names)
    photo = photos.find(media_id)
    if photo is None:
        raise LookupError("This photo has not been analyzed yet, so it cannot be tagged. "
                          "Try again once the scan has finished.")
    if photo.video:
        raise ValueError("Objects can be boxed on photos only, not on videos.")
    loaded = embeddings.image_model_if_ready()
    if loaded is None:
        raise RuntimeError("Description search is not ready yet.")
    vector, clamped = _crop_vector(photo.path, box, loaded)
    tag_ids = []
    for clean in cleaned:
        tag = db.get_custom_tag_by_name(clean)
        if tag is None:
            try:
                create_tag(clean)
            except db.DuplicateTagError:
                pass  # another request created it first; use that one
            tag = db.get_custom_tag_by_name(clean)
            if tag is None:
                raise LookupError(f"the custom tag {clean!r} was deleted meanwhile")
        if tag["id"] not in tag_ids:
            tag_ids.append(tag["id"])  # two spellings the database matches as one tag
    # Every example and every user tag in one transaction, using each tag's
    # name as of that transaction rather than the name resolved above, in
    # case a rename or deletion races with this call. The same box again is
    # not a second example, so a retry after a failure part way through the
    # rescores below saves no duplicate.
    added = db.add_boxed_examples(tag_ids, media_id, clamped, loaded["name"], vector)
    for tag_id, _name in added:
        rescore_tag(tag_id, refit=True)
    return added


def remove_example(example_id):
    tag_id = db.delete_custom_tag_example(example_id)
    if tag_id is None:
        return False
    rescore_tag(tag_id, refit=True)
    return True


def delete_tag(tag_id):
    return db.delete_custom_tag(tag_id)


def _vectors(tag, model):
    """(phrase vector, example matrix, example ids) usable with `model`."""
    phrase = tag["phrase_vector"] if tag["model"] == model else None
    examples = [e for e in db.list_custom_tag_examples(tag["id"])
                if e["model"] == model and e["vector"] is not None]
    matrix = np.stack([e["vector"] for e in examples]) if examples else None
    return phrase, matrix, [e["id"] for e in examples]


def _source_z(best, mean, std, refit):
    if refit or mean is None or std is None:
        mean, std = scoring.fit(best)
    return scoring.standardize(best, mean, std), mean, std


def library_scores(tag, model, refit=False, save=True):
    """(media ids, z, threshold, key) over every embedded media item, or None
    if the tag has nothing to score with yet. `key` is the applied key of
    exactly what was scored: `tag` as the caller read it, with the statistics
    and threshold used here and the examples whose vectors were used.

    Statistics are refitted when asked, when there are none for `model`, or
    when the library has grown. With `save` the refit is stored, unless the
    phrase or the line changed while it was computed; the ranking page passes
    False, so viewing a tag never changes its statistics without the tag also
    being applied again.
    """
    phrase, examples, example_ids = _vectors(tag, model)
    if phrase is None and examples is None:
        return None
    ids, _secs, matrix = db.load_embedding_matrix(model)
    if matrix is None:
        return None
    count = len(np.unique(ids))
    refit = (refit or tag["stats_media_count"] is None or tag["stats_model"] != model
             or count >= tag["stats_media_count"] * (1 + STATS_GROWTH))

    media, text_z, example_z, fields = None, None, None, {}
    if phrase is not None:
        media, best = scoring.best_per_media(ids, matrix, phrase)
        text_z, fields["text_mean"], fields["text_std"] = _source_z(best, tag["text_mean"], tag["text_std"], refit)
    if examples is not None:
        media, best = scoring.best_per_media(ids, matrix, examples)
        example_z, fields["example_mean"], fields["example_std"] = _source_z(
            best, tag["example_mean"], tag["example_std"], refit)
    z = scoring.combine(text_z, example_z)
    threshold = tag["threshold"]
    if refit:
        fields["stats_media_count"] = count
        fields["stats_model"] = model
        if tag["line_media_id"] is not None:
            # The user's line is pinned to a photo, not to a raw z-score:
            # when refitting statistics moves every z, keep the threshold at
            # that photo's new score so the same photos stay above the line.
            # If the photo is gone, leave the last threshold as it was.
            matches = np.nonzero(media == int(tag["line_media_id"]))[0]
            if len(matches):
                threshold = float(z[matches[0]])
        if save:
            # Not stored if the user changed the phrase or moved the line
            # while this ran: these statistics belong to the old state.
            db.save_custom_tag_refit(tag["id"], dict(fields, threshold=threshold), tag["phrase_vector"],
                                     tag["model"], tag["line_media_id"])
    key = _key(dict(tag, **fields, threshold=threshold), model, example_ids)
    return media, z, threshold, key


def rescore_tag(tag_id, refit=False):
    """Recompute and re-apply one tag across the library. False if it cannot
    be scored yet (search off, nothing embedded, or no phrase or example)."""
    tag = db.get_custom_tag(tag_id)
    model = embeddings.active_model_name()
    if tag is None or model is None:
        return False
    scored = library_scores(tag, model, refit)
    if scored is None:
        return False
    media, z, threshold, key = scored
    if threshold is None:
        return True
    # Everything here comes from the tag as read above. If it changed while
    # this ran, the rows and the key written below describe the old state,
    # the key no longer matches the tag, and the next maintenance applies it
    # again. A rename or deletion meanwhile makes the apply write nothing.
    confidence = scoring.to_confidence(z, threshold, tag_policy.display_threshold(tag["name"]))
    return db.apply_custom_tag(tag["name"], label(model), dict(zip(media.tolist(), confidence.tolist())),
                               tag_id=tag_id, applied_key=key)


def ranking(tag_id, limit=RANKING_LIMIT):
    tag = db.get_custom_tag(tag_id)
    if tag is None:
        return None
    model = embeddings.active_model_name()
    not_shown = photos.not_shown()
    result = {"id": tag["id"], "name": tag["name"], "phrase": tag["phrase"], "items": [],
              "has_line": tag["threshold"] is not None, "line_after": None, "above_count": 0, "pending": False,
              "examples": [{"id": e["id"], "media_id": e["media_id"]} for e in db.list_custom_tag_examples(tag_id)
                           if e["media_id"] not in not_shown]}
    scored = library_scores(tag, model, save=False) if model else None
    if scored is None:
        result["pending"] = True
        return result
    media, z, threshold, _key = scored
    shown = ~np.isin(media, np.array(sorted(not_shown), dtype=np.int64))
    media, z = media[shown], z[shown]
    rejected = {m for m, _conf, source in db.object_tag_rows(tag["name"]) if source == "rejected"}
    order = np.argsort(-z, kind="stable")
    top = order[:limit]
    paths = db.media_paths_by_id(media[top].tolist())
    for index in top:
        media_id = int(media[index])
        if media_id in paths:
            result["items"].append({"media_id": media_id, "video": is_video_path(paths[media_id]),
                                    "score": float(z[index]), "removed": media_id in rejected})
    if threshold is not None:
        # The divider goes after the last photo at or above the line, or
        # before the first photo (-1) when none reaches it.
        above = [i for i, item in enumerate(result["items"]) if item["score"] >= threshold]
        result["line_after"] = above[-1] if above else -1
        result["above_count"] = int(sum(1 for m, score in zip(media.tolist(), z.tolist())
                                        if score >= threshold and m not in rejected))
    return result


def set_line(tag_id, media_id):
    """Tag `media_id` and everything scoring at least as high."""
    tag = db.get_custom_tag(tag_id)
    model = embeddings.active_model_name()
    if tag is None or model is None:
        return False
    scored = library_scores(tag, model)
    if scored is None:
        return False
    media, z, _threshold, _key = scored
    matches = np.nonzero(media == int(media_id))[0]
    if not len(matches):
        return False
    db.update_custom_tag(tag_id, threshold=float(z[matches[0]]), line_media_id=int(media_id))
    return rescore_tag(tag_id)


def score_media(media_id):
    """Apply every tag that has a line to one newly embedded media item.
    Returns how many tags were applied."""
    model = embeddings.active_model_name()
    if model is None:
        return 0
    ids, _secs, matrix = db.load_media_embeddings(media_id, model)
    if matrix is None:
        return 0
    applied = 0
    for tag in db.list_custom_tags():
        # Statistics from another model (a size switch not yet re-embedded
        # everywhere) mean nothing for these vectors.
        if tag["threshold"] is None or tag["stats_media_count"] is None or tag["stats_model"] != model:
            continue
        phrase, examples, _example_ids = _vectors(tag, model)
        text_z = example_z = None
        if phrase is not None and tag["text_mean"] is not None:
            _, best = scoring.best_per_media(ids, matrix, phrase)
            text_z = scoring.standardize(best, tag["text_mean"], tag["text_std"])
        if examples is not None and tag["example_mean"] is not None:
            _, best = scoring.best_per_media(ids, matrix, examples)
            example_z = scoring.standardize(best, tag["example_mean"], tag["example_std"])
        if text_z is None and example_z is None:
            continue
        z = scoring.combine(text_z, example_z)
        confidence = scoring.to_confidence(z, tag["threshold"], tag_policy.display_threshold(tag["name"]))
        applied += bool(db.apply_custom_tag(tag["name"], label(model), {int(media_id): float(confidence[0])},
                                            media_ids=[int(media_id)], tag_id=tag["id"]))
    return applied


def maintain(library_ready=None):
    """Background upkeep, for the indexer loop: fill missing phrase vectors,
    re-embed after a model change, refit on library growth, and apply again
    any tag whose applied rows are out of date. Returns how many tags were
    re-applied.

    `library_ready` says every media item that can be embedded has been, for
    the loaded model (the indexer knows which ones failed); None counts every
    media item. Until then a model change waits, so the tag's existing rows
    stay as they are rather than being withdrawn from photos not yet
    re-embedded, and growth refits wait, so the first indexing of a library
    does not refit every tag again at each 10% step.
    """
    model = embeddings.active_model_name()
    if model is None:
        return 0
    loaded_image = embeddings.image_model_if_ready()
    embedded, total = db.embedding_counts(model)
    if library_ready is None:
        library_ready = embedded >= total
    updated = 0
    for tag in db.list_custom_tags():
        # One tag failing (a locked database, a broken example) must not keep
        # the others from their upkeep. A tag whose apply failed keeps an
        # outdated applied key, so the next pass tries it again.
        try:
            if _maintain_tag(tag, model, embedded, loaded_image, library_ready):
                updated += 1
        except Exception as e:
            print(f"[CUSTOM TAG WARN] Maintenance of {tag['name']!r} failed; will retry: {e}")
    return updated


def _maintain_tag(tag, model, embedded, loaded_image, library_ready):
    examples = db.list_custom_tag_examples(tag["id"])
    model_changed = (tag["model"] not in (None, model) or tag["stats_model"] not in (None, model)
                     or any(e["model"] != model for e in examples))
    if model_changed and not library_ready:
        return False
    changed = False
    if tag["phrase_vector"] is None or tag["model"] != model:
        changed = _embed_phrase(tag["id"]) or changed
    if loaded_image is not None:
        for example in examples:
            if example["model"] == model or (example["id"], model) in _failed_examples:
                continue
            try:
                vector, _box = _crop_vector(example["path"], example["box"], loaded_image)
            except Exception as e:
                # The tag is scored without it (the applied key counts only
                # examples with a vector for this model), and it is not tried
                # again until the next start.
                _failed_examples.add((example["id"], model))
                print(f"[CUSTOM TAG WARN] Could not re-embed an example of {tag['name']!r}; "
                      f"scoring without it: {e.__cause__ or e}")
                continue
            db.update_custom_tag_example_vector(example["id"], model, vector)
            changed = True
    if changed:
        examples = db.list_custom_tag_examples(tag["id"])
    tag = db.get_custom_tag(tag["id"])
    if tag is None:
        return False
    grown = (library_ready and tag["stats_media_count"] is not None
             and embedded >= tag["stats_media_count"] * (1 + STATS_GROWTH))
    stale = tag["threshold"] is not None and tag["applied_key"] != applied_key(tag, model, examples)
    if changed or grown or stale:
        return rescore_tag(tag["id"], refit=True)
    return False


def list_tags():
    listing, not_shown = [], photos.not_shown()
    for tag in db.list_custom_tags():
        tagged = sum(1 for media_id, conf, source in db.object_tag_rows(tag["name"])
                     if media_id not in not_shown and tag_policy.is_displayed(tag["name"], conf, source))
        examples = sum(1 for example in db.list_custom_tag_examples(tag["id"]) if example["media_id"] not in not_shown)
        listing.append({"id": tag["id"], "name": tag["name"], "phrase": tag["phrase"], "tagged": tagged,
                        "examples": examples,
                        "has_line": tag["threshold"] is not None})
    return listing
