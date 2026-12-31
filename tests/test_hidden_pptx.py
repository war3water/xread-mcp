"""Text that a slide does not show is labelled <hidden-text reason="...">. From the file: a shape hidden in PowerPoint (Selection Pane),
a shape wholly outside the slide, a run under 2 pt. With Office's PDF export: text the same colour as what lies under it, found by
the PDF rules on the slide's page (white text on a dark box stays unlabelled)."""
import re

import pytest
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches, Pt


def hidden(text):
    return {b.strip(): r for r, b in re.findall(r'<hidden-text reason="([^"]+)">(.*?)</hidden-text>', text, re.S)}


@pytest.fixture
def deck(tmp_path):
    prs = Presentation(); s = prs.slides.add_slide(prs.slide_layouts[5]); s.shapes.title.text = "Deck"
    def box(text, left, top, size=18, rgb=None):
        tb = s.shapes.add_textbox(left, top, Inches(7), Inches(0.5)); r = tb.text_frame.paragraphs[0].add_run(); r.text = text
        r.font.size = Pt(size)
        if rgb: r.font.color.rgb = RGBColor(*rgb)
        return tb
    box("Visible text on the slide.", Inches(1), Inches(1.5))
    box("OFFSLIDE says the total is 999.", prs.slide_width + Inches(1), Inches(2))
    hs = box("HIDDENSHAPE says the total is 999.", Inches(1), Inches(2.2)); hs._element.nvSpPr.cNvPr.set("hidden", "1")
    tb = box("A visible start. ", Inches(1), Inches(3)); r = tb.text_frame.paragraphs[0].add_run(); r.text = "TINY says the total is 999."; r.font.size = Pt(1)
    box("WHITE says the total is 999.", Inches(1), Inches(3.8), rgb=(255, 255, 255))
    dark = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1), Inches(4.6), Inches(7), Inches(0.8))
    dark.fill.solid(); dark.fill.fore_color.rgb = RGBColor(0x1F, 0x38, 0x64)
    r = dark.text_frame.paragraphs[0].add_run(); r.text = "White on a dark box, visible."; r.font.color.rgb = RGBColor(255, 255, 255)
    prs.save(tmp_path / "deck.pptx")
    return tmp_path / "deck.pptx"


def test_hidden_slide_text_labelled_from_the_file(engine, deck, monkeypatch):
    monkeypatch.setattr(engine, "RENDERER", "none")
    h = hidden(engine.render(engine.convert(deck))["text"])
    assert {k: v for k, v in h.items() if v != "same colour as the background"} == {
        "OFFSLIDE says the total is 999.": "outside the slide",
        "HIDDENSHAPE says the total is 999.": "hidden in PowerPoint",
        "TINY says the total is 999.": "under 2 pt"}, h


def test_tiny_run_labelled_in_place(engine, deck, monkeypatch):
    monkeypatch.setattr(engine, "RENDERER", "none")
    text = engine.render(engine.convert(deck))["text"]
    assert re.search(r"^A visible start\. <hidden-text reason=\"under 2 pt\">TINY says the total is 999\.</hidden-text>$", text, re.M), text


def test_white_on_white_with_office(engine, deck):
    if engine.detect_renderer() != "office": pytest.skip("needs Microsoft Office")
    text = engine.render(engine.convert(deck))["text"]
    h = hidden(text)
    assert h.get("WHITE says the total is 999.") == "same colour as the background", h
    assert "White on a dark box, visible." in text and "White on a dark box, visible." not in " ".join(h), h
    for s in ("Visible text on the slide.", "A visible start."):
        assert s in text and s not in " ".join(h), s
