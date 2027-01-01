"""Updates are put in place completely or not at all."""
import json
import os
import sqlite3
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

import launcher

WORKS = "import sys\nsys.exit(0)\n"
BROKEN = "print('No module named something')\nraise SystemExit(1)\n"


class PowerCut(BaseException):
    """Nothing catches this, as nothing catches a real one."""


def tree(root):
    """Every file outside data/updates with its content; the database as rows."""
    files = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if path.is_file() and not name.startswith("data/updates/"):
            files[name] = path.read_bytes() if path.suffix != ".db" else rows(path)
    return files


def rows(path):
    connection = sqlite3.connect(path)
    try:
        return connection.execute("SELECT Name FROM Photo").fetchall()
    finally:
        connection.close()


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def app(tmp_path):
    """Version 1 installed, and version 2 unpacked and ready to go in."""
    return make_app(tmp_path / "app")


def make_app(root, main=WORKS, packages=True):
    old = {"main_web.py": "raise SystemExit('old')\n", "backend/api.py": "old", "backend/gone.py": "old"}
    new = {"main_web.py": main, "backend/api.py": "new", "static/added/new.js": "new"}
    for name, text in old.items():
        write(root / name, text)
    write(root / "data/config.json", "the user's")
    write(root / "my notes.txt", "the user's")
    (root / "data/media").mkdir()
    connection = sqlite3.connect(root / "data/media/metadata.db")
    connection.execute("CREATE TABLE Photo (Name)")
    connection.execute("INSERT INTO Photo VALUES ('old')")
    connection.commit()
    connection.close()
    plan = {"version": "2.0.0", "files": sorted(new), "remove": ["backend/gone.py"],
            "database": "data/media/metadata.db", "packages": None}
    for name, text in new.items():
        write(root / "data/updates/new" / name, text)
    if packages:
        write(root / ".venv/Lib/site-packages/torch.py", "old")
        write(root / ".venv-update/Lib/site-packages/torch.py", "new")
        plan["packages"] = {"current": str(root / ".venv/Lib/site-packages"),
                            "new": str(root / ".venv-update/Lib/site-packages")}
    write(root / "data/updates/ready.json", json.dumps(plan))
    return root


def without_leftovers(files):
    return {name: content for name, content in files.items()
            if not name.startswith((".venv/Lib/site-packages.old/", ".venv/Lib/site-packages.rejected/")) and not name.startswith(".venv-update/")}


def is_new(root):
    files = without_leftovers(tree(root))
    return (files["backend/api.py"] == b"new" and files["static/added/new.js"] == b"new"
            and "backend/gone.py" not in files and files[".venv/Lib/site-packages/torch.py"] == b"new")


def test_an_update_replaces_the_program_and_nothing_else(app):
    assert launcher.install(app)
    assert is_new(app)
    files = tree(app)
    assert files["data/config.json"] == files["my notes.txt"] == b"the user's"
    assert files["data/media/metadata.db"] == [("old",)]
    result = json.loads((app / "data/updates/result.json").read_text())
    assert result["ok"] and result["version"] == "2.0.0"
    assert not (app / "data/updates/ready.json").exists() and not (app / "data/updates/journal.json").exists()


def test_the_old_program_and_database_stay_in_the_backup(app):
    launcher.install(app)
    backup = app / "data/updates/backup"
    assert (backup / "files/backend/api.py").read_text() == "old"
    assert (backup / "files/backend/gone.py").read_text() == "old"
    assert rows(backup / "metadata.db") == [("old",)]


CHANGES_DATABASE = """
    import sqlite3
    c = sqlite3.connect("data/media/metadata.db")
    c.execute("UPDATE Photo SET Name = 'changed'")
    c.commit()
    print("Traceback ...")
    print("ImportError: No module named something")
    raise SystemExit(1)
"""


def test_a_new_version_that_does_not_start_is_taken_out_again(tmp_path):
    root = make_app(tmp_path / "app", textwrap.dedent(CHANGES_DATABASE))
    before = tree(root)
    assert not launcher.install(root)
    after = tree(root)
    assert without_leftovers(after) == without_leftovers(before)
    assert not (root / ".venv/Lib/site-packages.rejected").exists()
    assert after["data/media/metadata.db"] == [("old",)]
    result = json.loads((root / "data/updates/result.json").read_text())
    assert not result["ok"]
    assert "previous version was put back" in result["message"] and "No module named something" in result["message"]


