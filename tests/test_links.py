"""A hyperlink is returned as [text](target), as pandoc and MarkItDown print it, in a presentation and a sheet, also in find results."""
import re


def deck_with_a_link(path):
    from pptx import Presentation
    prs = Presentation(); s = prs.slides.add_slide(prs.slide_layouts[1]); s.shapes.title.text = "Sources"
    p = s.placeholders[1].text_frame.paragraphs[0]
    p.add_run().text = "Figures from "; r = p.add_run(); r.text = "the port authority"; r.hyperlink.address = "https://example.org/port"
    p.add_run().text = " and "; r = p.add_run(); r.text = "https://example.org/tides"; r.hyperlink.address = "https://example.org/tides"
    prs.save(path); return path


def sheet_with_links(path):
    from openpyxl import Workbook
    wb = Workbook(); ws = wb.active; ws.title = "Index"; wb.create_sheet("Data")["A1"] = 5
    ws.append(["Name", "Where"]); ws.append(["Report", "online"]); ws.append(["Numbers", "sheet Data"])
    ws["A2"].hyperlink = "https://example.org/report.pdf"; ws["A3"].hyperlink = "#Data!A1"
    wb.save(path); return path


def test_link_targets_are_in_the_text(engine, tmp_path):
    meta = engine.convert(deck_with_a_link(tmp_path / "sources.pptx"))
    deck = engine.unit_texts(meta)["s1"]
    hit = engine.render(meta, "find:port authority")["text"]
    assert "(https://example.org/port)" in re.search(r"<hit [^>]*>\n(.*?)\n</hit>", hit, re.S).group(1), hit
    assert "Figures from [the port authority](https://example.org/port) and https://example.org/tides" in deck, deck  # an address is not doubled
    sheet = engine.unit_texts(engine.convert(sheet_with_links(tmp_path / "index.xlsx")))["Index"]
    assert "| [Report](https://example.org/report.pdf) | online |" in sheet and "| [Numbers](#Data!A1) | sheet Data |" in sheet, sheet
