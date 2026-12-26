"""The file that holds who may use the library, and who is signed in."""
import json
import os
import subprocess
import sys

import pytest

from backend import users

PASSWORD = "correct horse"


@pytest.fixture
def anna():
    return users.add("Anna", PASSWORD)


@pytest.fixture
def ben(anna):
    return users.add("Ben", PASSWORD)


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 1_000_000.0
    monkeypatch.setattr(users, "_now", lambda: Clock.now)
    return Clock


def session(user, **how):
    return users.start_session(user.id, how.pop("remember", True), **how)[0]


def names(them):
    return [user.name for user in them]


def test_without_users_there_is_no_login():
    assert not users.is_on() and users.everyone() == [] and users.check("Anna", PASSWORD) is None


def test_the_first_user_turns_the_login_on(anna):
    assert users.is_on()
    assert users.everyone() == [anna] and anna.name == "Anna" and not anna.may_delete
    assert users.check("Anna", PASSWORD) == anna
    assert users.check("Anna", "wrong password") is None and users.check("Ben", PASSWORD) is None


@pytest.mark.parametrize("typed", ["anna", "ANNA", "  Anna ", "\uff21nna"])
def test_capitals_width_and_spaces_around_a_name_do_not_matter(anna, typed):
    assert users.check(typed, PASSWORD) == anna
    with pytest.raises(users.Problem, match="already"):
        users.add(typed, PASSWORD)


@pytest.mark.parametrize("name", ["", "   ", "x" * 51, "An\nna", "An\x00na", "\ud800"])
def test_an_unusable_name_is_refused(name):
    with pytest.raises(users.Problem):
        users.add(name, PASSWORD)
    assert not users.is_on()


def test_names_in_any_alphabet_work():
    for name in ("\u6771\u4eac", "J\u00fcrgen O'Neil", "x" * 50):
        assert users.check(name, PASSWORD) is None
        assert users.add(name, PASSWORD).name == name


@pytest.mark.parametrize("password", ["short", "        ", "x" * 1025])
def test_an_unusable_password_is_refused(password):
    assert users.password_problem(password, password)
    with pytest.raises(users.Problem):
        users.add("Anna", password)
    assert not users.is_on()


def test_numbers_are_random_and_fit_the_database(anna, ben):
    assert anna.id != ben.id and all(0 < user.id < 2 ** 48 for user in (anna, ben))
    assert min(anna.id, ben.id) > 1000


def test_an_unknown_name_takes_as_long_as_a_wrong_password(anna, monkeypatch):
    calls, real = [], users._hash
    monkeypatch.setattr(users, "_hash", lambda *args: calls.append(args[2]) or real(*args))
    users.check("Anna", "wrong password")
    users.check("Nobody", "wrong password")
    assert len(calls) == 2 and calls[0] == calls[1]


def test_sessions_last_30_days_or_8_hours(anna, clock):
    for remember, seconds in ((True, 30 * 24 * 60 * 60), (False, 8 * 60 * 60)):
        start = clock.now
        token, lasts = users.start_session(anna.id, remember)
        assert lasts == seconds
        clock.now = start + seconds - 1
        assert users.user_of(token) == anna
        clock.now = start + seconds + 1
        assert users.user_of(token) is None


def test_signing_out_ends_one_session(anna):
    here, there = session(anna), session(anna)
    users.end_session(here)
    assert users.user_of(here) is None and users.user_of(there) == anna


@pytest.mark.parametrize("token", [None, "", "made up", "\ud800"])
def test_a_made_up_token_is_nobody(anna, token):
    assert users.user_of(token) is None


def test_a_new_password_signs_out_that_users_other_devices(anna, ben):
    here, there, other = session(anna), session(anna), session(ben)
    users.set_password(anna.id, "a new password", keep_token=here)
    assert users.user_of(here) == anna and users.user_of(there) is None and users.user_of(other) == ben
    assert users.check("Anna", "a new password") == anna and users.check("Anna", PASSWORD) is None
    users.set_password(anna.id, PASSWORD)
    assert users.user_of(here) is None


def test_a_removed_user_is_out_and_can_come_back(anna, ben):
    token = session(ben)
    users.remove(ben.id)
    assert users.user_of(token) is None and users.check("Ben", PASSWORD) is None
    assert users.everyone() == [anna] and users.removed() == [ben]
    users.bring_back(ben.id)
    assert users.check("Ben", PASSWORD) == ben and users.removed() == []
    assert users.user_of(token) is None


def test_the_name_of_a_removed_user_is_free(anna, ben):
    users.remove(ben.id)
    other = users.add("ben", PASSWORD)
    assert other.id != ben.id
    with pytest.raises(users.Problem, match="already"):
        users.bring_back(ben.id)
    users.bring_back(ben.id, "Ben B")
    assert names(users.everyone()) == ["Anna", "ben", "Ben B"]


