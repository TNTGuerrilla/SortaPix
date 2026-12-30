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


def test_the_shown_text_follows_pip():
    shown = []
    progress = install.Progress()
    progress.say = lambda text, percent=-1: shown.append((text, percent))
    pip = install.Pip(progress)
    for line in ("Collecting torch==2.9.1+cu126\n", "Progress 5 of 10\n",
                 "  Downloading https://download.pytorch.org/whl/torch-2.9.1%2Bcu126-cp311-win_amd64.whl (2.6 GB)\n",
                 "Progress 1 of 4\n", "Progress 4 of 4\n", "Using cached open_clip_torch-3.3.0-py3-none-any.whl (1 MB)\n",
                 "WARNING: Retrying (Retry(total=5, connect=None)) after connection broken by 'NewConnectionError'\n",
                 "Installing collected packages: a, b\n"):
        pip.read(line)
    assert shown == [("Downloading torch", -1), ("Downloading torch", 25), ("Downloading torch", 100),
                     ("Downloading open-clip-torch", -1),
                     ("The connection is interrupted. Trying again.", -1),
                     ("Unpacking everything. This can take several minutes.", -1)]


def test_an_installation_ends_with_an_environment(app):
    status = app / "status"
    assert install.main(["--card", "none", "--status", str(status)]) == 0
    assert install.python_in(app / ".venv").exists() and not (app / ".venv-unfinished").exists()
    assert status.read_text(encoding="utf-8") == "100|Done"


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
