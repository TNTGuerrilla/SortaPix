"""Recognizing a file by its content."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from utils.fingerprint import fingerprint

ROOT = Path(__file__).resolve().parents[1]


def print_of(folder, content):
    (folder / "file").write_bytes(content)
    return fingerprint(folder / "file")


def test_a_change_at_the_start_middle_or_end_changes_it(tmp_path):
    data = bytearray(os.urandom(1_000_000))
    prints = set()
    for place in (None, 0, 500_000, 999_999):
        changed = bytearray(data)
        if place is not None:
            changed[place] ^= 1
        prints.add(print_of(tmp_path, changed))
    assert len(prints) == 4 and all(len(found) == 32 for found in prints)


def test_copies_have_the_same_one_whatever_they_are_called(tmp_path):
    data = os.urandom(300_000)
    (tmp_path / "a.jpg").write_bytes(data)
    (tmp_path / "José 東京.png").write_bytes(data)
    assert fingerprint(tmp_path / "a.jpg") == fingerprint(str(tmp_path / "José 東京.png"))


def test_another_size_with_equal_pieces_is_another_file(tmp_path):
    assert print_of(tmp_path, bytes(1_000_000)) != print_of(tmp_path, bytes(1_000_001))


@pytest.mark.parametrize("size", [0, 1, 196_607, 196_608, 196_609])
def test_any_size_works_and_every_byte_of_a_small_file_counts(tmp_path, size):
    data = bytearray(os.urandom(size))
    first = print_of(tmp_path, data)
    assert len(first) == 32
    for place in {0, size // 3, size // 2, size - 1} if size else ():
        data[place] ^= 1
        assert print_of(tmp_path, data) != first
        data[place] ^= 1


def test_output_to_a_log_survives_any_file_name():
    """Output that goes to a file uses the PC's own alphabet unless told
    otherwise, and printing any other name would stop the work."""
    code = "import launcher; launcher.use_utf8_output(); print('東京'); raise SystemExit(0)"
    child = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True,
                           env={**os.environ, "PYTHONIOENCODING": "cp1252"})
    assert child.returncode == 0 and "東京" in child.stdout.decode("utf-8")


def test_the_program_starts_with_that_output(monkeypatch):
    import launcher

    order = []
    monkeypatch.setattr(launcher, "use_utf8_output", lambda: order.append("output"))
    monkeypatch.setattr(launcher, "supervise", lambda: order.append("server") or 0)
    monkeypatch.setattr(os, "chdir", lambda folder: None)
    assert launcher.main([]) == 0
    assert order == ["output", "server"]


def test_a_program_without_a_window_has_no_output_to_change(monkeypatch):
    import launcher

    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    launcher.use_utf8_output()
