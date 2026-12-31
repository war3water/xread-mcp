"""Contact sheets: page thumbnails, up to 20 per image, each labelled with its id, so that a page is found on the sheet and read on the
full page. The first read of a long document whose pages have no text adds sheets of its first 100 pages; a document with text gets
them when they are asked for, with pages="overview". XREAD_CONTACT_SHEETS=off turns them off."""
import os
import re

import pytest
from PIL import Image

from conftest import SAMPLE, write_pdf


def scans(path, n):
    """An n-page PDF of pictures only, as a deck saved as one picture per page or a scan without OCR."""
    return write_pdf(path, [[{"picture": (20, 20, 380, 280)}] for _ in range(n)])


def overview_lines(text):
    return re.findall(r'<overview pages="([^"]+)" image="(\d+)" image-file="([^"]+)"/>', text)


def test_an_image_only_outline_comes_with_sheets(engine, tmp_path):
    r = engine.render(engine.convert(scans(tmp_path / "deck.pdf", 30)))
    assert r["mode"] == "outline" and "<outline>" in r["text"], r["text"][:300]
    assert [p for p, _, _ in overview_lines(r["text"])] == ["p1-p20", "p21-p30"], r["text"]
    assert len(r["images"]) == 2 and 'images="2"' in r["text"]
    for f in r["images"]:
        assert os.path.getsize(f) <= 500000, (f, os.path.getsize(f))
        with Image.open(f) as im:
            w, h = im.size
            assert max(w, h) <= 1600 and -(-w // 32) * -(-h // 32) <= 2500, im.size


def test_sheets_come_unasked_only_where_pages_have_no_text(engine, tmp_path, monkeypatch):
    deck = engine.convert(scans(tmp_path / "deck.pdf", 30))
    assert [p for p, _, _ in overview_lines(engine.render(deck)["text"])] == ["p1-p20", "p21-p30"]
    assert [p for p, _, _ in overview_lines(engine.render(deck, "overview p21-p30")["text"])] == ["p21-p30"]
    assert overview_lines(engine.render(engine.convert(SAMPLE), "overview p1-p12")["text"])[0][0] == "p1-p12"  # asked for: for every document
    r = engine.render(engine.convert(SAMPLE))
    assert r["mode"] == "outline" and r["images"] == [] and "<overview" not in r["text"]
    monkeypatch.setattr(engine, "CONTACT_SHEETS", False)
    assert engine.render(engine.convert(scans(tmp_path / "deck_off.pdf", 30)))["images"] == []


def test_slides_saved_as_pictures_count_as_pages_without_text(engine, tmp_path):
    """A slide that holds only a picture has no text of its own; the <embedded-image/> element the engine writes for the picture
    is not text, so such slides get contact sheets with the outline and find: does not search the element."""
    if not engine.detect_renderer(): pytest.skip("needs Microsoft Office or LibreOffice for the page export")
    from pptx import Presentation
    from pptx.util import Inches
    pic = tmp_path / "pic.png"; Image.effect_noise((640, 480), 60).convert("RGB").save(pic)
    prs = Presentation()
    for _ in range(12): prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_picture(str(pic), Inches(0.5), Inches(0.5), width=Inches(9))
    path = tmp_path / "pictures.pptx"; prs.save(path); meta = engine.convert(path)
    r = engine.render(meta)
    assert r["mode"] == "outline" and [p for p, _, _ in overview_lines(r["text"])] == ["s1-s12"] and len(r["images"]) == 1, r["text"]
    r = engine.render(meta, "find:embedded-image|media")  # the element is not searched
    assert "<hit" not in r["text"] and "no text" in r["text"] and len(r["images"]) == 1, r["text"]


def test_overview_on_request_and_by_range(engine, tmp_path):
    meta = engine.convert(scans(tmp_path / "deck.pdf", 62))
    r = engine.render(meta, "overview")
    assert [p for p, _, _ in overview_lines(r["text"])] == ["p1-p20", "p21-p40", "p41-p60", "p61-p62"], r["text"]
    assert 'read="overview p1-p62"' in r["text"] and len(r["images"]) == 4
    r = engine.render(meta, "overview p13-p30")
    assert [p for p, _, _ in overview_lines(r["text"])] == ["p13-p30"], r["text"]


def test_overview_when_off_is_one_line(engine_cli):
    r = engine_cli(SAMPLE, "overview", XREAD_CONTACT_SHEETS="off")
    assert "XREAD_CONTACT_SHEETS" in r.get("error", ""), r


def test_auto_by_default(engine_cli, tmp_path):
    """With no setting, a document whose pages have no text gets sheets with its outline, and a document with text is never shown them."""
    import os
    assert "XREAD_CONTACT_SHEETS" not in os.environ
    r = engine_cli(scans(tmp_path / "deck.pdf", 30))
    assert r["mode"] == "outline" and len(r["images"]) == 2 and "<overview" in r["text"], r.get("text", r)[:500]
    r = engine_cli(SAMPLE, "overview")
    assert [p for p, _, _ in overview_lines(r["text"])] == ["p1-p20", "p21-p40", "p41-p60", "p61-p62"], r  # asked for


def test_past_100_pages_the_note_names_the_rest(engine, tmp_path):
    r = engine.render(engine.convert(scans(tmp_path / "long.pdf", 110)))
    assert len(r["images"]) == 5 and overview_lines(r["text"])[-1][0] == "p81-p100"
    assert 'pages="overview p101-p110"' in r["text"], r["text"][-400:]
