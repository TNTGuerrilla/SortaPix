"""python main_web.py --users: what could lock someone out, or let someone in.

There is no page for this. Whoever can run programs on the computer that runs
SortaPix is its owner, so there is no request from elsewhere to be fooled by.
"""
from getpass import getpass

from backend import users


class _Stop(Exception):
    """An empty answer where one was needed: back to the menu."""


def run():
    try:
        if users.is_damaged() and not _start_over():
            return
        while _once():
            pass
    except (EOFError, KeyboardInterrupt):
        print()


def _start_over():
    print("The file with the users cannot be read, so nobody can sign in.")
    print("You can start over without users. The old file is kept beside the new one, and your library stays as it is.")
    if not _is_sure("start over"):
        return False
    users.start_over()
    return True


def _once():
    """Show who there is, and do one thing. False when that was to stop."""
    everyone, removed = users.everyone(), users.removed()
    print(f"\nThe login is {'on' if users.is_on() else 'off'}.")
    _show(everyone)
    here = users.signed_in_here()
    if here:
        print(f"{here.name} is signed in by itself when SortaPix opens the browser on this computer.")
    actions = {"a": ("Add a user", _add)}
    if everyone:
        actions |= {
            "p": ("Reset a password", _reset),
            "r": ("Remove a user", _remove),
            "d": ("Allow or forbid a user to delete files", _allow_deleting),
            "s": ("Sign in by itself on this computer", _sign_in_here),
            "l": ("Turn the login off", _turn_off) if users.is_on() else ("Turn the login on", _turn_on),
        }
    if removed:
        actions["b"] = "Bring back a removed user", _bring_back
    print()
    for letter, (text, _action) in actions.items():
        print(f"  {letter}  {text}")
    answer = input("Type a letter, or press Enter to stop: ").strip().lower()
    if not answer:
        return False
    if answer not in actions:
        print("Type one of the letters above.")
        return True
    try:
        actions[answer][1]()
    except users.Problem as problem:
        print(problem)
    except _Stop:
        pass
    return True


def _show(them):
    for number, user in enumerate(them, 1):
        print(f"  {number}  {user.name}{', may delete files' if user.may_delete else ''}")


def _choose(them, question):
    """The user whose number or name is typed."""
    while True:
        answer = input(question).strip()
        if not answer:
            raise _Stop
        if answer.isdecimal() and 1 <= int(answer) <= len(them):
            return them[int(answer) - 1]
        for user in them:
            if users.same_name(user.name, answer):
                return user
        print("There is no such user in the list.")


def _is_sure(what):
    return input(f'Type "yes" to {what}, or press Enter to leave it: ').strip().casefold() == "yes"


def _new_password():
    print("What you type is not shown.")
    while True:
        password = getpass("New password: ")
        problem = users.password_problem(password, password) or users.password_problem(password, getpass("Type it again: "))
        if problem is None:
            return password
        print(problem)


def _add():
    name = input("Name: ").strip()
    if not name:
        raise _Stop
    was_on = users.is_on()
    users.add(name, _new_password())
    print(f"{name} was added.")
    if users.is_on() and not was_on:
        print("The login is on now: every device has to sign in.")


def _reset():
    user = _choose(users.everyone(), "Whose password? Number or name: ")
    users.set_password(user.id, _new_password())
    print(f"{user.name} has a new password, and has to sign in again on every device.")


def _remove():
    user = _choose(users.everyone(), "Who? Number or name: ")
    if _is_sure(f"remove {user.name}"):
        users.remove(user.id)
        print(f"{user.name} was removed, and is signed out everywhere. To bring them back, use b.")


def _bring_back():
    removed = users.removed()
    _show(removed)
    user = _choose(removed, "Who? Number or name: ")
    name = user.name
    if any(users.same_name(name, other.name) for other in users.everyone()):
        name = input(f"There is another {name} now. A different name: ").strip()
        if not name:
            raise _Stop
    users.bring_back(user.id, name)
    print(f"{name} can sign in again, with the same password as before.")


def _allow_deleting():
    user = _choose(users.everyone(), "Who? Number or name: ")
    users.allow_deleting(user.id, not user.may_delete)
    print(f"{user.name} may {'not delete files any more' if user.may_delete else 'delete files now'}.")


def _sign_in_here():
    everyone = users.everyone()
    print("Whoever uses this computer can then open SortaPix without a password.")
    try:
        user = _choose(everyone, "Who? Number or name, or press Enter for nobody: ")
    except _Stop:
        users.sign_in_here(None)
        print("Nobody is signed in by itself.")
        return
    users.sign_in_here(user.id)
    print(f"{user.name} is signed in the next time SortaPix opens the browser here.")


def _turn_off():
    print("Without the login, anyone who can open SortaPix can see your photos and change their tags, people and albums.")
    print("The users are kept. Photos that someone hid only for themselves stay hidden.")
    if _is_sure("turn the login off"):
        users.turn(False)
        print("The login is off.")


def _turn_on():
    users.turn(True)
    print("The login is on.")
