import sqlite3
import threading

import numpy as np
import pytest

from analyzer import media_frames, stacking
from conftest import at
from database import db, folders, stack_store

MODEL = "test-model"


@pytest.fixture
def scratch_db(tmp_path, monkeypatch):
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "metadata.db"))
    monkeypatch.setattr(stacking, "_failed_hash_ids", set())
    # Description search off unless a test turns it on, whatever the local
    # settings say: linking waits while an enabled image tower loads.
    from analyzer import embeddings
    monkeypatch.setattr(embeddings, "active_model_name", lambda: None)
    db.init_db()
    folders.add(media_dir)
    return media_dir


def picture():
    """A smooth test picture: pHash is meant for real images, not noise."""
    import cv2
    image = np.full((240, 320, 3), 40, dtype=np.uint8)
    cv2.rectangle(image, (20, 30), (150, 200), (200, 120, 40), -1)
    cv2.circle(image, (230, 110), 60, (40, 180, 220), -1)
    cv2.line(image, (0, 239), (319, 0), (255, 255, 255), 6)
    return image


def add(name, modified=1000.0, phash=None, vectors=None):
    conn = sqlite3.connect(db.DB_PATH)
    cur = conn.execute("INSERT INTO Media (Path, Modified, Size, Perceptual_Hash) VALUES (?, ?, 1, ?)",
                       (at(name), modified, phash))
    conn.commit()
    media_id = cur.lastrowid
    conn.close()
    if vectors is not None:
        db.store_embeddings_by_id(media_id, MODEL, [(float(i * 5), v) for i, v in enumerate(vectors)])
    return media_id


def unit(*values):
    v = np.array(values, dtype=np.float32)
    return v / np.linalg.norm(v)


def stack_of(media_id):
    conn = sqlite3.connect(db.DB_PATH)
    value = conn.execute("SELECT Stack_ID FROM Media WHERE ID = ?", (media_id,)).fetchone()[0]
    conn.close()
    return value


def test_phash_is_stable_for_a_resized_copy():
    import cv2
    image = picture()
    small = cv2.resize(image, (160, 120))
    distance = stacking.hamming_many(stacking.phash(image), [stacking.phash(small)])[0]
    assert distance <= stacking.COPY_MAX_DISTANCE


def test_hamming_counts_differing_bits_with_signed_values():
    assert stacking.hamming_many(0, [0, 1, 3, -1]).tolist() == [0, 1, 2, 64]


def test_phash_is_thread_safe():
    """Hashing the same picture from several threads concurrently must give
    the same value as hashing it single-threaded: a shared PHash instance
    written from multiple threads without the GIL would risk a data race."""
    image = picture()
    expected = stacking.phash(image)
    results = [None] * 16

    def worker(i):
        results[i] = stacking.phash(image)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(len(results))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == [expected] * len(results)


def test_phash_falls_back_to_a_per_thread_instance_when_the_free_function_is_absent(monkeypatch):
    """When cv2.img_hash.pHash is not available (an older opencv-contrib
    build), phash() must fall back to a threading.local PHash instance and
    still produce the same digest as the free function for the same picture."""
    image = picture()
    expected = stacking.phash(image)

    monkeypatch.setattr(stacking, "_PHASH_FUNC", None)
    monkeypatch.setattr(stacking, "_thread_hasher", threading.local())
    assert stacking.phash(image) == expected


def test_video_extensions_recognized_even_without_mimetypes():
    assert media_frames.is_video_path("clip.mkv") is True
    assert media_frames.is_video_path("clip.m4v") is True
    assert media_frames.is_video_path("photo.jpg") is False
    assert stacking.is_video("clip.mkv") is True
    assert stacking.is_video("photo.jpg") is False


def test_copies_link_at_any_time_gap(scratch_db):
    a = add("a.jpg", 1000.0, phash=0b1011)
    b = add("b.jpg", 9_000_000.0, phash=0b1010)
    assert stacking.link_media(b, None)
    assert stack_of(a) == stack_of(b) == a


def test_distant_hashes_do_not_link(scratch_db):
    a = add("a.jpg", phash=0)
    b = add("b.jpg", phash=(1 << 40) - 1)
    stacking.link_media(b, None)
    assert stack_of(b) is None