def test_what_an_update_leaves_behind_is_deleted_afterwards(app):
    launcher.install(app)
    packages = app / ".venv/Lib/site-packages"
    assert packages.with_name("site-packages.old").exists()
    launcher.clean_up(app, packages)
    assert sorted(path.name for path in packages.parent.iterdir()) == ["site-packages"]
    assert not (app / "data/updates/new").exists() and (app / "data/updates/backup").exists()


def test_nothing_is_deleted_while_an_update_can_still_be_undone(app, monkeypatch):
    monkeypatch.setattr(launcher, "_try_new_version", lambda root: (_ for _ in ()).throw(PowerCut()))
    with pytest.raises(PowerCut):
        launcher.install(app)
    before = tree(app)
    launcher.clean_up(app, app / ".venv/Lib/site-packages")
    assert tree(app) == before


def test_a_new_version_that_hangs_is_taken_out_again(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "TRIAL_SECONDS", 1)
    root = make_app(tmp_path / "app", "import time\ntime.sleep(60)\n")
    before = without_leftovers(tree(root))
    assert not launcher.install(root)
    assert without_leftovers(tree(root)) == before
    import psutil

    # It could still have the database open, or change it after it was put back.
    still = [p for p in psutil.process_iter(["cmdline"]) if str(root / "main_web.py") in (p.info["cmdline"] or [])]
    assert not psutil.wait_procs(still, 2)[1]


def test_the_reason_a_new_version_does_not_start_is_reported(tmp_path):
    """uvicorn prints it, and would only leave "the server stopped"."""
    write(tmp_path / "backend/__init__.py", "")
    write(tmp_path / "backend/api.py", "import a_package_nobody_has\n")
    script = f"import sys; sys.path[:0] = [{str(tmp_path)!r}, {str(Path(launcher.__file__).parent)!r}]; import launcher; launcher.trial()"
    done = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1
    assert done.stderr.strip().splitlines()[-1] == "ModuleNotFoundError: No module named 'a_package_nobody_has'"


def test_a_full_disk_changes_nothing(app, monkeypatch):
    before = without_leftovers(tree(app))
    copy, copied = launcher.shutil.copyfile, []

    def full(source, target, **options):
        copied.append(target)
        if len(copied) == 6:
            raise OSError(28, "No space left on device")
        return copy(source, target, **options)

    monkeypatch.setattr(launcher.shutil, "copyfile", full)
    assert not launcher.install(app)
    assert without_leftovers(tree(app)) == before


def test_a_power_cut_at_any_moment_leaves_a_complete_version(tmp_path, monkeypatch):
    """The program is stopped before each change to a file name in turn. The
    next start must find all of the old version or all of the new one."""
    real = {name: getattr(os, name) for name in ("replace", "rename", "remove")}
    monkeypatch.setattr(launcher, "_try_new_version", lambda root: None)
    finished_new = finished_old = 0
    for cut in range(1, 200):
        root = make_app(tmp_path / str(cut))
        old = without_leftovers(tree(root))
        calls = []

        def counted(name):
            def change(*args, **options):
                calls.append(name)
                if len(calls) >= cut:
                    raise PowerCut
                return real[name](*args, **options)
            return change

        with monkeypatch.context() as patch:
            for name in real:
                patch.setattr(launcher.os, name, counted(name))
            try:
                launcher.install(root)
                break  # it was never cut off
            except PowerCut:
                pass
        launcher.recover(root)
        assert not (root / "data/updates/journal.json").exists()
        files = without_leftovers(tree(root))
        assert not [name for name in files if name.endswith(launcher.PARTIAL)]
        if files == old:
            finished_old += 1
        else:
            assert is_new(root), f"half an update after cut {cut}: {sorted(files)}"
            finished_new += 1
    assert finished_old > 5
    assert launcher.recover(root) is None


def test_a_power_cut_while_undoing_can_be_undone_later(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "_try_new_version", lambda root: (_ for _ in ()).throw(PowerCut()))
    replace = os.replace
    for cut in range(1, 100):
        root = make_app(tmp_path / str(cut))
        old = without_leftovers(tree(root))
        with pytest.raises(PowerCut):
            launcher.install(root)
        calls = []

        def change(*args):
            calls.append(1)
            if len(calls) >= cut:
                raise PowerCut
            return replace(*args)

        with monkeypatch.context() as patch:
            patch.setattr(launcher.os, "replace", change)
            try:
                launcher.recover(root)
                break
            except PowerCut:
                pass
        launcher.recover(root)
        assert without_leftovers(tree(root)) == old
    assert cut > 3


