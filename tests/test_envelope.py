"""The envelope names the file that was asked for, also for a renamed copy, and read= lists exactly the units returned."""
import re
import shutil

import pytest

from conftest import SAMPLE


def envelope_attr(text, name):
    return re.search(rf'<xread [^>]*\b{name}="([^"]*)"', text).group(1)


def test_renamed_copy_is_named_as_requested(engine, tmp_path):
    first, second = tmp_path / "report_2024.pdf", tmp_path / "copy of report.pdf"
    shutil.copy(SAMPLE, first); shutil.copy(SAMPLE, second)
    engine.render(engine.convert(first), "p1")
    text = engine.render(engine.convert(second), "p1")["text"]  # same bytes: a cache hit
    assert envelope_attr(text, "file") == "copy of report.pdf"


@pytest.mark.parametrize("pages, read", [("p2,p5", "p2,p5"), ("p2-p4,p7", "p2-p4,p7"), ("p9,p3", "p3,p9"), ("p4", "p4"), ("p3-p5", "p3-p5")])
def test_read_lists_the_pages_returned(engine, pages, read):
    text = engine.render(engine.convert(SAMPLE), pages, images=False)["text"]
    assert envelope_attr(text, "read") == read
    assert [f"p{n}" for n in re.findall(r'<page n="(\d+)"', text)] == [x for x in expand(read)]


def expand(read):
    out = []
    for part in read.split(","):
        a, _, b = part.partition("-")
        out += [f"p{k}" for k in range(int(a[1:]), int((b or a)[1:]) + 1)]
    return out