def test_bursts_link_inside_the_time_gap_only(scratch_db):
    near = unit(1, 0.05, 0)
    a = add("a.jpg", 1000.0, vectors=[unit(1, 0, 0)])
    b = add("b.jpg", 1000.0 + stacking.BURST_MAX_SECONDS, vectors=[near])
    c = add("c.jpg", 1000.0 - stacking.BURST_MAX_SECONDS - 1.0, vectors=[near])
    stacking.link_media(b, MODEL)
    stacking.link_media(c, MODEL)
    assert stack_of(a) == stack_of(b) == a
    assert stack_of(c) is None


def test_a_different_shot_inside_the_gap_does_not_link(scratch_db):
    a = add("a.jpg", 1000.0, vectors=[unit(1, 0, 0)])
    b = add("b.jpg", 1002.0, vectors=[unit(0, 1, 0)])
    stacking.link_media(b, MODEL)
    assert stack_of(b) is None


def test_videos_link_only_to_videos_with_matching_frames(scratch_db):
    frames = [unit(1, 0, 0), unit(0, 1, 0)]
    a = add("a.mp4", 1000.0, vectors=frames)
    b = add("b.mp4", 5_000_000.0, vectors=frames)
    photo = add("p.jpg", 1000.0, vectors=[frames[0]])
    stacking.link_media(b, MODEL)
    stacking.link_media(photo, MODEL)
    assert stack_of(a) == stack_of(b) == a
    assert stack_of(photo) is None


def test_without_a_model_existing_bursts_stay(scratch_db):
    a = add("a.jpg", 1000.0, vectors=[unit(1, 0, 0)])
    b = add("b.jpg", 1001.0, vectors=[unit(1, 0.05, 0)])
    stacking.link_media(b, MODEL)
    stacking.link_media(b, None)
    assert stack_of(b) == a


def test_hash_only_copy_candidate_needs_embedding_agreement_when_model_given(scratch_db):
    """Two unrelated photos a month apart can still land within
    COPY_MAX_DISTANCE by pHash (an unrelated pair can be as close as
    Hamming 10). When a model is loaded and both media have an
    embedding for it, a near-equal hash must also agree by embedding cosine
    before it becomes a copy link."""
    a = add("a.jpg", 1000.0, phash=0b1011, vectors=[unit(1, 0, 0)])
    b = add("b.jpg", 9_000_000.0, phash=0b1010, vectors=[unit(0, 1, 0)])
    stacking.link_media(b, MODEL)
    assert stack_of(b) is None


def test_hash_only_copy_candidate_links_without_a_model_even_with_orthogonal_embeddings(scratch_db):
    """With description search off (no model loaded), the hash-only rule
    still applies: no regression from the embedding check."""
    a = add("a.jpg", 1000.0, phash=0b1011, vectors=[unit(1, 0, 0)])
    b = add("b.jpg", 9_000_000.0, phash=0b1010, vectors=[unit(0, 1, 0)])
    stacking.link_media(b, None)
    assert stack_of(a) == stack_of(b) == a


def test_hash_and_embedding_agreement_links_as_copy_at_a_large_time_gap(scratch_db):
    a = add("a.jpg", 1000.0, phash=0b1011, vectors=[unit(1, 0, 0)])
    b = add("b.jpg", 9_000_000.0, phash=0b1010, vectors=[unit(1, 0.001, 0)])
    stacking.link_media(b, MODEL)
    assert stack_of(a) == stack_of(b) == a


def test_hash_only_copy_links_when_the_current_media_has_no_embedding_for_the_candidate(scratch_db):
    """Model given, near-equal hashes. The current media (b) has an
    embedding for the model, but the candidate (a) has none, so there is
    nothing to confirm by cosine: the hash-only link must still be made."""
    a = add("a.jpg", 1000.0, phash=0b1011)
    b = add("b.jpg", 9_000_000.0, phash=0b1010, vectors=[unit(1, 0, 0)])
    stacking.link_media(b, MODEL)
    assert stack_of(a) == stack_of(b) == a