def test_a_file_in_use_for_a_moment_is_waited_for(app, monkeypatch):
    """Virus scanners open new files for a moment."""
    replace, refused = os.replace, []

    def busy(*args):
        if len(refused) < 3:
            refused.append(1)
            raise PermissionError(13, "in use")
        return replace(*args)

    monkeypatch.setattr(launcher.os, "replace", busy)
    monkeypatch.setattr(launcher, "RETRY_SECONDS", 0.01)
    monkeypatch.setattr(launcher, "_try_new_version", lambda root: None)
    assert launcher.install(app) and is_new(app)


SERVER = """
    import os, sys
    sys.path.insert(0, {repo!r})
    import launcher
    from pathlib import Path
    root = Path(__file__).parent
    if "--serve" in sys.argv:
        with open(root / "starts.txt", "a") as f:
            f.write("{name}\\n")
        {serve}
    elif "--trial" in sys.argv:
        sys.exit(0)
    elif "--install-update" in sys.argv:
        launcher.install(root)
    else:
        sys.exit(launcher.supervise(root))
"""


def server(name, serve):
    return textwrap.dedent(SERVER).format(repo=str(Path(launcher.__file__).parent), name=name, serve=serve)


def test_the_new_version_runs_after_the_server_asks_for_the_update(tmp_path):
    root = make_app(tmp_path / "app", server("new", "sys.exit(5)"), packages=False)
    write(root / "main_web.py", server("old", f"os._exit({launcher.UPDATE_EXIT})"))
    done = subprocess.run([sys.executable, str(root / "main_web.py")], timeout=60, capture_output=True, text=True)
    assert done.returncode == 5, done.stdout + done.stderr
    assert (root / "starts.txt").read_text().split() == ["old", "new"]


def test_the_server_stops_when_the_launcher_is_killed(tmp_path):
    """Otherwise it would keep running unseen, and keep the port. Until then,
    numpy must be able to load: its libraries look at standard input, which on
    Windows waits for whoever is reading from it."""
    root = tmp_path / "app"
    write(root / "main_web.py", server("old", "launcher.when_launcher_ends(lambda: os._exit(0)); import time; time.sleep(0.3); import numpy; "
                                              "(root / 'up').write_text(str(os.getpid())); time.sleep(60)"))
    running = subprocess.Popen([sys.executable, str(root / "main_web.py")])
    try:
        for _ in range(200):
            if (root / "up").exists() and (root / "up").read_text():
                break
            time.sleep(0.05)
        import psutil

        child = psutil.Process(int((root / "up").read_text()))
        running.kill()
        child.wait(10)
    finally:
        running.kill()


def test_an_update_ends_with_the_program_that_installs_it(tmp_path):
    """At every step down to the trial of the new version. The next start puts
    everything back, and nothing may be changing it at the same time."""
    root = make_app(tmp_path / "app", packages=False)
    old = without_leftovers(tree(root))
    pids = root / "data/updates/pids.txt"
    program = f"""
        import os, sys, time
        sys.path.insert(0, {str(Path(launcher.__file__).parent)!r})
        import launcher
        from pathlib import Path
        root = Path({str(root)!r})
        with open({str(pids)!r}, "a") as file:
            file.write(f"{{os.getpid()}}\\n")
        if "--watched" in sys.argv:
            launcher.when_launcher_ends(lambda: os._exit(1))
        if "--trial" in sys.argv:
            time.sleep(60)
        elif "--install-update" in sys.argv:
            launcher.install(root)
        else:
            launcher._run_watched(root, {str(tmp_path / "start.py")!r}, "--install-update")
    """
    write(tmp_path / "start.py", textwrap.dedent(program))
    write(root / "data/updates/new/main_web.py", textwrap.dedent(program))
    running = subprocess.Popen([sys.executable, str(tmp_path / "start.py")])
    try:
        for _ in range(400):
            if pids.exists() and len(pids.read_text().split()) == 3:
                break
            time.sleep(0.05)
        import psutil

        first, *others = [psutil.Process(int(pid)) for pid in pids.read_text().split()]
        assert len(others) == 2
        if sys.platform == "win32":
            assert launcher._is_installing(root)
        first.kill()
        assert not psutil.wait_procs(others, 10)[1]
    finally:
        running.kill()
    launcher.recover(root)
    assert without_leftovers(tree(root)) == old


