"""uninstall.py deletes what SortaPix made, and nothing that someone else did."""
import pytest

import uninstall

MADE = ("data/media/metadata.db", "data/media/metadata.db-wal", "data/auth.json", "data/config.json", "data/users/1.jpg",
        "data/logs/sortapix.log", "data/updates/backup/files/x.py", "data/people/Ben/face_1.jpg",
        "data/people/Ben/refs/1.npy", "data/people/Ben/refs/1.source", "static/thumbs/ab/1.jpg", "static/thumbs/ab/1.webm", "data/host-browsers.json")
NOT_MADE = ("data/media/photos/holiday.jpg", "data/uploads_temp/half.jpg", "data/clip_vocabulary.json",
            "data/people/Ben/notes.txt", "main_web.py")


def test_only_what_sortapix_made_goes(tmp_path):
    for name in (*MADE, *NOT_MADE):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(name)
    assert uninstall.delete_data(tmp_path) == []
    assert sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*") if path.is_file()) == sorted(NOT_MADE)
    assert not (tmp_path / "static/thumbs").exists() and not (tmp_path / "data/users").exists()


def test_the_program_goes_without_the_library(tmp_path):
    import json

    program = ("main_web.py", "backend/api.py", "data/clip_vocabulary.json")
    others = ("models/x/y", ".venv/bin/python", "backend/__pycache__/api.pyc", "yolov8s-oiv7.pt", "face_models/a.onnx")
    kept = ("data/media/metadata.db", "data/auth.json", "backend/mine.txt")
    for name in (*program, *others, *kept):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(name)
    (tmp_path / "release.json").write_text(json.dumps({"files": program}))
    uninstall.delete_program(tmp_path)
    assert sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*") if path.is_file()) == sorted(kept)


def test_no_other_folder_is_mistaken_for_an_installation(tmp_path):
    (tmp_path / "models").mkdir()
    with pytest.raises(SystemExit, match="is not an installed SortaPix"):
        uninstall.delete_program(tmp_path)
    assert (tmp_path / "models").exists()


def test_it_works_when_nothing_is_there(tmp_path):
    assert uninstall.delete_data(tmp_path) == []