def test_the_last_user_cannot_be_removed(anna):
    with pytest.raises(users.Problem, match="only user"):
        users.remove(anna.id)
    assert users.check("Anna", PASSWORD) == anna


def test_an_unknown_number_is_refused(anna):
    for change in (users.remove, users.bring_back, users.sign_in_here):
        with pytest.raises(users.Problem):
            change(5)
    with pytest.raises(users.Problem):
        users.set_password(5, PASSWORD)
    with pytest.raises(users.Problem):
        users.allow_deleting(5, True)


def test_deleting_is_allowed_one_by_one(anna, ben):
    token = session(ben)
    users.allow_deleting(ben.id, True)
    assert [user.may_delete for user in users.everyone()] == [False, True]
    assert users.user_of(token).may_delete
    users.allow_deleting(ben.id, False)
    assert not users.user_of(token).may_delete


def test_turning_the_login_off_keeps_the_users(anna):
    token = session(anna)
    users.turn(False)
    assert not users.is_on() and users.everyone() == [anna]
    users.turn(True)
    assert users.is_on() and users.check("Anna", PASSWORD) == anna and users.user_of(token) is None


def test_the_login_needs_a_user():
    with pytest.raises(users.Problem):
        users.turn(True)
    assert not users.is_on()


def test_adding_a_user_while_the_login_is_off_leaves_it_off(anna):
    users.turn(False)
    users.add("Ben", PASSWORD)
    assert not users.is_on()


def test_signing_in_here_by_itself(anna, ben):
    assert users.signed_in_here() is None
    users.sign_in_here(ben.id)
    assert users.signed_in_here() == ben
    by_hand, by_itself = session(ben), session(ben, automatic=True)
    users.sign_in_here(None)
    assert users.signed_in_here() is None
    assert users.user_of(by_hand) == ben and users.user_of(by_itself) is None
    users.sign_in_here(ben.id)
    users.remove(ben.id)
    assert users.signed_in_here() is None


def test_nothing_secret_is_stored(anna, login_files):
    token = session(anna)
    stored = (login_files / "auth.json").read_text(encoding="utf-8")
    assert PASSWORD not in stored and token not in stored


@pytest.mark.parametrize("content", [
    "", "{", "[]", "null", '{"salt": "00", "hash": "00", "sessions": {}}', '{"on": true, "users": [{}], "sessions": {}}',
    '{"on": false, "users": 5, "sessions": {}}', pytest.param("[" * 100_000, id="too deep")])
def test_a_file_that_cannot_be_read_lets_nobody_in(anna, login_files, content):
    token = session(anna)
    (login_files / "auth.json").write_text(content, encoding="utf-8")
    assert users.is_on() and users.is_damaged()
    assert users.user_of(token) is None and users.check("Anna", PASSWORD) is None and users.everyone() == []
    with pytest.raises(users.Problem):
        users.add("Ben", PASSWORD)
    assert (login_files / "auth.json").read_text(encoding="utf-8") == content
    users.start_over()
    assert not users.is_on() and not users.is_damaged()
    assert list(login_files.glob("auth.json.damaged*")), "the old file is kept"
    assert users.add("Ben", PASSWORD) and users.is_on()


ADD_TEN = """
import sys
from backend import users
users.FILE, users.SCRYPT_COST = sys.argv[1], {"n": 16, "r": 8, "p": 1}
for i in range(10):
    users.add(f"{sys.argv[2]} {i}", "correct horse")
"""


def test_the_file_is_on_the_disk_before_it_replaces_the_old_one(anna, monkeypatch):
    """Or a power cut could leave an empty one, and all users would be lost."""
    steps, fsync, replace = [], os.fsync, os.replace
    monkeypatch.setattr(users.os, "fsync", lambda handle: (steps.append("written"), fsync(handle)))
    monkeypatch.setattr(users.os, "replace", lambda *names: (steps.append("replaced"), replace(*names)))
    users.allow_deleting(anna.id, True)
    assert steps == ["written", "replaced"]


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to open a file that is being replaced")
def test_a_file_that_is_being_replaced_is_not_taken_for_damaged(anna, monkeypatch):
    failures = [PermissionError(13, "in use")] * 2
    real = open

    def opened(*args, **kwargs):
        if failures:
            raise failures.pop()
        return real(*args, **kwargs)

    users.forget_cached()
    monkeypatch.setattr(users, "open", opened, raising=False)
    assert not users.is_damaged() and not failures


def test_two_programs_do_not_undo_each_other(anna):
    running = [subprocess.Popen([sys.executable, "-c", ADD_TEN, users.FILE, name]) for name in ("First", "Second")]
    assert [program.wait(timeout=60) for program in running] == [0, 0]
    assert len(users.everyone()) == 21


def test_a_change_by_another_program_is_seen(anna):
    token = session(anna)
    assert users.user_of(token) == anna
    state = json.loads(open(users.FILE, encoding="utf-8").read())
    state["sessions"] = {}
    users.save_private(users.FILE, state)
    assert users.user_of(token) is None