@pytest.mark.skipif(sys.platform != "win32", reason="the icon is only made for Windows")
def test_half_an_update_of_the_icon_is_undone(tmp_path, monkeypatch):
    """Its file has to fit launcher.py before anything else can be undone."""
    root = make_app(tmp_path / "app")
    old = without_leftovers(tree(root))
    monkeypatch.setattr(launcher, "_try_new_version", lambda root: (_ for _ in ()).throw(PowerCut()))
    with pytest.raises(PowerCut):
        launcher.install(root)
    monkeypatch.setitem(sys.modules, "tray", None)  # importing it fails
    started = []
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda command, **options: started.append(command))
    with open(root / "data/updates/installing", "w"):
        with pytest.raises(ImportError):
            launcher._run_icon(["--tray"], root)
    assert started == [] and is_new(root), "it may still be at work"
    assert launcher._run_icon(["--tray"], root) == 0
    assert started == [[sys.executable, str(root / "main_web.py"), "--tray"]]
    assert without_leftovers(tree(root)) == old
    with pytest.raises(ImportError):
        launcher._run_icon(["--tray"], root)


def test_an_interrupted_update_is_undone_before_the_server_starts(tmp_path, monkeypatch):
    root = make_app(tmp_path / "app")
    old = without_leftovers(tree(root))
    monkeypatch.setattr(launcher, "_try_new_version", lambda root: (_ for _ in ()).throw(PowerCut()))
    with pytest.raises(PowerCut):
        launcher.install(root)
    seen = []
    monkeypatch.setattr(launcher, "_run_server", lambda root, *options: seen.append(without_leftovers(tree(root))) or 0)
    assert launcher.supervise(root) == 0
    assert seen == [old]


def test_users_are_changed_for_this_folder_wherever_the_terminal_is(tmp_path):
    """The server runs in the program folder too. Elsewhere, a new password
    would be saved where nothing reads it."""
    script = ("import os, sys; sys.path.insert(0, sys.argv[1]); import launcher; from backend import users, users_terminal\n"
              "users_terminal.run = lambda: print(os.path.abspath(users.FILE))\n"
              "launcher.main(['--users'])")
    repo = Path(launcher.__file__).parent
    done = subprocess.run([sys.executable, "-c", script, str(repo)], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.stdout.splitlines()[-1:] == [str(repo / "data" / "auth.json")], done.stderr


def test_installing_says_how_far_it_is_only_to_the_icon(app, monkeypatch, capsys):
    assert launcher.install(app)
    assert launcher.PROGRESS not in capsys.readouterr().out, "in a terminal, that would only be in the way"


def test_trying_a_version_starts_no_work_on_the_library(monkeypatch):
    """The update may still be undone, and with it the database."""
    import asyncio

    import backend.api as api

    async def start_and_stop():
        async with api.lifespan(api.app):
            pass

    started = []
    monkeypatch.setattr(launcher, "trying", True)
    monkeypatch.setattr(api.db, "init_db", lambda: started.append("database"))
    monkeypatch.setattr(api, "periodic_scan", lambda: started.append("scan"))
    monkeypatch.setattr(api.models, "start", lambda: started.append("models"))
    monkeypatch.setattr(api.updates, "clean_up", lambda: started.append("clean up"))
    asyncio.run(start_and_stop())
    assert started == ["database"]


@pytest.mark.parametrize("settings, host", [({}, "0.0.0.0"), ({"OTHER_DEVICES": True}, "0.0.0.0"),
                                            ({"OTHER_DEVICES": False}, "127.0.0.1")])
def test_other_devices_can_be_kept_out(settings, host):
    assert launcher.host_for(settings) == host


@pytest.mark.parametrize("installed, chosen, own", [(True, None, True), (False, None, False), (True, "HF_HOME", False),
                                                    (True, "HF_HUB_CACHE", False)])
def test_an_installed_copy_keeps_its_models_unless_a_place_was_chosen(tmp_path, monkeypatch, installed, chosen, own):
    monkeypatch.setattr(launcher.os, "environ", {chosen: "elsewhere"} if chosen else {})
    if installed:
        (tmp_path / "release.json").touch()
    launcher._choose_place_for_models(tmp_path)
    assert (launcher.os.environ.get("HF_HUB_CACHE") == str(tmp_path / "models")) == own
