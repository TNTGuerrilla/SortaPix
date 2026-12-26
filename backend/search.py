"""Two-section search: "Tagged" (exact matches) then "Looks like" (description).

Tag and description scores are on unrelated scales, so they are shown as two
sections rather than blended into one ranking.
"""
from backend.gallery import group_tiles
from database import db, photos, stack_store

TAGGED = "Tagged"
LOOKS_LIKE = "Looks like"


def _tags(q):
    return [tag.strip() for tag in q.split(",") if tag.strip()]


TAG_VIEW = "SELECT Media_ID, Modified, Score FROM ranked"


def tag_results(q, limit, offset):
    """One page of Tagged tiles, strongest first, stacks folded."""
    tags = _tags(q)
    if not tags:
        return []
    sql, values = db.ranked_matches_sql(tags)
    return stack_store.fold_page(TAG_VIEW, values, "score", limit, offset, ctes=sql)


def tag_count(q):
    """Tagged tiles, so paging and the lazy loader count the same thing."""
    tags = _tags(q)
    if not tags:
        return 0
    sql, values = db.ranked_matches_sql(tags)
    return stack_store.count_tiles(TAG_VIEW, values, ctes=sql)


def tag_ids(q):
    tags = _tags(q)
    return db.tag_match_ids(tags) if tags else set()


def wants_description(q):
    """Whether a query is worth a description search: it needs at least one
    letter or digit, so ",,," does not list 200 arbitrary photos."""
    return any(ch.isalnum() for ch in q)


def description_results(q, tagged_ids):
    """Looks like tiles, best first, or [] while the text tower loads. A stack
    with any tagged member is shown under Tagged only."""
    from analyzer import embeddings, semantic_index

    if embeddings.active_model_name() is None or not wants_description(q):
        return []
    # Never waits: a search during the load shows Tagged only.
    loaded = embeddings.text_model()
    if loaded is None:
        return []
    vector = embeddings.embed_text(semantic_index.QUERY_TEMPLATE.format(query=q.strip()), loaded)
    if vector is None:
        return []
    # The text tower's own name, never the live setting: it may have loaded a
    # different size than the image tower already loaded for the index.
    ids = semantic_index.index.search(loaded["name"], vector,
                                      lambda cosines: embeddings.probabilities(cosines, loaded),
                                      set(tagged_ids) | photos.not_shown())
    return stack_store.fold_ids(ids, exclude_keys=stack_store.stack_keys(tagged_ids))


def combined_search(q, limit, offset):
    """One page of results as the lazy loader's group format.

    Positions 0 to tagged_total - 1 are the Tagged section, paged straight from
    the database; Looks like follows. Description search runs only for a page
    that reaches past the end of Tagged, and excludes every tag match.
    """
    if wants_description(q):
        from analyzer import embeddings

        # Start the text tower now, even for a page inside Tagged, so it is
        # ready by the time the user scrolls to Looks like.
        embeddings.start_text_model()
    tagged_total = tag_count(q)
    tagged, looks = [], []
    if offset < tagged_total:
        tagged = tag_results(q, min(limit, tagged_total - offset), offset)
    looks_start = max(0, offset - tagged_total)
    looks_end = offset + limit - tagged_total
    if looks_end > 0:
        looks = description_results(q, tag_ids(q))[looks_start:looks_end]
    return group_tiles(tagged, TAGGED) + group_tiles(looks, LOOKS_LIKE)


def status_line():
    from backend import embedding_indexer

    state = embedding_indexer.status()
    if not state.get("enabled"):
        return None
    if state.get("error"):
        return f"Description search unavailable: {state['error']}"
    if state.get("starting"):
        return "Description search is starting up."
    if state["indexed"] < state["total"]:
        return f"Description search covers {state['indexed']:,} of {state['total']:,} photos and videos."
    return None
