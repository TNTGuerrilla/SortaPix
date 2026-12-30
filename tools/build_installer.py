"""Build the setup wizard for Windows: SortaPix-<version>-setup.exe.

    python tools/build_installer.py [--commit REV] [--out FOLDER] [--python FOLDER]

It contains the same files as the release for the updater, and a Python of its
own. --python is a standalone build of it, as uv installs them. Without it, the
one that runs this is used. Needs Inno Setup 6.6 or newer, and the packages of
SortaPix.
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


def number_of(word, font):
    """Which character of the font is shown for this word."""
    from fontTools.ttLib import TTFont

    with TTFont(font) as file:
        names = file.getBestCmap()
        first, *others = [names[ord(letter)] for letter in word]
        for lookup in file["GSUB"].table.LookupList.Lookup:
            for table in lookup.SubTable:
                table = getattr(table, "ExtSubTable", table)
                for ligature in getattr(table, "ligatures", {}).get(first, []):
                    if ligature.Component == others:
                        return file.getGlyphID(ligature.LigGlyph)
    sys.exit(f"The font has nothing for {word!r}.")


def draw_logo(size, font):
    """The logo of the pages, which is a character of the font with the icons."""
    from matplotlib.ft2font import FT2Font
    from matplotlib.path import Path as Outline
    from PIL import Image, ImageChops, ImageDraw

    character = FT2Font(str(font))
    character.set_size(size * 4, 72)
    character.load_glyph(number_of("hub", font))
    outline = Outline(*character.get_path())
    (left, bottom), (right, top) = outline.get_extents().get_points()
    scale = size * 4 / max(right - left, top - bottom)
    shape = Image.new("1", (size * 4, size * 4))
    for polygon in outline.to_polygons():
        part = Image.new("1", shape.size)
        ImageDraw.Draw(part).polygon([((x - left) * scale, (top - y) * scale) for x, y in polygon], fill=1)
        shape = ImageChops.logical_xor(shape, part)  # one inside another is a hole
    logo = Image.new("RGBA", (size, size), "#19CFFF")
    logo.putalpha(shape.convert("L").resize((size, size), Image.Resampling.LANCZOS))
    return logo


def draw_pictures(font, folder):
    """For the first and last page, and for the corner of the others."""
    from PIL import Image

    side, logo = Image.new("RGB", (328, 604), "#060F1F"), draw_logo(190, font)
    side.paste(logo, (69, 207), logo)
    side.save(folder / "side.png")
    draw_logo(116, font).save(folder / "corner.png")


def build(out, commit="HEAD", python=sys.base_prefix):
    python, out = Path(python).resolve(), Path(out).resolve()
    check_python(python)
    release = build_release.build(out, commit)
    with tempfile.TemporaryDirectory() as unpacked:
        with zipfile.ZipFile(release) as archive:
            archive.extractall(unpacked)
        draw_pictures(Path(unpacked) / "SortaPix/static/fonts/material-symbols-outlined.ttf", Path(unpacked))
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
