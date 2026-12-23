"""Renaming and merging people must not reach files outside the people folder,
whatever the submitted names contain, and must not lose the files they move."""
import os

import numpy as np
import pytest

pytestmark = pytest.mark.slow

UNSAFE = "../decoy"
# Names Windows cannot store, and one too long for any system.
UNSTORABLE = ["a?b", "ab:c", 'a"b', "a\tb", "NUL", "con.x", "x" * 300]


@pytest.fixture
def people(tmp_path, monkeypatch):
    """A people folder holding one saved person, beside decoy files that an
    unsafe name would reach."""
    import analyzer.identities as identities_module
    import backend.api as api
    from analyzer.identities import IdentityRegistry

    folder = tmp_path / "people"
    refs = folder / "Known Person" / "refs"
    refs.mkdir(parents=True)
    (tmp_path / "decoy" / "refs").mkdir(parents=True)
    for path in (folder / "Known Person.jpg", folder / "Known Person.npy", refs / "000.jpg",
                 tmp_path / "decoy.jpg", tmp_path / "decoy.npy", tmp_path / "decoy" / "refs" / "000.jpg"):
        path.write_bytes(path.name.encode())
    monkeypatch.setattr(api, "PEOPLE_DIR", str(folder))
    monkeypatch.setattr(identities_module, "registry", IdentityRegistry())
    return folder


@pytest.fixture
def renames(monkeypatch):
    """Database renames, recorded instead of made."""
    import backend.api as api

    made = []
    monkeypatch.setattr(api.db, "rename_tag", lambda old, new: made.append((old, new)) and False)
    return made


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    import backend.api as api

    return TestClient(api.app, follow_redirects=False)


def files_under(folder):
    return {str(path.relative_to(folder)): path.read_bytes()
            for path in folder.rglob("*") if path.is_file()}


def rename(client, old, new):
    return client.post("/rename_person", data={"original": old, "new_name": new})


def merge(client, old, new):
    return client.post("/merge_people", json={"source": old, "target": new})


def merge_and_rename(client, old, new):
    return client.post("/merge_people", json={"source": old, "target": "Someone", "rename": new})


@pytest.mark.parametrize("name", [UNSAFE, "..", "...", "   ", *UNSTORABLE])
@pytest.mark.parametrize("send", [rename, merge, merge_and_rename])
def test_an_unsafe_new_name_is_refused_before_anything_changes(people, renames, client, send, name):
    before = files_under(people.parent)

    response = send(client, "Known Person", name)

    assert response.status_code == 400
    assert "cannot be used" in response.json()["error"]
    assert renames == []
    assert files_under(people.parent) == before


@pytest.mark.parametrize("old", [UNSAFE, "..", *UNSTORABLE])
@pytest.mark.parametrize("send", [rename, merge])
def test_a_person_with_an_unusable_name_can_still_be_renamed(people, renames, client, send, old):
    import analyzer.identities as identities_module

    identities_module.registry.add(old, np.ones(3))
    before = files_under(people.parent)

    response = send(client, old, "New Name")

    assert response.status_code in (200, 303)
    assert renames == [(old, "New Name")]
    assert files_under(people.parent) == before
    assert identities_module.registry.labels() == {"New Name"}


@pytest.mark.parametrize("send", [rename, merge])
def test_a_new_name_is_stripped_before_it_is_used(people, renames, client, send):
    assert send(client, "Known Person", "  New Name ").status_code in (200, 303)

    assert renames == [("Known Person", "New Name")]
    assert sorted(files_under(people).values()) == [b"000.jpg", b"Known Person.jpg", b"Known Person.npy"]
    assert {path.name for path in people.iterdir()} == {"New Name", "New Name.jpg", "New Name.npy"}


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot store such a file")
@pytest.mark.parametrize("send", [rename, merge])
def test_files_saved_under_a_name_no_longer_allowed_still_move(people, renames, client, send):
    (people / "Known Person.jpg").rename(people / "a?b.jpg")
    (people / "Known Person").rename(people / "a?b")

    assert send(client, "a?b", "New Name").status_code in (200, 303)

    assert (people / "New Name.jpg").read_bytes() == b"Known Person.jpg"
    assert (people / "New Name" / "refs" / "000.jpg").read_bytes() == b"000.jpg"


@pytest.mark.parametrize("send", [rename, merge])
def test_changing_only_the_letter_case_keeps_every_file(people, renames, client, send):
    """On Windows both names are one file, so nothing here is a duplicate."""
    import analyzer.identities as identities_module
    from analyzer.faces import EMBEDDING_DIM

    np.save(people / "Known Person.npy", np.ones(EMBEDDING_DIM, dtype=np.float32))
    identities_module.registry.add("Known Person", np.ones(EMBEDDING_DIM))
    contents = sorted(files_under(people).values())

    assert send(client, "Known Person", "KNOWN person").status_code in (200, 303)

    assert renames == [("Known Person", "KNOWN person")]
    assert {path.name for path in people.iterdir()} == {"KNOWN person", "KNOWN person.jpg", "KNOWN person.npy"}
    assert [path.name for path in (people / "KNOWN person" / "refs").iterdir()] == ["000.jpg"]
    assert sorted(files_under(people).values()) == contents
    assert identities_module.registry.labels() == {"KNOWN person"}


@pytest.mark.parametrize("send", [rename, merge])
def test_joining_an_existing_person_keeps_that_persons_crop(people, renames, client, send):
    (people / "Other.jpg").write_bytes(b"other crop")

    assert send(client, "Known Person", "Other").status_code in (200, 303)

    assert (people / "Other.jpg").read_bytes() == b"other crop"
    assert not (people / "Known Person.jpg").exists()
    assert (people / "Other" / "refs" / "000.jpg").read_bytes() == b"000.jpg"


@pytest.mark.parametrize("send, status", [(rename, 303), (merge, 400), (merge_and_rename, 400)])
def test_a_name_that_strips_to_the_same_person_changes_nothing(people, renames, client, send, status):
    before = files_under(people)

    assert send(client, "Known Person", "Known Person ").status_code == status

    assert renames == []
    assert files_under(people) == before


@pytest.mark.parametrize("old, new", [("Known Person", UNSAFE), (UNSAFE, "Known Person")])
def test_moving_saved_files_checks_both_names_itself(people, old, new):
    import analyzer.identities as identities_module
    import backend.api as api

    identities_module.registry.add(old, np.ones(3))
    before = files_under(people.parent)

    api._migrate_identity_artifacts(old, new)

    assert files_under(people.parent) == before
    assert identities_module.registry.labels() == {new}


def test_a_merge_needs_the_json_content_type(people, renames, client):
    """A cross-site HTML form cannot send application/json."""
    response = client.post("/merge_people", content='{"source": "Known Person", "target": "Other"}',
                           headers={"Content-Type": "text/plain"})

    assert response.status_code == 415
    assert renames == []


@pytest.mark.parametrize("source", [None, "", 5, ["Known Person"]])
def test_a_merge_needs_a_source_name(people, renames, client, source):
    assert merge(client, source, "Other").status_code == 400
    assert renames == []
