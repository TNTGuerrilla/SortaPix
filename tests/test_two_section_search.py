"""Two-section search, with the tag and description halves faked."""
import pytest

from backend import search


def tiles(paths):
    return [{"path": p, "modified": 0.0, "stack": []} for p in paths]


def fake_tags(monkeypatch, tagged, ids=None):
    """Page the tag half from a list, the way the database pages it."""
    calls = {"pages": []}
    monkeypatch.setattr(search, "tag_count", lambda q: len(tagged))

    def page(q, limit, offset):
        calls["pages"].append((limit, offset))
        return tiles(tagged[offset:offset + limit])

    monkeypatch.setattr(search, "tag_results", page)
    monkeypatch.setattr(search, "tag_ids", lambda q: set(ids if ids is not None else range(len(tagged))))
    return calls


@pytest.fixture(autouse=True)
def no_real_text_tower(monkeypatch):
    """No test here may start loading the real text tower."""
    from analyzer import embeddings

    monkeypatch.setattr(embeddings, "start_text_model", lambda: None)


@pytest.fixture
def halves(monkeypatch):
    calls = fake_tags(monkeypatch, ["t1.jpg", "t2.jpg"], ids={1, 2})
    calls["description"] = 0

    def fake_description(q, exclude_ids):
        calls["description"] += 1
        calls["exclude"] = exclude_ids
        return tiles(["d1.jpg", "d2.jpg", "d3.jpg"])

    monkeypatch.setattr(search, "description_results", fake_description)
    return calls


def test_tagged_then_looks_like(halves):
    assert search.combined_search("dog", 50, 0) == [
        {"date": "Tagged", "paths": ["t1.jpg", "t2.jpg"], "stacks": {}},
        {"date": "Looks like", "paths": ["d1.jpg", "d2.jpg", "d3.jpg"], "stacks": {}},
    ]
    assert halves["exclude"] == {1, 2}


def test_pages_run_across_both_sections(halves):
    assert search.combined_search("dog", 2, 1) == [
        {"date": "Tagged", "paths": ["t2.jpg"], "stacks": {}},
        {"date": "Looks like", "paths": ["d1.jpg"], "stacks": {}},
    ]
    assert search.combined_search("dog", 10, 4) == [{"date": "Looks like", "paths": ["d3.jpg"], "stacks": {}}]
    assert search.combined_search("dog", 10, 99) == []


def test_a_page_inside_tagged_does_not_run_description_search(halves):
    assert search.combined_search("dog", 1, 0) == [{"date": "Tagged", "paths": ["t1.jpg"], "stacks": {}}]
    assert search.combined_search("dog", 1, 1) == [{"date": "Tagged", "paths": ["t2.jpg"], "stacks": {}}]
    assert halves["description"] == 0


def test_tagged_pages_come_from_the_database_not_a_fixed_list(monkeypatch):
    """Tagged is paged, not fetched whole under a fixed cap that hides the rest."""
    tagged = [f"t{i}.jpg" for i in range(1500)]
    calls = fake_tags(monkeypatch, tagged)
    monkeypatch.setattr(search, "description_results", lambda q, exclude_ids: [])
    assert search.combined_search("dog", 50, 1400) == [{"date": "Tagged", "paths": tagged[1400:1450], "stacks": {}}]
    assert calls["pages"] == [(50, 1400)]


def test_backslashes_are_normalized(monkeypatch):
    fake_tags(monkeypatch, ["folder\\a.jpg"])
    monkeypatch.setattr(search, "description_results", lambda q, exclude_ids: [])
    assert search.combined_search("a", 10, 0) == [{"date": "Tagged", "paths": ["folder/a.jpg"], "stacks": {}}]


def test_description_is_skipped_when_search_is_off(monkeypatch):
    from analyzer import embeddings

    monkeypatch.setattr(embeddings, "active_model_name", lambda: None)
    assert search.description_results("kids at the beach", set()) == []


