"""Build the setup wizard for Windows: SortaPix-<version>-setup.exe.

    python tools/build_installer.py [--commit REV] [--out FOLDER] [--python FOLDER]

It contains the same files as the release for the updater, and a Python of its
own. --python is a standalone build of it, as uv installs them. Without it, the
one that runs this is used. Needs Inno Setup 6.6 or newer, and Pillow.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import build_release

SCRIPT = build_release.REPO / "installer/sortapix.iss"
ITS_OWN = {"pip", "setuptools", "pkg_resources", "_distutils_hack", "distutils-precedence.pth", "README.txt", "__pycache__"}


def compiler():
    places = [os.environ.get(name) for name in ("ProgramFiles(x86)", "ProgramFiles")]
    places.append(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"))
    found = shutil.which("iscc") or next((path for place in places if place
                                          and (path := Path(place) / "Inno Setup 6/ISCC.exe").exists()), None)
    if found is None:
        sys.exit("Inno Setup 6 is not installed. It is on https://jrsoftware.org/isinfo.php")
    return found


def check_python(folder):
    """Nothing that someone installed may go along."""
    if not (folder / "python.exe").exists() or not (folder / "Lib/venv").exists():
        sys.exit(f"{folder} is not a Python that can go along.")
    extra = [item.name for item in (folder / "Lib/site-packages").iterdir()
             if item.name not in ITS_OWN and not item.name.startswith(("pip-", "setuptools-"))]
    if extra:
        sys.exit(f"This Python has packages of its own: {', '.join(extra)}")


def draw_pictures(icon, folder):
    """The logo, for the first and last page and for the corner of the others."""
    from PIL import Image

    with Image.open(icon) as file:
        file.size = max(file.info.get("sizes", {file.size}))
        logo = file.convert("RGBA")
    side = Image.new("RGB", (328, 604), "#060F1F")
    large = logo.resize((200, 200), Image.Resampling.LANCZOS)
    side.paste(large, (64, 202), large)
    side.save(folder / "side.png")
    logo.resize((116, 116), Image.Resampling.LANCZOS).save(folder / "corner.png")


def build(out, commit="HEAD", python=sys.base_prefix):
    python, out = Path(python).resolve(), Path(out).resolve()
    check_python(python)
    release = build_release.build(out, commit)
    with tempfile.TemporaryDirectory() as unpacked:
        with zipfile.ZipFile(release) as archive:
            archive.extractall(unpacked)
        draw_pictures(Path(unpacked) / "SortaPix/static/favicon.ico", Path(unpacked))
        version = release.stem.removeprefix("sortapix-")
        subprocess.run([str(compiler()), "/Qp", f"/DVersion={version}", f"/DProgram={Path(unpacked) / 'SortaPix'}",
                        f"/DPython={python}", f"/DPictures={unpacked}", f"/DOutput={out}", str(SCRIPT)], check=True)
    return out / f"SortaPix-{version}-setup.exe"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--out", default=build_release.REPO / "dist")
    parser.add_argument("--python", default=sys.base_prefix)
    options = parser.parse_args()
    print(build(options.out, options.commit, options.python))
