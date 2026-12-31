"""xread's `read` replaces pi's for the session. The tool's text starts from pi's own read text; fixed hints live in the guidelines, not in
each result."""
import json
import re
import shutil

import pytest

from conftest import EXTENSION, SAMPLE


@pytest.fixture
def definition(extension_call):
    return extension_call("--definition")


def test_starts_from_pis_own_read(definition):
    d, pi = definition["xread"], definition["pi"]
    assert d["description"].startswith(pi["description"]), d["description"][:200]
    assert d["promptSnippet"].startswith(pi["promptSnippet"]), d["promptSnippet"]
    assert d["promptGuidelines"][:len(pi["promptGuidelines"])] == pi["promptGuidelines"], d["promptGuidelines"]


def test_search_hint_runs_as_written(definition, engine):
    """The searches as the tool text writes them, with a phrase from p40, find p40: the short one and the passages."""
    pages = definition["xread"]["parameters"]["properties"]["pages"]["description"]
    hints = re.findall(r'"(find[^":]*:)<words>"', pages); assert hints == ["find:", "find 20:"], pages
    for hint in hints:
        r = engine.read_path(str(SAMPLE), None, hint + "lessons were shared with Westmoor")
        assert '<hit unit="p40"' in r["text"], r["text"][:1500]


def test_the_tool_text_offers_pages_find_and_region(definition):
    """What the model is told it can ask for: pages, slides and sheet ranges, find, and a zoom into a region."""
    d = definition["xread"]; pages = d["parameters"]["properties"]["pages"]["description"]; guide = " ".join(d["promptGuidelines"])
    assert '"p3-p5"' in pages and '"s2-s4"' in pages and '"Data!C5:F20"' in pages and '"find:<words>"' in pages, pages
    assert "find:" in guide and "region" in guide and '"x0,y0,x1,y1"' in d["parameters"]["properties"]["region"]["description"], guide


def test_without_a_python_the_read_says_how_to_get_one(extension_call, tmp_path):
    """An extension that knows no Python, or one that is gone, says so in one line.
    A checkout's own .venv counts, so the extension is copied away from it."""
    alone = tmp_path / "ext" / "xread.ts"; alone.parent.mkdir(); shutil.copyfile(EXTENSION, alone)
    for python in ("", str(tmp_path / "gone" / "python.exe")):
        r = extension_call(SAMPLE, extension=alone, XREAD_PY=python)
        assert r["texts"][0].startswith("digest-62-pages.pdf could not be read: xread did not find the Python") and "adapters/install.py --harness pi" in r["texts"][0], r


def test_the_screen_shows_the_pages_asked_for(extension_call, tmp_path):
    """pi's line for a call names the pages and the area asked for. A text file's line stays pi's own."""
    (tmp_path / "notes.txt").write_text("one\ntwo\n"); (tmp_path / "report.pdf").write_bytes(b"%PDF-1.4\n")
    line = lambda name, **args: extension_call("--call", json.dumps({"path": str(tmp_path / name), **args}))[0].split(name)[1]
    assert line("report.pdf", pages="p3-p5") == " p3-p5"
    assert line("report.pdf", pages="p3", region="0,0,0.5,0.5", offset=0, limit=0) == " p3 region 0,0,0.5,0.5"
    assert line("report.pdf", pages="find:two\nwords\x1b[31m") == " find:two words [31m"  # one line, and no control codes of a model's on the screen
    assert line("report.pdf", pages="", region=None, offset=0, limit=0) == ""
    assert line("notes.txt", pages="", offset=2, limit=1) == ":2-2"