def test_description_excludes_tagged_and_maps_ids_to_paths(monkeypatch, tmp_path):
    import sqlite3

    import numpy as np

    from analyzer import embeddings, semantic_index
    from database import db

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "metadata.db"))
    monkeypatch.setattr(db, "PERMANENT_MEDIA_DIR", str(tmp_path / "media"))
    db.init_db()
    conn = sqlite3.connect(db.DB_PATH)
    conn.executemany("INSERT INTO Media (ID, Path, Modified, Size) VALUES (?, ?, ?, 1)",
                     [(7, "seven.jpg", 7.0), (3, "three.jpg", 3.0)])
    conn.commit()
    conn.close()
    monkeypatch.setattr(embeddings, "active_model_name", lambda: "m")
    monkeypatch.setattr(embeddings, "text_model", lambda: {"name": "m"})
    monkeypatch.setattr(embeddings, "embed_text", lambda text, loaded=None: np.array([1.0, 0.0], np.float32))
    seen = {}

    class FakeIndex:
        def search(self, model, vector, probability, exclude_ids):
            seen["exclude_ids"] = exclude_ids
            return [7, 3]

    monkeypatch.setattr(semantic_index, "index", FakeIndex())

    # The index is asked to skip tagged media, and a tagged id it still
    # returns is dropped when the ids become tiles.
    assert search.description_results("kids at the beach", {3}) == [
        {"path": "seven.jpg", "modified": 7.0, "stack": []}]
    assert seen["exclude_ids"] == {3}


def test_description_uses_the_loaded_model_not_the_live_setting(monkeypatch):
    """A live Settings change must not query with a model the index was not built from."""
    import numpy as np

    from analyzer import embeddings, semantic_index

    monkeypatch.setattr(embeddings, "active_model_name", lambda: "m-active")
    monkeypatch.setattr(embeddings, "current_model_name", lambda: "m-new")
    monkeypatch.setattr(embeddings, "text_model", lambda: {"name": "m-active"})
    monkeypatch.setattr(embeddings, "embed_text", lambda text, loaded=None: np.array([1.0, 0.0], np.float32))
    seen = {}

    class FakeIndex:
        def search(self, model, vector, probability, exclude_ids):
            seen["model"] = model
            return []

    monkeypatch.setattr(semantic_index, "index", FakeIndex())

    search.description_results("kids at the beach", set())
    assert seen["model"] == "m-active"


def test_description_returns_nothing_while_the_text_tower_loads(monkeypatch):
    """The first search must not wait for a load of seconds to minutes."""
    from analyzer import embeddings

    monkeypatch.setattr(embeddings, "active_model_name", lambda: "m")
    monkeypatch.setattr(embeddings, "text_model", lambda: None)
    monkeypatch.setattr(embeddings, "embed_text",
                        lambda text, loaded=None: pytest.fail("must not embed without a tower"))
    assert search.description_results("kids at the beach", set()) == []


def test_tagged_results_do_not_wait_for_the_text_tower(halves, monkeypatch):
    from analyzer import embeddings

    started = []
    monkeypatch.setattr(embeddings, "start_text_model", lambda: started.append(True))
    assert search.combined_search("dog", 1, 0) == [{"date": "Tagged", "paths": ["t1.jpg"], "stacks": {}}]
    assert started == [True]  # the load begins, so Looks like is ready for the next pages
    assert halves["description"] == 0


@pytest.mark.parametrize("state, expected", [
    ({"enabled": False}, None),
    ({"enabled": True, "model": "m", "indexed": 5, "total": 5, "error": None}, None),
    ({"enabled": True, "model": "m", "indexed": 412, "total": 3100, "error": None},
     "Description search covers 412 of 3,100 photos and videos."),
    ({"enabled": True, "model": "m", "indexed": 0, "total": 9, "error": "no download"},
     "Description search unavailable: no download"),
    ({"enabled": True, "model": "m", "indexed": 5, "total": 9, "error": None, "starting": True},
     "Description search is starting up."),
    ({"enabled": True, "model": "m", "indexed": 0, "total": 9, "error": "no download", "starting": True},
     "Description search unavailable: no download"),
])
def test_status_line(monkeypatch, state, expected):
    from backend import embedding_indexer

    monkeypatch.setattr(embedding_indexer, "status", lambda: state)
    assert search.status_line() == expected


