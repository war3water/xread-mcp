"""PowerPoint's and LibreOffice's PDF exports leave out a slide hidden in PowerPoint (show="0"), so page n of the export is not always
slide n. The hidden slide is marked and has no page image; every other slide gets the page that shows it."""
import re
from pathlib import Path

import pytest


def deck(path, slides, hidden):
    """slides numbered 1..slides, each with the title "Slide k"; the numbers in hidden are hidden slides."""
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    for k in range(1, slides + 1):
        s = prs.slides.add_slide(prs.slide_layouts[5]); s.shapes.title.text = f"Slide {k}"
        s.shapes.add_textbox(Inches(1), Inches(2), Inches(6), Inches(1)).text_frame.text = f"Body of slide {k}."
        if k in hidden: s._element.set("show", "0")
    prs.save(path)
    return path


def slide_tags(text):
    return {int(re.search(r'n="(\d+)"', t).group(1)): t for t in re.findall(r"<slide [^>]*>", text)}


def test_hidden_slide_marked(engine, tmp_path, monkeypatch):
    """Without a renderer (no page images): the hidden slide's tag says so, in a short deck and in a long deck's whole text;
    the outline of a long deck with more text does too."""
    monkeypatch.setattr(engine, "RENDERER", "none")
    tags = slide_tags(engine.render(engine.convert(deck(tmp_path / "three.pptx", 3, {2})))["text"])
    assert 'hidden="yes"' in tags[2] and 'hidden' not in tags[1] + tags[3], tags
    twelve = engine.convert(deck(tmp_path / "twelve.pptx", 12, {2}))
    assert 'hidden="yes"' in slide_tags(engine.render(twelve)["text"])[2]
    monkeypatch.setattr(engine, "WHOLE_TEXT_BYTES", 0)
    outline = engine.render(twelve)["text"]
    assert re.search(r"^s2 .*\(hidden slide\)", outline, re.M), outline


@pytest.fixture
def office(engine):
    if engine.detect_renderer() != "office": pytest.skip("needs Microsoft Office")


def shown_on(cache, tag):
    """The text of the export page that a slide tag's image-file names."""
    import pypdfium2 as pdfium
    page = int(re.search(r'image-file="pages/p(\d+)\.webp"', tag).group(1))
    return pdfium.PdfDocument(str(Path(cache) / "rendered.pdf"))[page - 1].get_textpage().get_text_range()


def test_page_images_follow_the_slides(office, engine_cli, tmp_path):
    r = engine_cli(deck(tmp_path / "three.pptx", 3, {2}))
    assert "error" not in r, r["error"]
    cache = re.search(r'cache="([^"]+)"', r["text"]).group(1); tags = slide_tags(r["text"])
    assert "image=" not in tags[2], tags[2]
    for k in (1, 3):
        assert f"Slide {k}" in shown_on(cache, tags[k]), (k, tags[k], shown_on(cache, tags[k]))
    assert len(r["images"]) == 2


def test_long_deck_pages_after_a_hidden_slide(office, engine_cli, tmp_path):
    r = engine_cli(deck(tmp_path / "twelve.pptx", 12, {2}), pages="s11-s12")
    assert "error" not in r, r["error"]
    cache = re.search(r'cache="([^"]+)"', r["text"]).group(1); tags = slide_tags(r["text"])
    for k in (11, 12):
        assert f"Slide {k}" in shown_on(cache, tags[k]), (k, tags[k], shown_on(cache, tags[k]))
