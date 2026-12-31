"""Text in a PDF that a reader of the page cannot see is labelled <hidden-text reason="...">. Hidden: drawn invisible (render mode 3)
without being a scan's OCR layer; the same colour as what lies under it (white on white, fully transparent); outside the page; under
2 pt tall. Text that is visible stays unlabelled, white text on a dark background included."""
import re

import pytest

from conftest import write_pdf

WHITE, CLEAR = (255, 255, 255, 255), (0, 0, 0, 0)


def hidden(text):
    """{hidden text: reason} for every <hidden-text> element."""
    return {body.strip(): reason for reason, body in re.findall(r'<hidden-text reason="([^"]+)">\n(.*?)\n</hidden-text>', text, re.S)}


@pytest.fixture(scope="module")
def traps_pdf(tmp_path_factory):
    return write_pdf(tmp_path_factory.mktemp("hidden") / "hidden_traps.pdf", [[
        {"text": "Visible line one.", "at": (30, 270)},
        {"text": "WHITE ON WHITE says the total is 999", "at": (30, 240), "size": 3, "rgba": WHITE},
        {"rect": (20, 190, 380, 220), "rgba": (20, 40, 90, 255)},
        {"text": "White on a dark band, visible", "at": (30, 200), "rgba": WHITE},
        {"text": "TINY says the total is 999", "at": (30, 160), "size": 1},
        {"text": "OUTSIDE says the total is 999", "at": (-400, 130)},
        {"text": "CLEAR says the total is 999", "at": (30, 100), "rgba": CLEAR},
        {"text": "INVISIBLE says the total is 999", "at": (30, 70), "mode": 3},
        {"text": "Visible line two.", "at": (30, 30)},
    ], [
        {"text": "An ordinary page with small print.", "at": (30, 250)},
        {"text": "Footnote in 5-point type.", "at": (30, 30), "size": 5},
    ]])


def test_hidden_text_labelled(engine, traps_pdf):
    h = hidden(engine.render(engine.convert(traps_pdf), "p1")["text"])
    assert h == {"WHITE ON WHITE says the total is 999": "same colour as the background",
                 "TINY says the total is 999": "under 2 pt",
                 "OUTSIDE says the total is 999": "outside the page",
                 "CLEAR says the total is 999": "same colour as the background",
                 "INVISIBLE says the total is 999": "drawn invisible"}, h


def test_visible_text_not_labelled(engine, traps_pdf):
    """Guard (passes before and after): visible text, white text on a dark band, and 5-point print are not hidden."""
    text = engine.render(engine.convert(traps_pdf), "p1-p2")["text"]
    inside = " ".join(hidden(text))
    for s in ("Visible line one.", "White on a dark band, visible", "Visible line two.", "An ordinary page with small print.", "Footnote in 5-point type."):
        assert s in text and s not in inside, s


@pytest.fixture
def checked(engine, monkeypatch):
    """The pages whose text in the background's colour is looked for, by the order of the checks; the real check still runs."""
    pages, real = [], engine.same_colour
    monkeypatch.setattr(engine, "same_colour", lambda page, objs: (pages.append(page.get_textpage().get_text_range()[:7].strip()) if objs else None) or real(page, objs))
    return pages


def long_pdf(path, lines):
    """12 pages of so many lines each, every one with white text on white."""
    return write_pdf(path, [[{"text": f"Page {n:02d}", "at": (30, 280)}, {"text": f"WHITE says the total is {n}99", "at": (30, 265), "size": 6, "rgba": WHITE}]
                             + [{"text": f"Line {k} of the terms on harbour dues and pilotage, part {n}.", "at": (30, 255 - 5 * k), "size": 4} for k in range(lines)]
                             for n in range(1, 13)])


def test_a_long_pdf_checks_only_the_pages_it_returns(engine, checked, tmp_path):
    """The check for text in the background's colour draws a page twice, so an outline leaves it out and says so."""
    pdf, ask = long_pdf(tmp_path / "long.pdf", 45), lambda spec=None: engine.render(engine.convert(pdf), spec)["text"]
    later = "Not labelled in this result: text in the colour of its background."
    assert "<outline>" in ask() and later in ask() and checked == [], (ask()[:300], checked)
    read = ask("p3,p5")
    assert hidden(read) == {"WHITE says the total is 399": "same colour as the background", "WHITE says the total is 599": "same colour as the background"}, read[:600]
    assert later not in read and checked == ["Page 03", "Page 05"], checked
    assert ask("p3") and checked == ["Page 03", "Page 05"], checked  # once a page
    hit = ask("find:part 7")
    assert 'reason="same colour as the background"' in ask("find:total is 799") and later not in hit and checked == ["Page 03", "Page 05", "Page 07"], (hit[:600], checked)


def test_the_whole_text_of_a_long_pdf_is_checked(engine, checked, tmp_path):
    """A long PDF with little text comes as the whole text of its pages: every page is returned, so every page is checked."""
    text = engine.render(engine.convert(long_pdf(tmp_path / "little.pdf", 1)))["text"]
    assert 'text="whole"' in text and len(hidden(text)) == 12 and len(checked) == 12, (text[:400], checked)