@pytest.fixture
def big_library(tmp_path, monkeypatch):
    """1,100 photos tagged "red" and 300 untagged, all with an embedding, in a
    scratch database. The embedding side is faked; the tag side is real."""
    import sqlite3

    import numpy as np

    from analyzer import embeddings, semantic_index
    from database import db

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "metadata.db"))
    monkeypatch.setattr(db, "PERMANENT_MEDIA_DIR", str(tmp_path / "media"))
    db.init_db()
    tagged = [f"tagged/{i:04d}.jpg" for i in range(1100)]
    others = [f"other/{i:04d}.jpg" for i in range(300)]
    conn = sqlite3.connect(db.DB_PATH)
    conn.executemany("INSERT INTO Media (Path, Modified, Size) VALUES (?, ?, 1)",
                     [(p, float(i)) for i, p in enumerate(tagged + others)])
    conn.execute("INSERT INTO Color (Description) VALUES ('red')")
    conn.execute("""INSERT INTO MediaXREFColor (Media_ID_FKey, Color_ID_FKey)
                    SELECT ID, 1 FROM Media WHERE Path LIKE 'tagged/%'""")
    rng = np.random.default_rng(0)
    conn.executemany(
        "INSERT INTO MediaEmbedding (Media_ID_FKey, Model, Frame_Sec, Vector) VALUES (?, 'm', 0, ?)",
        [(media_id, db.pack_vector(rng.normal(size=4)))
         for (media_id,) in conn.execute("SELECT ID FROM Media").fetchall()])
    conn.commit()
    conn.close()

    monkeypatch.setattr(embeddings, "active_model_name", lambda: "m")
    monkeypatch.setattr(embeddings, "text_model", lambda: {"name": "m"})
    monkeypatch.setattr(embeddings, "embed_text", lambda text, loaded=None: np.array([1, 0, 0, 0], np.float32))
    monkeypatch.setattr(embeddings, "probabilities", lambda cosines, loaded=None: (np.asarray(cosines) + 1) / 2)
    monkeypatch.setattr(semantic_index, "index", semantic_index.SemanticIndex())
    return set(tagged), set(others)


def test_every_tag_match_is_reachable_and_looks_like_never_repeats_one(big_library):
    tagged, others = big_library
    seen = {"Tagged": [], "Looks like": []}
    offset = 0
    while True:
        page = search.combined_search("red", 50, offset)
        if not page:
            break
        for group in page:
            seen[group["date"]].extend(group["paths"])
        offset += 50

    assert set(seen["Tagged"]) == tagged
    assert len(seen["Tagged"]) == 1100  # no photo twice
    assert seen["Looks like"] and set(seen["Looks like"]) <= others
    assert len(seen["Looks like"]) == len(set(seen["Looks like"]))


def test_the_page_across_the_boundary_is_contiguous(big_library):
    everything = []
    for offset in range(0, 1300, 50):
        everything += [p for group in search.combined_search("red", 50, offset) for p in group["paths"]]
    straddling = [p for group in search.combined_search("red", 20, 1090) for p in group["paths"]]
    assert straddling == everything[1090:1110]
    assert [g["date"] for g in search.combined_search("red", 20, 1090)] == ["Tagged", "Looks like"]


def test_count_and_ids_agree_with_the_ranked_search(big_library):
    from database import db

    assert db.count_tag_matches(["red"]) == 1100
    assert db.count_tag_matches(["red", " blue "]) == 1100
    assert db.count_tag_matches([]) == 0
    ids = db.tag_match_ids(["red"])
    assert len(ids) == 1100
    assert db.media_ids_for_paths(db.search_metadata_any(["red"], limit=2000)) == ids
    assert db.tag_match_ids(" ") == set()


