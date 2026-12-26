"""Stacks: links between media that are the same shot, the stacks they
form, and folding stacks for gallery pages.

Every write runs in one BEGIN IMMEDIATE transaction and rebuilds the affected
stacks inside it, so a stack never reflects half of a change.
"""
import numpy as np

from analyzer.media_frames import is_video_path
from analyzer.stack_groups import build_groups
from database import db, folders, photos

AUTO_KINDS = ("copy", "burst")


def _pair(a, b):
    return (a, b) if a < b else (b, a)


def _marks(values):
    return ",".join("?" * len(values))


def _chunks(values):
    values = list(values)
    for start in range(0, len(values), db.ID_CHUNK):
        yield values[start:start + db.ID_CHUNK]


def _existing(conn, ids):
    found = set()
    for chunk in _chunks(ids):
        found.update(row[0] for row in conn.execute(
            f"SELECT ID FROM Media WHERE ID IN ({_marks(chunk)})", chunk))
    return found


def _mates(conn, media_id):
    row = conn.execute("SELECT Stack_ID FROM Media WHERE ID = ?", (media_id,)).fetchone()
    if row is None or row[0] is None:
        return []
    return [r[0] for r in conn.execute(
        "SELECT ID FROM Media WHERE Stack_ID = ? AND ID != ?", (row[0], media_id))]


