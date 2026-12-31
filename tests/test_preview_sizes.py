"""How many pages one contact sheet holds follows from the page's size, the same in every harness: 20 A4 or letter pages or slides, fewer
of larger pages, so that a page is as large on it as an A4 page is. Every scan over 10 pages gets previews."""
import re

import pytest
from PIL import Image

from conftest import write_pdf

A4, A3, A1 = (595, 842), (842, 1191), (2384, 1684)


def scan(path, sizes):
    return write_pdf(path, [[{"picture": (20, 20, w - 20, h - 20)}] for w, h in sizes], sizes=sizes)


def sheets(text):
    return re.findall(r'<overview pages="([^"]+)"', text)


@pytest.mark.parametrize("size, n, want", [(A4, 20, ["p1-p20"]), (A3, 20, ["p1-p12", "p13-p20"]), (A1, 11, ["p1-p4", "p5-p8", "p9-p11"])])
def test_pages_per_picture_follow_the_page_size(engine, tmp_path, size, n, want):
    r = engine.render(engine.convert(scan(tmp_path / "scan.pdf", [size] * n)))
    assert sheets(r["text"]) == want and len(r["images"]) == len(want), r["text"]
    for f in r["images"]:
        with Image.open(f) as im: assert max(im.size) <= 1600, im.size


def test_a_cover_of_another_size_does_not_decide(engine, tmp_path):
    r = engine.render(engine.convert(scan(tmp_path / "scan.pdf", [A4] + [A3] * 12)))
    assert sheets(r["text"]) == ["p1-p12", "p13-p13"], r["text"]


def test_the_note_names_the_pages_past_the_first_pictures(engine, tmp_path):
    meta = engine.convert(scan(tmp_path / "long.pdf", [A3] * 65)); r = engine.render(meta)
    assert len(r["images"]) == 5 and sheets(r["text"])[-1] == "p49-p60" and 'pages="overview p61-p65"' in r["text"], r["text"][-600:]
    assert sheets(engine.render(meta, "overview p61-p65")["text"]) == ["p61-p65"]


def test_a_zoom_returns_the_area_alone(engine, tmp_path):
    r = engine.render(engine.convert(scan(tmp_path / "scan.pdf", [A4] * 12)), "p11", region="0,0,0.5,0.5")
    assert len(r["images"]) == 1 and "<page" not in r["text"], r["text"]