def test_hash_only_copy_links_when_the_candidate_has_no_embedding_for_the_current_media(scratch_db):
    """Model given, near-equal hashes. The candidate (a) has an embedding
    for the model, but the current media (b) has none, so there is nothing
    to confirm by cosine: the hash-only link must still be made."""
    a = add("a.jpg", 1000.0, phash=0b1011, vectors=[unit(1, 0, 0)])
    b = add("b.jpg", 9_000_000.0, phash=0b1010)
    stacking.link_media(b, MODEL)
    assert stack_of(a) == stack_of(b) == a


def test_maintain_hashes_and_links_existing_photos(scratch_db, monkeypatch):
    import cv2
    image = picture()
    cv2.imwrite(str(scratch_db / "a.png"), image)
    cv2.imwrite(str(scratch_db / "b.png"), cv2.resize(image, (160, 120)))
    a, b = add("a.png"), add("b.png", 5000.0)
    monkeypatch.setattr(stacking, "current_model", lambda: None)
    assert stacking.maintain(library_ready=False) >= 2
    assert stack_of(a) == stack_of(b) == a


def test_maintain_skips_an_unreadable_photo_after_one_try(scratch_db, monkeypatch):
    (scratch_db / "bad.jpg").write_bytes(b"not an image")
    add("bad.jpg")
    monkeypatch.setattr(stacking, "current_model", lambda: None)
    calls = []
    real = stacking.load_oriented_bgr
    monkeypatch.setattr(stacking, "load_oriented_bgr", lambda p: calls.append(p) or real(p))
    stacking.maintain(False)
    stacking.maintain(False)
    assert len(calls) == 1


def test_model_change_relinks_then_drops_old_bursts(scratch_db, monkeypatch):
    # Hashes far apart, so the hashing pass leaves them alone.
    a = add("a.jpg", 1000.0, phash=0, vectors=[unit(1, 0, 0)])
    b = add("b.jpg", 1001.0, phash=(1 << 40) - 1, vectors=[unit(1, 0.05, 0)])
    # a's own call must run first: replace_auto_links deletes every burst row
    # touching its media id under this model before inserting, so calling it
    # after b's would erase the pair this setup is establishing.
    stack_store.replace_auto_links(a, [], "old-model")
    stack_store.replace_auto_links(b, [(a, "burst", 0.99)], "old-model")
    monkeypatch.setattr(stacking, "current_model", lambda: MODEL)
    # Not ready yet: the old stack stays.
    stacking.maintain(library_ready=False)
    assert stack_of(b) == a
    # Ready: relinked under the new model, old links dropped, still stacked.
    stacking.maintain(library_ready=True)
    stacking.maintain(library_ready=True)
    conn = sqlite3.connect(db.DB_PATH)
    models = {row[0] for row in conn.execute("SELECT Model FROM StackLink WHERE Kind = 'burst'")}
    conn.close()
    assert models == {MODEL}
    assert stack_of(b) == a


def test_insert_metadata_stores_the_hash(scratch_db):
    (scratch_db / "h.jpg").write_bytes(b"x" * 2048)
    db.insert_metadata(str(scratch_db / "h.jpg"),
                       {"objects": {}, "object_model": "yoloe-26s", "perceptual_hash": -5})
    assert stack_store.media_info(db.media_id_for_path(at("h.jpg")))["hash"] == -5


def test_a_short_video_makes_no_per_photo_lookups(scratch_db, monkeypatch):
    """A one-frame video matches the frame count of every photo. The photos
    must be filtered out before any per-candidate work, and the remaining
    videos' frames loaded together."""
    for i in range(300):
        add(f"p{i}.jpg", 1000.0 + i * 100, vectors=[unit(1, 0, i + 1)])
    other = add("other.mp4", 5.0, vectors=[unit(0, 1, 0.01)])
    v = add("v.mp4", 1.0, vectors=[unit(0, 1, 0)])
    calls = []
    for module, name in ((stack_store, "media_info"), (db, "load_media_embeddings"), (db, "_connect")):
        real = getattr(module, name)
        monkeypatch.setattr(module, name, lambda *a, _real=real, _name=name: calls.append(_name) or _real(*a))
    links = stacking.find_links(v, MODEL)
    assert [other_id for other_id, _kind, _score in links] == [other]
    assert len(calls) < 10, calls