def _closure(conn, seeds):
    """Every media connected to `seeds` through copy, burst, or together links."""
    seen = set(seeds)
    frontier = list(seeds)
    while frontier:
        chunk, frontier = frontier[:db.ID_CHUNK // 2], frontier[db.ID_CHUNK // 2:]
        rows = conn.execute(
            f"SELECT Media_A, Media_B FROM StackLink WHERE Kind != 'apart' "
            f"AND (Media_A IN ({_marks(chunk)}) OR Media_B IN ({_marks(chunk)}))", chunk + chunk)
        for a, b in rows:
            for m in (a, b):
                if m not in seen:
                    seen.add(m)
                    frontier.append(m)
    return seen


def _rebuild(conn, seeds):
    """Recompute Stack_ID for everything connected to `seeds`. Runs inside the
    caller's transaction."""
    nodes = _existing(conn, _closure(conn, seeds))
    links, apart = [], []
    for chunk in _chunks(nodes):
        marks = _marks(chunk)
        for a, b, kind, score in conn.execute(
                f"SELECT Media_A, Media_B, Kind, Score FROM StackLink "
                f"WHERE Media_A IN ({marks}) OR Media_B IN ({marks})", chunk + chunk):
            if a in nodes and b in nodes:
                (apart.append((a, b)) if kind == "apart" else links.append((a, b, kind, score)))
    groups = build_groups(nodes, links, apart)
    conn.executemany("UPDATE Media SET Stack_ID = ? WHERE ID = ?",
                      [(groups.get(n), n) for n in nodes])


def rebuild(media_ids):
    conn = db._connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        _rebuild(conn, set(media_ids))
        conn.commit()
    finally:
        conn.close()


def delete_media(media_ids):
    """Delete media rows and rebuild what is left of their stacks, in one
    transaction. The cascade removes their links, embeddings, and XREF rows.
    Returns how many rows were deleted."""
    ids = list(media_ids)
    if not ids:
        return 0
    conn = db._connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        former_mates = set()
        for media_id in ids:
            former_mates.update(_mates(conn, media_id))
        deleted = 0
        for chunk in _chunks(ids):
            deleted += conn.execute(f"DELETE FROM Media WHERE ID IN ({_marks(chunk)})", chunk).rowcount
        former_mates -= set(ids)
        if former_mates:
            # What is left of a stack may split once the links are gone.
            _rebuild(conn, former_mates)
        conn.commit()
        return deleted
    finally:
        conn.close()


def replace_auto_links(media_id, links, model):
    """Replace one media's automatic links and rebuild its stacks.

    Replaces its copy links, and its burst links for `model` only: burst
    links from another model stay until maintenance drops them once the
    library is re-embedded. `model` None means no embeddings were used.
    Returns False when the media no longer exists.
    """
    conn = db._connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if not _existing(conn, [media_id]):
            return False
        others = _existing(conn, {other for other, _kind, _score in links}) - {media_id}
        seeds = {media_id} | set(_mates(conn, media_id)) | others
        conn.execute("DELETE FROM StackLink WHERE Kind = 'copy' AND (Media_A = ? OR Media_B = ?)",
                     (media_id, media_id))
        if model is not None:
            conn.execute("DELETE FROM StackLink WHERE Kind = 'burst' AND Model = ? "
                         "AND (Media_A = ? OR Media_B = ?)", (model, media_id, media_id))
        rows = []
        for other, kind, score in links:
            if other in others:
                a, b = _pair(media_id, other)
                rows.append((a, b, kind, float(score), model if kind == "burst" else None))
        conn.executemany("INSERT OR REPLACE INTO StackLink (Media_A, Media_B, Kind, Score, Model) "
                         "VALUES (?, ?, ?, ?, ?)", rows)
        conn.execute("UPDATE Media SET Stack_Linked = ? WHERE ID = ?", (model or "", media_id))
        _rebuild(conn, seeds)
        conn.commit()
        return True
    finally:
        conn.close()


def stack_together(media_ids):
    """The user stacks these media: together links, and no apart among them."""
    conn = db._connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        ids = sorted(_existing(conn, set(media_ids)))
        if len(ids) < 2:
            raise ValueError("Pick at least two photos that are still in the library.")
        seeds = set(ids)
        for m in ids:
            seeds.update(_mates(conn, m))
        pairs = [(a, b) for i, a in enumerate(ids) for b in ids[i + 1:]]
        conn.executemany("DELETE FROM StackLink WHERE Kind = 'apart' AND Media_A = ? AND Media_B = ?", pairs)
        first = ids[0]
        conn.executemany("INSERT OR REPLACE INTO StackLink (Media_A, Media_B, Kind) VALUES (?, ?, 'together')",
                         [(first, other) for other in ids[1:]])
        _rebuild(conn, seeds)
        conn.commit()
    finally:
        conn.close()


def _separate(media_id, every_pair):
    conn = db._connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        mates = _mates(conn, media_id)
        if not mates:
            return False
        members = sorted([media_id] + mates)
        seeds = set(members)
        if every_pair:
            pairs = [(a, b) for i, a in enumerate(members) for b in members[i + 1:]]
        else:
            # Stack these links members as a star from the lowest id, so the
            # removed photo may be the hub. Chain its former together
            # partners to each other so they stay stacked without it.
            partners = sorted({b if a == media_id else a for a, b in conn.execute(
                "SELECT Media_A, Media_B FROM StackLink WHERE Kind = 'together' "
                "AND (Media_A = ? OR Media_B = ?)", (media_id, media_id))})
            # media_id leaves every one of its together links, not only its
            # current mates: an apart link may already keep some partners
            # out of its stack, and leaving that link in place would let
            # them reconnect once media_id is no longer blocking it.
            pairs = [_pair(media_id, other) for other in sorted(set(mates) | set(partners))]
            seeds |= set(partners)
            # An apart link may keep a together partner out of this stack
            # already; chain only the partners that are still current mates.
            partners = sorted(set(partners) & set(mates))
            if len(partners) > 1:
                conn.executemany(
                    "INSERT OR IGNORE INTO StackLink (Media_A, Media_B, Kind) VALUES (?, ?, 'together')",
                    [(partners[0], other) for other in partners[1:]])
        conn.executemany("DELETE FROM StackLink WHERE Kind = 'together' AND Media_A = ? AND Media_B = ?", pairs)
        conn.executemany("INSERT OR REPLACE INTO StackLink (Media_A, Media_B, Kind) VALUES (?, ?, 'apart')", pairs)
        _rebuild(conn, seeds)
        conn.commit()
        return True
    finally:
        conn.close()


def remove_from_stack(media_id):
    """Take one media out of its stack for good. False when it is in none."""
    return _separate(media_id, every_pair=False)


def unstack_all(media_id):
    """Separate every member of this media's stack from each other."""
    return _separate(media_id, every_pair=True)


def stack_mates(media_id):
    conn = db._connect()
    try:
        return _mates(conn, media_id)
    finally:
        conn.close()


def media_info(media_id):
    conn = db._connect()
    try:
        row = conn.execute("SELECT Path, Modified, Perceptual_Hash FROM Media WHERE ID = ?",
                           (media_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {"path": row[0], "modified": row[1], "hash": row[2]}


def photo_hashes():
    conn = db._connect()
    try:
        rows = conn.execute("SELECT ID, Perceptual_Hash FROM Media WHERE Perceptual_Hash IS NOT NULL").fetchall()
    finally:
        conn.close()
    if not rows:
        return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64)
    ids, hashes = zip(*rows)
    return np.array(ids, dtype=np.int64), np.array(hashes, dtype=np.int64)


def media_near_time(modified, seconds, exclude):
    conn = db._connect()
    try:
        return [(r[0], r[1]) for r in conn.execute(
            "SELECT ID, Path FROM Media WHERE Modified BETWEEN ? AND ? AND ID != ?",
            (modified - seconds, modified + seconds, exclude))]
    finally:
        conn.close()


def videos_with_frame_count(model, count, exclude):
    """(ID, path) of media other than `exclude` with exactly `count`
    embedded frames for `model`. The caller keeps only videos (by path)."""
    conn = db._connect()
    try:
        return [(r[0], r[1]) for r in conn.execute(
            "SELECT E.Media_ID_FKey, Media.Path FROM MediaEmbedding E "
            "JOIN Media ON Media.ID = E.Media_ID_FKey "
            "WHERE E.Model = ? AND E.Media_ID_FKey != ? "
            "GROUP BY E.Media_ID_FKey HAVING COUNT(*) = ?", (model, exclude, count))]
    finally:
        conn.close()


def frames_for(media_ids, model):
    """{media id: (frames x dim) float32 matrix, ordered by frame time} for
    `model`, loaded in one query per chunk of ids."""
    found = {}
    conn = db._connect()
    try:
        for chunk in _chunks(media_ids):
            for media_id, vector in conn.execute(
                    f"SELECT Media_ID_FKey, Vector FROM MediaEmbedding WHERE Model = ? "
                    f"AND Media_ID_FKey IN ({_marks(chunk)}) ORDER BY Media_ID_FKey, Frame_Sec",
                    [model] + chunk):
                found.setdefault(media_id, []).append(db.unpack_vector(vector))
    finally:
        conn.close()
    return {m: np.stack(v).astype(np.float32) for m, v in found.items()}


def set_hash(media_id, value):
    conn = db._connect()
    try:
        conn.execute("UPDATE Media SET Perceptual_Hash = ? WHERE ID = ?", (value, media_id))
        conn.commit()
    finally:
        conn.close()


def photos_missing_hash(limit):
    """(number, path) of photos whose files can be opened now."""
    reachable, values = folders.reachable()
    conn = db._connect()
    try:
        rows = conn.execute(f"SELECT ID, Path FROM Media WHERE Perceptual_Hash IS NULL AND {reachable} ORDER BY ID",
                            values).fetchall()
    finally:
        conn.close()
    photos = [(r[0], r[1]) for r in rows if not is_video_path(r[1])]
    return photos[:limit]


def mark_unlinked(media_id):
    """Clear one media's Stack_Linked, so maintenance treats it as never
    linked and relinks it once the image tower is ready or has failed."""
    conn = db._connect()
    try:
        conn.execute("UPDATE Media SET Stack_Linked = NULL WHERE ID = ?", (media_id,))
        conn.commit()
    finally:
        conn.close()


def media_needing_link(model, library_ready, limit):
    """Media to (re)link: never linked; and after a model change, once the
    library is re-embedded, media last linked with another model that now
    has embeddings for `model`. Photos still waiting for a hash are left to
    the hashing pass, which links them itself."""
    conn = db._connect()
    try:
        never = conn.execute(
            "SELECT ID, Path, Perceptual_Hash FROM Media WHERE Stack_Linked IS NULL ORDER BY ID").fetchall()
        stale = []
        if model is not None and library_ready:
            stale = conn.execute(
                "SELECT ID FROM Media WHERE Stack_Linked IS NOT NULL AND Stack_Linked != ? "
                "AND EXISTS (SELECT 1 FROM MediaEmbedding E WHERE E.Media_ID_FKey = Media.ID AND E.Model = ?) "
                "ORDER BY ID LIMIT ?", (model, model, limit)).fetchall()
    finally:
        conn.close()
    ready = [r[0] for r in never if r[2] is not None or is_video_path(r[1])]
    return (ready + [r[0] for r in stale])[:limit]


def drop_burst_links_except(model):
    """Delete burst links from other models and rebuild what they touched.

    A read-only existence check runs first, so an idle round with nothing to
    drop returns without taking the write lock.
    """
    conn = db._connect()
    try:
        exists = conn.execute(
            "SELECT 1 FROM StackLink WHERE Kind = 'burst' AND Model IS NOT ? LIMIT 1", (model,)).fetchone()
        if not exists:
            return 0
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute("SELECT Media_A, Media_B FROM StackLink WHERE Kind = 'burst' AND Model IS NOT ?",
                            (model,)).fetchall()
        if not rows:
            return 0
        touched = {m for pair in rows for m in pair}
        conn.execute("DELETE FROM StackLink WHERE Kind = 'burst' AND Model IS NOT ?", (model,))
        _rebuild(conn, touched)
        conn.commit()
        return len(rows)
    finally:
        conn.close()


def _member(media_id, path, name):
    return {"id": media_id, "name": photos.shown_name(path, name), "video": is_video_path(path)}


def stack_members(media_id):
    """The shown members of this media's stack, earliest first; only itself
    when it is not stacked, or out of view."""
    conn = db._connect()
    try:
        row = conn.execute("SELECT Path, Shown_Name, Stack_ID FROM Media WHERE ID = ?", (media_id,)).fetchone()
        if row is None:
            return []
        members = [_member(*r) for r in conn.execute(
            "SELECT ID, Path, Shown_Name FROM ShownMedia WHERE Stack_ID = ? ORDER BY Modified, ID", (row[2],))]
        return members if any(m["id"] == media_id for m in members) else [_member(media_id, row[0], row[1])]
    finally:
        conn.close()


ORDERS = {
    "gallery": "Modified DESC, K DESC",
    "score": "Best DESC, Modified DESC, K DESC",
}


def _fold_sql(ctes, view_select):
    # fold_ prefixes keep these names clear of the CTEs a caller passes in
    # `ctes`, such as the tag search's `ranked`.
    head = ctes.rstrip() + ",\n" if ctes.strip() else "WITH "
    return head + f"""
        fold_view AS ({view_select}),
        fold_keyed AS (
            SELECT fold_view.Media_ID, Media.Path, Media.Shown_Name, fold_view.Modified, fold_view.Score,
                   COALESCE(Media.Stack_ID, -fold_view.Media_ID) AS K
            FROM fold_view JOIN ShownMedia AS Media ON Media.ID = fold_view.Media_ID
        ),
        fold_ranked AS (
            SELECT fold_keyed.*,
                   ROW_NUMBER() OVER (PARTITION BY K ORDER BY Modified, Media_ID) AS Rn,
                   MAX(Score) OVER (PARTITION BY K) AS Best
            FROM fold_keyed
        )
    """


def fold_page(view_select, values, order="gallery", limit=-1, offset=0, ctes=""):
    """One page of tiles for a view.

    view_select yields Media_ID, Modified, Score with each media at most
    once; what is out of view is left out here. A stack folds only the members the view contains; its tile
    shows the earliest of them. Paging counts tiles. limit -1 means all.
    """
    base = _fold_sql(ctes, view_select)
    conn = db._connect()
    try:
        tiles = conn.execute(
            base + f"SELECT K, Media_ID, Path, Shown_Name, Modified FROM fold_ranked WHERE Rn = 1 "
                   f"ORDER BY {ORDERS[order]} LIMIT ? OFFSET ?",
            list(values) + [limit, offset]).fetchall()
        stacked = [tile[0] for tile in tiles if tile[0] > 0]
        others = {}
        for chunk in _chunks(stacked):
            for k, media_id, path, name in conn.execute(
                    base + f"SELECT K, Media_ID, Path, Shown_Name FROM fold_ranked "
                           f"WHERE Rn > 1 AND K IN ({_marks(chunk)}) ORDER BY K, Rn",
                    list(values) + chunk):
                others.setdefault(k, []).append(_member(media_id, path, name))
    finally:
        conn.close()
    return [{**_member(media_id, path, name), "modified": modified, "stack": others.get(k, [])}
            for k, media_id, path, name, modified in tiles]


def count_tiles(view_select, values, ctes=""):
    conn = db._connect()
    try:
        return conn.execute(_fold_sql(ctes, view_select) + "SELECT COUNT(DISTINCT K) FROM fold_keyed",
                            list(values)).fetchone()[0]
    finally:
        conn.close()


def _rows_for(ids):
    ids = set(ids)
    if not ids:
        return {}
    conn = db._connect()
    try:
        rows = {}
        for chunk in _chunks(ids):
            for media_id, path, name, modified, stack_id in conn.execute(
                    f"SELECT ID, Path, Shown_Name, Modified, Stack_ID FROM ShownMedia WHERE ID IN ({_marks(chunk)})", chunk):
                rows[media_id] = (path, name, modified, stack_id)
        return rows
    finally:
        conn.close()


def stack_keys(ids):
    return {(sid if sid is not None else -i) for i, (_path, _name, _modified, sid) in _rows_for(ids).items()}


def fold_ids(ids, exclude_keys=()):
    """Tiles for a ranked list of media ids, best first. A stack appears once,
    at its best-ranked member, shown by its earliest listed member."""
    rows = _rows_for(ids)
    excluded = set(exclude_keys)
    order, members = [], {}
    for media_id in ids:
        if media_id not in rows:
            continue
        path, name, modified, stack_id = rows[media_id]
        key = stack_id if stack_id is not None else -media_id
        if key in excluded:
            continue
        if key not in members:
            members[key] = []
            order.append(key)
        members[key].append((modified, media_id, path, name))
    tiles = []
    for key in order:
        group = sorted(members[key], key=lambda member: member[:2])
        tiles.append({**_member(*group[0][1:]), "modified": group[0][0],
                      "stack": [_member(*member[1:]) for member in group[1:]]})
    return tiles
