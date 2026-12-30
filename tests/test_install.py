"""install.py, which puts the packages in place for the installers."""
import sys
import threading
import time

import pytest

import install


@pytest.fixture
def app(tmp_path, monkeypatch):
    """A folder like an unpacked release, whose requirements ask for nothing."""
    monkeypatch.setattr(install, "ROOT", tmp_path)
    (tmp_path / "requirements.txt").write_text("", encoding="utf-8")
    (tmp_path / "requirements-gpu.txt").write_text("", encoding="utf-8")
    (tmp_path / "main_web.py").write_text("raise SystemExit(0)", encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("number, packages", [("8.6", "cu126"), ("12.0", "cu128"), ("5.2", "cu126"), ("3.5", "none"),
                                              ("[N/A]", "none"), ("", "none")])
def test_each_card_gets_the_packages_it_can_use(number, packages):
    assert install.card_for(number) == packages


def test_without_the_program_of_nvidia_there_is_no_card(monkeypatch):
    def missing(*_arguments, **_options):
        raise FileNotFoundError

    monkeypatch.setattr(install.subprocess, "run", missing)
    assert install.find_card() == "none"


@pytest.fixture
def pip(tmp_path):
    """With what it shows above the bar, and the lines in the box below it."""
    progress = install.Progress()
    progress.shown, progress.notes, details = [], [], []
    progress.show = lambda text, percent, detail="": progress.shown.append((text, percent)) or details.append(detail)
    progress.note = progress.notes.append
    pip = install.Pip(progress, 1000, tmp_path)
    pip.shown, pip.notes, pip.details = progress.shown, progress.notes, details
    return pip


def test_downloads_are_shown_with_their_size_and_move_the_bar(pip):
    for line in ("Collecting torch==2.9.1+cu126\n", "Progress 5 of 10\n",
                 "  Downloading https://download.pytorch.org/whl/torch-2.9.1%2Bcu126-cp311-win_amd64.whl.metadata (29 kB)\n",
                 "  Downloading https://download.pytorch.org/whl/torch-2.9.1%2Bcu126-cp311-win_amd64.whl (500.0 MB)\n",
                 "Progress 125000000 of 500000000\n", "Progress 500000000 of 500000000\n",
                 "Using cached open_clip_torch-3.3.0-py3-none-any.whl (1.5 MB)\n",
                 "WARNING: Retrying (Retry(total=5, connect=None)) after connection broken by 'NewConnectionError'\n"):
        pip.read(line)
    assert pip.notes == ["Found torch 2.9.1", "Downloading torch 2.9.1 (500.0 MB)",
                         "open-clip-torch 3.3.0 was downloaded earlier (1.5 MB)",
                         "The connection is interrupted. Trying again."]
    assert ("Downloading torch: 125 of 500 MB", 8) in pip.shown and ("Downloading torch: 500 of 500 MB", 26) in pip.shown
    assert [percent for _text, percent in pip.shown] == sorted(percent for _text, percent in pip.shown)


def test_the_time_left_follows_the_speed_of_the_connection(pip, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(install.time, "monotonic", lambda: now[0])
    pip.read("Using cached numpy-2.3.5-cp311-win_amd64.whl (100.0 MB)\n")  # says nothing about the connection
    pip.read("Downloading torch-2.9.1-cp311-win_amd64.whl (600.0 MB)\n")
    for second in range(1, 31):
        now[0] += 1
        pip.read(f"Progress {second * 2_000_000} of 600000000\n")
    assert pip.details[1] == "" and pip.details[-1] == "About 7 minutes left for the downloads"  # 840 MB at 2 MB/s
    for second in range(1, 31):
        now[0] += 1
        pip.read(f"Progress {60_000_000 + second * 10_000_000} of 600000000\n")
    assert pip.details[-1] == "About a minute left for the downloads", "now it is 10 MB/s"


@pytest.mark.parametrize("seconds, text", [(20, "Less than a minute"), (70, "About a minute"), (130, "About 2 minutes"),
                                           (3300, "About 55 minutes"), (3700, "About an hour"), (9500, "About 3 hours")])
def test_the_time_left_in_words(seconds, text):
    assert install.in_words(seconds) == text


def test_more_than_expected_does_not_run_past_the_downloads(pip):
    pip.read("Using cached torch-2.9.1-cp311-win_amd64.whl (9.0 GB)\n")
    assert pip.shown[-1][1] == install.UNPACKING


def test_unpacking_shows_each_package_and_moves_the_bar(pip, tmp_path):
    def unpacked(name):
        (tmp_path / name).mkdir()
        (tmp_path / name / "INSTALLER").touch()

    unpacked("setuptools-65.0.dist-info")  # is there from the start
    for line in ("Using cached torch-2.9.1%2Bcu126-cp311-win_amd64.whl (2.6 GB)\n",
                 "Using cached MarkupSafe-3.0.4-cp311-win_amd64.whl (15 kB)\n",
                 "Installing collected packages: MarkupSafe, torch, setuptools\n"):
        pip.read(line)
    assert pip.shown[-1] == ("Unpacking MarkupSafe", install.UNPACKING) and pip.notes[-1] == "Unpacking 3 packages"
    (tmp_path / "torch-2.9.1+cu126.dist-info").mkdir()  # has begun, and is not complete
    unpacked("markupsafe-3.0.4.dist-info")
    pip.look()
    text, percent = pip.shown[-1]
    assert text == "Unpacking torch (2.6 GB)" and install.UNPACKING <= percent < install.UNPACKING + 5
    assert pip.notes[-1] == "Unpacked markupsafe 3.0.4"
    (tmp_path / "torch-2.9.1+cu126.dist-info/INSTALLER").touch()
    pip.look()
    assert install.TRYING - 5 < pip.shown[-1][1] <= install.TRYING and pip.notes[-1] == "Unpacked torch 2.9.1"


def test_the_bar_never_goes_back(tmp_path):
    progress = install.Progress(tmp_path / "status")
    progress.show("a", 40)
    progress.show("b", 10)
    assert (tmp_path / "status").read_text(encoding="utf-8") == "40||b"


def test_an_installation_ends_with_an_environment(app):
    status, box = app / "status", app / "box"
    assert install.main(["--card", "none", "--status", str(status), "--lines", str(box)]) == 0
    assert install.python_in(app / ".venv").exists() and not (app / ".venv-unfinished").exists()
    assert status.read_text(encoding="utf-8") == "100||Done"
    lines = box.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "Preparing Python" and lines[-1] == "Done" and "Looking for the packages" in lines


@pytest.fixture
def installed(app):
    assert install.main(["--card", "none"]) == 0
    (app / ".venv/old").touch()
    return app


def test_packages_that_fit_already_are_kept(installed, monkeypatch, capsys):
    monkeypatch.setattr(install.shutil, "disk_usage", lambda _folder: type("Usage", (), {"free": 0}))  # needs none
    assert install.main(["--card", "none"]) == 0
    assert (installed / ".venv/old").exists() and "are there already" in capsys.readouterr().out


@pytest.mark.parametrize("why", ["another package is needed", "it does not work", "it is for another card"])
def test_packages_that_do_not_fit_are_replaced(installed, monkeypatch, why):
    tried = []
    run = install._run

    def noted(command, *others, **named):
        if "--trial" in command:
            tried.append(install.UNFINISHED in str(command[0]))
            if why == "it does not work" and len(tried) == 1:
                return 1
        elif "-r" in command and why == "another package is needed" and "--dry-run" not in command:
            return 0  # as if it were there to download
        return run(command, *others, **named)

    monkeypatch.setattr(install, "_run", noted)
    if why == "another package is needed":
        (installed / "requirements.txt").write_text("a-package-that-is-not-there==1", encoding="utf-8")
    if why == "it is for another card":
        (install.packages_in(installed / ".venv") / "torch-2.9.1+cu126.dist-info").mkdir()
    assert install.main(["--card", "none"]) == 0
    assert not (installed / ".venv/old").exists() and tried == ([False, True] if why == "it does not work" else [True])


@pytest.mark.parametrize("file, content, told", [
    ("requirements.txt", "no such package!", "packages could not be installed"),
    ("main_web.py", "raise SystemExit('ERROR: a broken library')", "does not work on this computer. ERROR: a broken")])
def test_when_it_fails_the_old_environment_stays(app, file, content, told):
    (app / ".venv").mkdir()
    (app / ".venv/old").touch()
    (app / file).write_text(content, encoding="utf-8")
    status = app / "status"
    assert install.main(["--card", "none", "--status", str(status)]) == 1
    assert told in status.read_text(encoding="utf-8")
    assert (app / ".venv/old").exists() and not (app / ".venv-unfinished").exists()


def test_cancelling_ends_it_and_leaves_nothing(app):
    (app / "main_web.py").write_text("import time; open('started', 'w').close(); time.sleep(60)", encoding="utf-8")
    cancel = app / "cancel"

    def press():
        until = time.monotonic() + 40
        while not (app / "started").exists() and time.monotonic() < until:
            time.sleep(0.05)
        cancel.touch()

    threading.Thread(target=press, daemon=True).start()
    began = time.monotonic()
    assert install.main(["--card", "none", "--cancel", str(cancel)]) == 2
    assert time.monotonic() - began < 50 and (app / "started").exists()
    assert not (app / ".venv").exists() and not (app / ".venv-unfinished").exists()


def test_too_little_space_is_said_before_anything_is_downloaded(app, monkeypatch):
    monkeypatch.setattr(install.shutil, "disk_usage", lambda _folder: type("Usage", (), {"free": install.GIGABYTE}))
    with pytest.raises(install.NotInstalled, match="needs 4 GB on this drive.*1.0 GB are free"):
        install.install("none", install.Progress(), app)
    assert not (app / ".venv-unfinished").exists()


def test_the_card_of_the_rtx_50_series_stays_in_the_file_that_updates_compare(app):
    (app / "requirements-gpu.txt").write_text("# torch==2.9.1+cu126\n", encoding="utf-8")
    install.install("cu128", install.Progress(), app)
    assert (app / "requirements-gpu.txt").read_text(encoding="utf-8") == "# torch==2.9.1+cu128\n"


@pytest.mark.parametrize("system, machine, file", [("linux", "x86_64", "requirements-cpu.txt"),
                                                   ("linux", "aarch64", "requirements.txt"),
                                                   ("win32", "AMD64", "requirements.txt")])
def test_linux_without_a_card_does_not_download_packages_for_one(app, monkeypatch, system, machine, file):
    (app / "requirements-cpu.txt").write_text("for the processor", encoding="utf-8")
    monkeypatch.setattr(install.sys, "platform", system)
    monkeypatch.setattr(install.platform, "machine", lambda: machine)
    name, _base, special = install.requirements(app, None)
    assert (name, special) == (file, "for the processor" if "cpu" in file else "")


def test_the_versions_in_all_lists_agree():
    folder = install.Path(install.__file__).parent
    versions = {name: dict(line.split("+")[0].split("==") for line in (folder / name).read_text(encoding="utf-8").splitlines()
                           if line.startswith(("torch==", "torchvision=="))) for name in
                ("requirements.txt", "requirements-cpu.txt", "requirements-gpu.txt")}
    assert versions["requirements.txt"] == versions["requirements-cpu.txt"] == versions["requirements-gpu.txt"]


def test_it_needs_no_package():
    import subprocess

    script = "import sys; sys.path.insert(0, sys.argv[1]); import install; print('ok')"
    done = subprocess.run([sys.executable, "-S", "-c", script, str(install.ROOT)], capture_output=True, text=True)
    assert done.stdout.strip() == "ok", done.stderr
