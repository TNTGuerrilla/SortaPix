"""View Similar: media ranked by how much they look like one
photo or video, using the stored SigLIP 2 embeddings."""
from backend.gallery import group_tiles
from database import db, stack_store

SOURCE_LABEL = "This photo"
RESULTS_LABEL = "Looks like this"
SEARCH_OFF = "View Similar needs description search. You can turn it on in Settings."
NOT_INDEXED = "This photo is still being indexed. Try again shortly."
NOT_IN_LIBRARY = "This photo is not in the library."


def _model():
    """The model the stored embeddings use: the loaded image tower's name,
    else the configured one, else None when description search is off."""
    from analyzer import embeddings
    loaded = embeddings.image_model_if_ready()
    return loaded["name"] if loaded else embeddings.active_model_name()


def _ranked(path):
    """(status, source media id, ranked tiles)."""
    from analyzer import semantic_index
    media_id = db.media_id_for_path(path)
    if media_id is None:
        return NOT_IN_LIBRARY, None, []
    model = _model()
    if model is None:
        return SEARCH_OFF, media_id, []
    _ids, _secs, matrix = db.load_media_embeddings(media_id, model)
    if matrix is None or not len(matrix):
        return NOT_INDEXED, media_id, []
    exclude = {media_id} | set(stack_store.stack_mates(media_id))
    ids = semantic_index.index.similar(model, matrix, exclude)
    return None, media_id, stack_store.fold_ids(ids)


def _source_group(media_id):
    # The library's own path, not the query: a query may name the photo by
    # an absolute path, and every other tile shows the relative one.
    info = stack_store.media_info(media_id)
    if info is None:
        return []
    rel = info["path"]
    members = stack_store.stack_paths(media_id)
    tile = {"path": rel, "modified": info["modified"], "stack": [p for p in members if p != rel]}
    return group_tiles([tile], SOURCE_LABEL)


def similar_page(path, limit=50):
    """(status, groups) for the first page: the source, then results."""
    status, media_id, tiles = _ranked(path)
    if media_id is None:
        return status, []
    return status, _source_group(media_id) + group_tiles(tiles[:limit], RESULTS_LABEL)


def similar_lazy(path, offset, limit):
    """A later page. The lazy loader's offset counts the source tile too."""
    _status, _media_id, tiles = _ranked(path)
    start = max(0, offset - 1)
    return group_tiles(tiles[start:start + limit], RESULTS_LABEL)
