"""View Similar: media ranked by how much they look like one
photo or video, using the stored SigLIP 2 embeddings."""
from backend.gallery import group_tiles
from database import db, photos, stack_store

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


def _ranked(media_id):
    """(status, the photo looked for or None, ranked tiles)."""
    from analyzer import semantic_index
    photo = photos.find(media_id)
    if photo is None:
        return NOT_IN_LIBRARY, None, []
    model = _model()
    if model is None:
        return SEARCH_OFF, photo, []
    _ids, _secs, matrix = db.load_media_embeddings(photo.id, model)
    if matrix is None or not len(matrix):
        return NOT_INDEXED, photo, []
    exclude = {photo.id} | set(stack_store.stack_mates(photo.id)) | photos.not_shown()
    ids = semantic_index.index.similar(model, matrix, exclude)
    return None, photo, stack_store.fold_ids(ids)


def _source_group(photo):
    others = [m for m in stack_store.stack_members(photo.id) if m["id"] != photo.id]
    tile = {"id": photo.id, "name": photo.name, "video": photo.video, "modified": photo.modified, "stack": others}
    return group_tiles([tile], SOURCE_LABEL)


def similar_page(media_id, limit=50):
    """(status, groups) for the first page: the source, then results."""
    status, photo, tiles = _ranked(media_id)
    if photo is None:
        return status, []
    return status, _source_group(photo) + group_tiles(tiles[:limit], RESULTS_LABEL)


def similar_lazy(media_id, offset, limit):
    """A later page. The lazy loader's offset counts the source tile too."""
    _status, _photo, tiles = _ranked(media_id)
    start = max(0, offset - 1)
    return group_tiles(tiles[start:start + limit], RESULTS_LABEL)
