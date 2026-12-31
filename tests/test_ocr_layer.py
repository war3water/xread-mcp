"""xread runs no OCR; an OCR layer already in a PDF is passed through and labelled. A page whose text is mostly drawn invisible (render
mode 3) over a picture gets text-layer="ocr", so the model knows the text is a scanner's guess and the page image is the authority."""
import re

import pytest

from conftest import write_pdf

LINES = ["TABLE II. MAXIMUM LIFT AND STALLING", "Model XIII split flap 5.4 1.96", "Geometric washout 0.0 degrees"]
SCAN = [{"picture": (0, 0, 400, 300)}] + [{"text": s, "at": (40, 250 - 30 * k), "mode": 3} for k, s in enumerate(LINES)]


def page_tags(engine, pdf):
    return re.findall(r"<page [^>]*>", engine.render(engine.convert(pdf), "p1-p9")["text"])


@pytest.fixture(scope="module")
def pages_pdf(tmp_path_factory):
    return write_pdf(tmp_path_factory.mktemp("d1") / "ocr_cases.pdf", [
        SCAN,                                                                              # p1 a scan with its OCR layer
        [{"text": s, "at": (40, 250 - 30 * k)} for k, s in enumerate(LINES)],            # p2 born-digital text
        SCAN + [{"text": "Downloaded from an archive, 2026", "at": (40, 20), "size": 8}],  # p3 a scan plus a visible stamp line
        [{"text": s * 2, "at": (20, 250 - 20 * k), "size": 9} for k, s in enumerate(LINES)]
        + [{"picture": (300, 20, 380, 80)}, {"text": "Fig 1", "at": (310, 40), "mode": 3}],  # p4 born-digital, a small OCR'd figure
        [{"text": "Visible line.", "at": (40, 250)}, {"text": "invisible text, no picture under it", "at": (40, 200), "mode": 3}],  # p5
    ])


def test_scan_page_labelled_ocr(engine, pages_pdf):
    tags = page_tags(engine, pages_pdf)
    assert 'text-layer="ocr"' in tags[0], tags[0]
    assert 'text-layer="ocr"' in tags[2], tags[2]  # the visible stamp line does not change what most of the page is


def test_other_pages_not_labelled_ocr(engine, pages_pdf):
    """Guard (passes before and after): born-digital pages, a small OCR'd figure, and invisible text with no picture under it
    are not OCR pages."""
    tags = page_tags(engine, pages_pdf)
    for k in (1, 3, 4):
        assert "text-layer" not in tags[k], tags[k]
