"""python main_web.py --users: what only the computer that runs SortaPix may do."""
import pytest

from backend import users, users_terminal

PASSWORD = "correct horse"


@pytest.fixture
def run(monkeypatch, capsys):
    """Answer the questions one after the other, then end the input. Passwords
    are asked for separately. Returns what was printed."""
    def run(*answers, passwords=()):
        typed, secret = iter(answers), iter(passwords)

        def answer(from_, prompt):
            print(prompt)
            try:
                reply = next(from_)
            except StopIteration:
                raise EOFError
            if isinstance(reply, BaseException):
                raise reply
            return reply

        monkeypatch.setattr("builtins.input", lambda prompt="": answer(typed, prompt))
        monkeypatch.setattr(users_terminal, "getpass", lambda prompt: answer(secret, prompt))
        users_terminal.run()
        assert next(typed, None) is None, "not every answer was asked for"
        return capsys.readouterr().out
    return run


@pytest.fixture
def anna():
    return users.add("Anna", PASSWORD)


@pytest.fixture
def ben(anna):
    return users.add("Ben", PASSWORD)


def test_the_first_user_is_added(run):
    out = run("a", "Anna", "", passwords=["short", "long enough", "different one", "long enough", "long enough"])
    assert users.check("Anna", "long enough") and users.is_on()
    assert "at least 8" in out and "not the same" in out and "The login is on" in out
    assert "long enough" not in out


def test_everyone_is_listed(run, ben):
    users.allow_deleting(ben.id, True)
    out = run("")
    assert "The login is on" in out and "Anna" in out and "Ben, may delete files" in out


def test_a_password_is_reset(run, anna, ben):
    token = users.start_session(ben.id, True)[0]
    run("p", "2", "", passwords=["a new password", "a new password"])
    assert users.check("Ben", "a new password") and not users.user_of(token)
    assert users.check("Anna", PASSWORD)


def test_someone_can_be_named_instead_of_numbered(run, ben):
    run("p", "ben", "", passwords=["a new password", "a new password"])
    assert users.check("Ben", "a new password")


def test_an_answer_that_is_no_user_asks_again(run, ben):
    out = run("p", "7", "Nobody", "0", "", "")
    assert out.count("There is no such user") == 3
    assert users.check("Ben", PASSWORD)


def test_removing_asks_first_and_can_be_undone(run, anna, ben):
    run("r", "2", "no", "")
    assert users.everyone() == [anna, ben]
    out = run("r", "2", "yes", "")
    assert users.everyone() == [anna] and "bring" in out
    run("b", "1", "")
    assert users.everyone() == [anna, ben]


def test_a_removed_user_whose_name_was_taken_gets_another(run, anna, ben):
    users.remove(ben.id)
    users.add("Ben", PASSWORD)
    run("b", "1", "Ben B", "")
    assert [user.name for user in users.everyone()] == ["Anna", "Ben", "Ben B"]


def test_the_only_user_is_not_removed(run, anna):
    assert "only user" in run("r", "1", "yes", "")
    assert users.everyone() == [anna]


def test_deleting_files_is_allowed_and_forbidden(run, ben):
    run("d", "2", "")
    assert users.everyone()[1].may_delete
    run("d", "2", "")
    assert not users.everyone()[1].may_delete


def test_the_login_is_turned_off_after_asking_and_on_again(run, anna):
    out = run("l", "no", "")
    assert users.is_on() and "anyone" in out.lower()
    run("l", "yes", "")
    assert not users.is_on() and users.everyone() == [anna]
    run("l", "")
    assert users.is_on()


def test_who_is_signed_in_here_is_chosen_and_cleared(run, anna, ben):
    run("s", "2", "")
    assert users.signed_in_here() == ben
    assert "Ben is signed in" in run("")
    run("s", "", "")
    assert users.signed_in_here() is None


def test_the_menu_offers_only_what_is_possible(run):
    out = run("p", "x", "")
    assert out.count("Type one of the letters") == 2 and "Remove" not in out
    assert users.everyone() == []


@pytest.mark.parametrize("stop", [EOFError(), KeyboardInterrupt()])
def test_stopping_changes_nothing(run, ben, stop):
    for answers, passwords in ((["p", "2"], [stop]), (["r", "2", stop], []), (["l", stop], []), ([stop], []),
                               (["p", "2"], ["a new password", stop])):
        run(*answers, passwords=passwords)
    assert users.check("Ben", PASSWORD) and users.is_on() and len(users.everyone()) == 2


def test_a_damaged_file_is_set_aside_after_asking(run, anna, login_files):
    (login_files / "auth.json").write_text("{", encoding="utf-8")
    run("no")
    assert users.is_damaged()
    out = run("yes", "a", "Anna", "", passwords=[PASSWORD, PASSWORD])
    assert "cannot be read" in out and users.check("Anna", PASSWORD) and users.is_on()
