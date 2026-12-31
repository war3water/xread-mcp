"""xread reads a small file of each format family and returns its text inside that family's unit tag. Each file is made here; Office and
LibreOffice are not used (XREAD_RENDERER=none), so the test runs the same on every machine."""
import json
import zipfile

import pytest

from conftest import write_pdf


def pdf(path):
    return write_pdf(path, [[{"text": "Harbour levy 230 pounds", "at": (30, 200)}]])


def pptx(path):
    from pptx import Presentation
    from pptx.util import Inches
    p = Presentation(); s = p.slides.add_slide(p.slide_layouts[5]); s.shapes.title.text = "Budget"
    s.shapes.add_textbox(Inches(1), Inches(2), Inches(6), Inches(1)).text_frame.text = "Harbour levy 230 pounds"
    p.save(path); return path


def xlsx(path):
    from openpyxl import Workbook
    wb = Workbook(); ws = wb.active; ws.title = "Levies"; ws.append(["Item", "Pounds"]); ws.append(["Harbour levy", 230]); ws["C2"] = "=B2*2"
    wb.save(path); return path


def html(path):
    path.write_text("<html><head><title>Levies</title></head><body><h1>Levies</h1><p>Harbour levy 230 pounds</p></body></html>", encoding="utf-8"); return path


def old_html(path):
    """A page that is not in UTF-8 and names its encoding the way older sites do (many public offices' pages are like this)."""
    page = '<!DOCTYPE html><html><head><meta http-equiv="Content-Type" content="text/html; charset=iso-8859-1"><title>Gebühren</title></head><body><p>Hafengebühr – 230 Pfund</p></body></html>'
    path.write_bytes(page.encode("cp1252")); return path


def old_csv(path):
    """A table as Excel saves it on a Western computer: not in UTF-8, and nothing in the file says so."""
    path.write_bytes("Jahr;Zähler;Gebäude\r\n2023;12;Südflügel\r\n".encode("cp1252")); return path


def japanese_csv(path):
    path.write_bytes("月,宿泊人数の集計\r\n10月,前年より86人少ない\r\n".encode("cp932")); return path


def epub(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf", '<package><manifest><item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>'
                                        '<spine><itemref idref="c1"/></spine></package>')
        z.writestr("OEBPS/ch1.xhtml", "<html><head><title>Chapter one</title></head><body><h1>Chapter one</h1><p>Harbour levy 230 pounds</p></body></html>")
    return path


def notebook(path):
    cells = [{"cell_type": "markdown", "metadata": {}, "source": ["# Levies"]},
             {"cell_type": "code", "metadata": {}, "execution_count": 1, "source": ["print('Harbour levy', 230, 'pounds')"],
              "outputs": [{"output_type": "stream", "name": "stdout", "text": ["Harbour levy 230 pounds\n"]}]}]
    path.write_text(json.dumps({"cells": cells, "metadata": {}, "nbformat": 4, "nbformat_minor": 5}), encoding="utf-8"); return path


def tiff(path):
    from PIL import Image
    pages = [Image.new("L", (400, 300), 235) for _ in range(2)]
    pages[0].save(path, save_all=True, append_images=pages[1:]); return path


FAMILIES = {  # file name -> (how it is made, the unit tag its text comes in, text that must come back; None: a scan has none)
    "levies.pdf": (pdf, "<page ", "Harbour levy 230 pounds"),
    "budget.pptx": (pptx, "<slide ", "Harbour levy 230 pounds"),
    "levies.xlsx": (xlsx, "<sheet ", "| 2 | Harbour levy | 230 | [=B2*2] |"),  # a formula that no program has calculated yet has no value
    "levies.html": (html, "<document ", "Harbour levy 230 pounds"),
    "gebuehren.html": (old_html, 'title="Gebühren"', "Hafengebühr – 230 Pfund"),
    "verbrauch.csv": (old_csv, ' (assumed)"', "2023;12;Südflügel"),
    "shukuhaku.csv": (japanese_csv, 'encoding="cp932 (assumed)"', "10月,前年より86人少ない"),
    "book.epub": (epub, "<section ", "Harbour levy 230 pounds"),
    "levies.ipynb": (notebook, "<cell ", "Harbour levy 230 pounds"),
    "scan.tiff": (tiff, "<page ", None),
}


@pytest.mark.parametrize("name", list(FAMILIES))
def test_a_small_file_of_each_format_family_is_read(engine_cli, tmp_path, name):
    make, tag, text = FAMILIES[name]
    r = engine_cli(make(tmp_path / name), XREAD_RENDERER="none")
    assert "error" not in r and r["text"].startswith(f'<xread file="{name}"') and r["text"].rstrip().endswith("</xread>"), r
    assert tag in r["text"], r["text"][:400]
    if text: assert text in r["text"], r["text"]
    else: assert 'pages="2"' in r["text"] and 'text-layer="none"' in r["text"] and len(r["images"]) == 2, r["text"]  # a scan: its page images
