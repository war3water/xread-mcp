"""The export of a presentation to PDF runs when a result needs page images, not before.
  - find: and the outline (or the whole text that stands in its place) do not wait for it;
  - every read that returns slides, region= and contact sheets run it and return text with image;
  - a read or a zoom that names slides exports these slides alone, with the same text and page image as the whole export;
  - a stored picture becomes a PNG when a result names it."""
import io
import re
from pathlib import Path

import pytest


def deck(path, n):
    from pptx import Presentation
    prs = Presentation()
    for k in range(1, n + 1):
        s = prs.slides.add_slide(prs.slide_layouts[1]); s.shapes.title.text = f"Slide {k}"
        s.placeholders[1].text = "The harbour dredging levy was set at 230 pounds." if k == 7 else f"Routine notes, part {k}."
    prs.save(path); return path


@pytest.fixture
def exports(engine, monkeypatch):
    """Count the exports to PDF that the engine starts; the real export still runs."""
    calls, real = [], engine.office_to_pdf
    monkeypatch.setattr(engine, "office_to_pdf", lambda *a, **k: calls.append(Path(a[0]).name) or real(*a, **k))
    return calls


def test_find_and_the_outline_do_not_wait_for_the_export(engine, exports, tmp_path):
    long = engine.convert(deck(tmp_path / "long.pptx", 12))
    r = engine.render(long)  # more than 10 slides, little text: the whole text
    assert r["mode"] == "outline" and r["images"] == [] and "230 pounds" in r["text"], r["text"][:300]
    assert "colour of its background" in r["text"], r["text"][-400:]  # what a result made before the export cannot label
    r = engine.render(long, "find:dredging levy")
    assert '<hit unit="s7" matches="1" text="whole slide">' in r["text"] and r["images"] == [], r["text"]  # the slide's whole text
    assert exports == [], exports


def test_a_read_of_pages_or_slides_runs_the_export(engine, exports, tmp_path):
    if not engine.detect_renderer(): pytest.skip("needs Microsoft Office or LibreOffice for the page export")
    long = engine.convert(deck(tmp_path / "long.pptx", 12))
    assert engine.render(long, "find:dredging levy")["images"] == [] and exports == []
    r = engine.render(long, "s7")  # a slide by name: its text and its image
    assert len(r["images"]) == 1 and "230 pounds" in r["text"] and exports == ["long.pptx"], (r["text"][:300], exports)
    if engine.detect_renderer() == "office":  # PowerPoint exports the slide alone; LibreOffice always exports the whole deck
        assert "colour of its background" in engine.render(engine.convert(long["source"]), "find:dredging levy")["text"]  # the other slides are not checked yet
        engine.render(engine.convert(long["source"]), "s3"); exports.remove("long.pptx")  # a second read, of another slide, exports the whole deck
    assert "colour of its background" not in engine.render(engine.convert(long["source"]), "find:dredging levy")["text"]  # checked now
    r = engine.render(engine.convert(deck(tmp_path / "short.pptx", 3)))  # a short deck comes whole, every slide with its image
    assert len(r["images"]) == 3 and exports == ["long.pptx", "short.pptx"], exports


def pictured(path, n=6):
    """n slides: text, text in the colour of the background on slides 2 and 5, and a picture of its own on each."""
    from PIL import Image
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.util import Inches
    prs = Presentation()
    for k in range(1, n + 1):
        s = prs.slides.add_slide(prs.slide_layouts[5]); s.shapes.title.text = f"Slide {k}"; b = io.BytesIO()
        Image.new("RGB", (120, 90), (40 * k, 90, 200)).save(b, "PNG"); b.seek(0); s.shapes.add_picture(b, Inches(1), Inches(2))
        run = s.shapes.add_textbox(Inches(4), Inches(3), Inches(4), Inches(1)).text_frame.paragraphs[0].add_run(); run.text = f"Remark number {k}"
        if k in (2, 5): run.font.color.rgb = RGBColor(255, 255, 255)
    prs.save(path); return path


def test_slides_by_name_are_exported_alone_with_the_same_result(engine, exports, tmp_path, monkeypatch):
    if engine.detect_renderer() != "office": pytest.skip("needs Microsoft PowerPoint")
    from PIL import Image, ImageChops
    pages = lambda meta: [bool(p.get_textpage().get_text_range().strip()) for p in engine.open_pdf(meta["page_pdf"])]
    pictures = lambda meta: sorted(p.name for p in (Path(meta["cache"]) / "media").glob("*"))
    doc = pictured(tmp_path / "deck.pptx"); first = engine.render(engine.convert(doc), "s2,s4-s5"); meta = engine.convert(doc)
    assert pages(meta) == [False, True, False, True, True, False] and len(pictures(meta)) == 3, (pages(meta), pictures(meta))
    assert first["text"].count('<hidden-text reason="same colour as the background">') == 2, first["text"]
    engine.render(meta, "s4", region="0,0,0.5,0.5"); assert len(exports) == 1  # a zoom into a slide that is there
    engine.render(engine.convert(doc), "s1"); assert len(exports) == 2 and all(pages(engine.convert(doc)))  # another slide: the whole deck
    monkeypatch.setattr(engine, "CACHE", tmp_path / "whole"); engine.convert(doc, export=True); whole = engine.render(engine.convert(doc), "s2,s4-s5")
    same = lambda r: re.sub(r'cache="[^"]*"', "", r["text"]); assert same(first) == same(whole)
    for a, b in zip(first["images"], whole["images"], strict=True):
        with Image.open(a) as x, Image.open(b) as y: assert x.size == y.size and not ImageChops.difference(x.convert("RGB"), y.convert("RGB")).getbbox(), a