@pytest.mark.parametrize("query", [",,,", "  ", "?!", "-- ..."])
def test_queries_without_letters_or_digits_skip_description_search(monkeypatch, query):
    from analyzer import embeddings

    monkeypatch.setattr(embeddings, "active_model_name", lambda: "m")
    monkeypatch.setattr(embeddings, "text_model", lambda: pytest.fail("must not need the text tower"))
    started = []
    monkeypatch.setattr(embeddings, "start_text_model", lambda: started.append(True))
    fake_tags(monkeypatch, [])
    assert search.description_results(query, set()) == []
    assert search.combined_search(query, 50, 0) == []
    assert started == []


@pytest.mark.parametrize("query", ["7", "chat", "\u732b"])
def test_any_letter_or_digit_is_enough(query):
    assert search.wants_description(query)


def test_a_search_started_while_loading_never_shows_looks_like_mid_ranking(monkeypatch):
    """While the text tower loads, no page, first or later, returns Looks like.
    Once it is ready, the page the lazy loader asks for next (at the number of
    items it has shown, not a fixed 50) starts Looks like at its best match."""
    import numpy as np

    from analyzer import embeddings, semantic_index
    from database import stack_store

    fake_tags(monkeypatch, ["t1.jpg", "t2.jpg", "t3.jpg"], ids={1, 2, 3})
    tower = {"loaded": None}
    ranked = list(range(100, 160))
    monkeypatch.setattr(embeddings, "active_model_name", lambda: "m")
    monkeypatch.setattr(embeddings, "text_model", lambda: tower["loaded"])
    monkeypatch.setattr(embeddings, "embed_text",
                        lambda text, loaded=None: np.ones(2, dtype=np.float32))
    monkeypatch.setattr(semantic_index.index, "search", lambda *args: ranked)
    monkeypatch.setattr(stack_store, "stack_keys", lambda ids: {-i for i in ids})
    monkeypatch.setattr(stack_store, "fold_ids",
                        lambda ids, exclude_keys=(): tiles([f"d{i}.jpg" for i in ids]))

    # Loading: page 0 is Tagged only, and the pages after it are empty.
    assert search.combined_search("red car", 50, 0) == [
        {"date": "Tagged", "paths": ["t1.jpg", "t2.jpg", "t3.jpg"], "stacks": {}}]
    for offset in (3, 10, 50):
        assert search.combined_search("red car", 50, offset) == []

    # Ready: the next page after the 3 shown starts at the best match.
    tower["loaded"] = {"name": "m", "scale": 1.0, "bias": 0.0}
    page = search.combined_search("red car", 50, 3)
    assert page == [{"date": "Looks like", "paths": [f"d{i}.jpg" for i in ranked[:50]], "stacks": {}}]


def test_the_lazy_loader_advances_by_what_it_rendered():
    """In the browser, base.html starts at the server-rendered
    count and adds the number of paths each response returned, never 50."""
    import re
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "templates" / "base.html").read_text(encoding="utf-8")
    loader = source[source.index("Centralized Lazy Loading Logic"):]
    assert "offset += 50" not in loader
    assert re.search(r"let offset = .*querySelectorAll\('\.gallery \.thumb'\)\.length", loader)
    assert re.search(r"offset \+= returned;", loader)


def test_pages_render_without_the_deprecated_template_signature(monkeypatch, tmp_path):
    """TemplateResponse(name, {"request": ...}) is deprecated in Starlette;
    pages must use TemplateResponse(request, name, ...)."""
    import warnings

    from fastapi.testclient import TestClient

    from database import db

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "metadata.db"))
    import backend.api as api

    client = TestClient(api.app)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        for path in ("/map", "/search?q="):
            assert client.get(path).status_code == 200
    assert not [w for w in caught if "TemplateResponse" in str(w.message)]