def linked_marker(media_id):
    conn = sqlite3.connect(db.DB_PATH)
    value = conn.execute("SELECT Stack_Linked FROM Media WHERE ID = ?", (media_id,)).fetchone()[0]
    conn.close()
    return value


def tower(monkeypatch, enabled, loaded, failed=False):
    from analyzer import embeddings
    monkeypatch.setattr(embeddings, "active_model_name", lambda: MODEL if enabled else None)
    monkeypatch.setattr(embeddings, "image_model_failure", lambda: RuntimeError("no") if failed else None)
    monkeypatch.setattr(stacking, "current_model", lambda: MODEL if loaded else None)


def test_maintain_waits_for_the_image_tower_then_links(scratch_db, monkeypatch):
    """While description search is on but its image tower is loading, a
    hash-only copy link would skip the cosine guard. Maintenance waits, and
    links once the tower is ready."""
    a = add("a.jpg", 1000.0, phash=0b1011, vectors=[unit(1, 0, 0)])
    b = add("b.jpg", 9_000_000.0, phash=0b1010, vectors=[unit(1, 0.001, 0)])
    c = add("c.jpg", 9_500_000.0, phash=0b1000, vectors=[unit(0, 1, 0)])
    tower(monkeypatch, enabled=True, loaded=False)
    assert stacking.maintain(library_ready=False) == 0
    assert [stack_of(m) for m in (a, b, c)] == [None, None, None]
    assert linked_marker(b) is None
    tower(monkeypatch, enabled=True, loaded=True)
    stacking.maintain(library_ready=True)
    assert stack_of(a) == stack_of(b) == a
    # c's hash is near but its picture is not: the cosine guard held.
    assert stack_of(c) is None


def test_analysis_link_waits_for_the_image_tower(scratch_db, monkeypatch):
    """process_file links with the loaded model. While the tower loads it
    skips linking; the indexer links the photo once it embeds it."""
    a = add("a.jpg", 1000.0, phash=0b1011, vectors=[unit(1, 0, 0)])
    b = add("b.jpg", 9_000_000.0, phash=0b1010)
    tower(monkeypatch, enabled=True, loaded=False)
    stacking.link_media(b)
    assert stack_of(b) is None and linked_marker(b) is None
    # The indexer embeds b (unrelated picture) and links it with the model.
    db.store_embeddings_by_id(b, MODEL, [(0.0, unit(0, 1, 0))])
    stacking.link_media(b, MODEL)
    assert stack_of(b) is None and linked_marker(b) == MODEL


def test_linking_is_hash_only_when_search_is_off_or_the_tower_failed(scratch_db, monkeypatch):
    a = add("a.jpg", 1000.0, phash=0b1011)
    b = add("b.jpg", 9_000_000.0, phash=0b1010)
    tower(monkeypatch, enabled=False, loaded=False)
    stacking.link_media(b)
    assert stack_of(a) == stack_of(b) == a
    c = add("c.jpg", 1000.0, phash=(1 << 40) - 1)
    d = add("d.jpg", 9_000_000.0, phash=(1 << 40) - 2)
    tower(monkeypatch, enabled=True, loaded=False, failed=True)
    stacking.maintain(library_ready=False)
    assert stack_of(c) == stack_of(d) is not None


def test_pending_tower_skips_relink_of_reanalysed_media_forever(scratch_db, monkeypatch):
    """An existing, already linked photo is analysed again while the tower
    loads: link_media skips and must not leave the old Stack_Linked in
    place, so maintenance relinks it once the tower is ready or has failed."""
    a = add("a.jpg", 1000.0, phash=0b1011)
    b = add("b.jpg", 9_000_000.0, phash=(1 << 40) - 1)
    stacking.link_media(a)
    stacking.link_media(b)
    assert stack_of(a) is None
    # Re-analysis gives b a hash near a's.
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute("UPDATE Media SET Perceptual_Hash = ? WHERE ID = ?", (0b1010, b))
    conn.commit()
    conn.close()
    tower(monkeypatch, enabled=True, loaded=False)
    assert stacking.link_media(b) is False
    # Tower fails later: maintenance falls back to hash only.
    tower(monkeypatch, enabled=True, loaded=False, failed=True)
    stacking.maintain(library_ready=False)
    assert stack_of(b) == a, "b never relinked"
