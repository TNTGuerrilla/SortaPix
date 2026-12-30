"""Build the file that the updater downloads: sortapix-<version>.zip.

    python tools/build_release.py [--commit REV] [--out FOLDER]

It is made from a commit, never from the working folder, so nothing private can
end up in it. To publish a version, raise VERSION in config.py, commit, run
this, sign the file with tools/sign_release.py, and attach both files to a
GitHub release with the tag v<version>. The updater ignores releases without
them. New users also need the setup program from tools/build_installer.py, and
installer/install.sh, attached under these names.
"""
import argparse
import json
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PYTHON = "3.11"  # the oldest that works
# The user's own files, which an update must not replace, and what only
# development needs.
LEFT_OUT = ("data/config.json", "tests", "pytest.ini", ".gitignore", "installer")


def git(*arguments, repo=REPO):
    # Without the setting, git on Windows would change the line endings.
    return subprocess.run(["git", "-c", "core.autocrlf=false", "-C", str(repo), *arguments], check=True,
                          capture_output=True, encoding="utf-8").stdout


def build(out, commit="HEAD", repo=REPO):
    version = re.search(r'^VERSION = "([0-9]+\.[0-9]+\.[0-9]+)"', git("show", f"{commit}:config.py", repo=repo), re.M)[1]
    files = [name for name in git("ls-tree", "-r", "-z", "--name-only", commit, repo=repo).split("\0")
             if name and not any(name == item or name.startswith(item + "/") for item in LEFT_OUT)]
    about = json.dumps({"version": version, "python": PYTHON, "files": files})
    target = Path(out).resolve() / f"sortapix-{version}.zip"
    target.parent.mkdir(parents=True, exist_ok=True)
    git("archive", "--format=zip", "--prefix=SortaPix/", f"--add-virtual-file=SortaPix/release.json:{about}",
        "-o", str(target), commit, "--", ".", *(f":(exclude){item}" for item in LEFT_OUT), repo=repo)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--out", default=REPO / "dist")
    options = parser.parse_args()
    print(build(options.out, options.commit))
