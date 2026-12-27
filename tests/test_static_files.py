"""Scripts and styles: a browser may keep them, but never mixes old and new ones."""
import os
import re
import shutil
from pathlib import Path

import pytest

from backend import pages
from test_login import visitor  # noqa: F401 - a fixture

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = sorted((ROOT / "templates").glob("*.html"))


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda path: path.name)
def test_every_script_and_style_is_asked_for_by_version(template):
    text = template.read_text(encoding="utf-8")
    for address in re.findall(r'"(/static/[^"]+\.(?:js|css)[^"]*)"', text):
        assert address.endswith("?v={{ files_version() }}"), address


def test_the_version_changes_with_any_script_or_style(tmp_path):
    folder = tmp_path / "static"
    shutil.copytree(ROOT / "static", folder, ignore=shutil.ignore_patterns("thumbs", "fonts", "licenses"))
    before = pages.files_version(folder)
    assert re.fullmatch(r"[0-9a-f]{12}", before) and pages.files_version(folder) == before
    script = folder / "modal.js"
    script.write_text(script.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    after = pages.files_version(folder)
    assert after != before
    # The same size, at another time.
    os.utime(script, (1, 1))
    assert pages.files_version(folder) not in (before, after)


@pytest.mark.slow
def test_a_named_version_is_kept_and_anything_else_is_asked_for_each_time(visitor):  # noqa: F811
    client = visitor()
    page = client.get("/").text
    named = re.search(r'"(/static/modal\.js\?v=[0-9a-f]{12})"', page).group(1)
    assert "max-age=31536000" in client.get(named).headers["cache-control"]
    for address in ("/static/modal.js", "/static/fonts.css?w=1"):
        kept = client.get(address).headers["cache-control"]
        assert "no-cache" in kept and "max-age" not in kept
    assert "max-age" not in client.get("/static/missing.js?v=1").headers.get("cache-control", "")
