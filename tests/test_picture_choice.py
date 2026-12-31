"""The pictures that come with a page's text. Without picture=: 1 to 3 pages bring a picture each; 4 or more one overview picture of all,
a page without a text of its own a small picture. The model may ask for "page", "small", "overview" or "none" instead."""
import json
import re

import pytest
from PIL import Image

from conftest import plugin, server_read, start_server, write_pdf

TEXT, SCAN = "text", "scan"


def document(tmp_path, kinds, name="doc.pdf"):
    """A letter-size PDF: a TEXT page holds a sentence, a SCAN page only a picture."""
    page = lambda k, kind: {"text": f"Page {k} of the register of harbour levies.", "at": (60, 700)} if kind == TEXT else {"picture": (60, 60, 550, 730)}
    return write_pdf(tmp_path / name, [[page(k, kind)] for k, kind in enumerate(kinds, 1)], size=(612, 792))


def forms(r):
    """What a result shows: {page: long side of its own picture in pixels, or None}, and the pages of each overview picture."""
    long_side = lambda k: max(Image.open(r["images"][int(k) - 1]).size)
    tags = {m[1]: re.search(r' image="(\d+)"', m[0]) for m in re.finditer(r'<page n="(\d+)"[^>]*>', r["text"])}
    return {f"p{n}": long_side(m[1]) if m else None for n, m in tags.items()}, re.findall(r'<overview pages="([^"]+)" image="\d+"', r["text"])


def test_without_a_choice_the_number_of_pages_decides(engine, tmp_path):
    meta = engine.convert(document(tmp_path, [TEXT] * 6 + [SCAN]))
    assert forms(engine.render(meta, "p1-p3")) == ({"p1": 1600, "p2": 1600, "p3": 1600}, [])
    r = engine.render(meta, "p1-p4"); assert forms(r) == (dict.fromkeys(("p1", "p2", "p3", "p4")), ["p1-p4"]) and len(r["images"]) == 1, r["text"]
    assert "Page 4 of the register" in r["text"] and 'images="1"' in r["text"].split("\n")[0]
    each, sheets = forms(engine.render(meta))  # a short document read whole; only its picture shows a scanned page
    assert each == {**dict.fromkeys(f"p{k}" for k in range(1, 7)), "p7": 1000} and sheets == ["p1-p6"]


def test_the_model_may_choose(engine, tmp_path):
    meta = engine.convert(document(tmp_path, [TEXT, TEXT, SCAN, TEXT, TEXT]))
    ask = lambda pages, picture: engine.read_path(meta["source"], None, pages, picture=picture)
    assert set(forms(ask("p1-p5", "page"))[0].values()) == {1600}
    assert set(forms(ask("p1-p2", "small"))[0].values()) == {1000}
    assert forms(ask("p2", "overview")) == ({"p2": None}, ["p2"])
    r = ask("p1-p3", "none"); assert r["text"] == ask("p1-p3", "text-only")["text"]  # its earlier name
    assert r["images"] == [] and 'page-images="not asked for"' in r["text"] and "Page 2 of the register" in r["text"]
    assert "shows nothing of p3" in r["text"], r["text"]  # a page that text alone cannot show is named
    for same in ("auto", "", None, "AUTO"): assert ask("p1-p4", same)["text"] == engine.render(meta, "p1-p4")["text"]
    r = ask("p1", "large"); assert r["error"] == "picture is one of page, small, overview, none, not large." and r["failed"] == "request"
    zoom = engine.read_path(meta["source"], None, "p1", region="0,0,1,0.5", picture="text-only"); assert zoom["mode"] == "region" and len(zoom["images"]) == 1


def test_two_overviews_with_the_same_first_and_last_page_are_two_pictures(engine, tmp_path):
    """Before, both were stored under the name of their first and last page: the second read got the first one's picture."""
    meta = engine.convert(document(tmp_path, [TEXT] * 9))
    some, every = engine.render(meta, "p1,p3,p5,p9"), engine.render(meta, "p1-p9")
    assert forms(some)[1] == ["p1,p3,p5,p9"] and forms(every)[1] == ["p1-p9"] and some["images"] != every["images"]


def test_a_long_document_as_overviews_or_without_pictures(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "WHOLE_TEXT_BYTES", 100)
    meta = engine.convert(document(tmp_path, [TEXT] * 30))
    r = engine.render(meta); assert "<outline>" in r["text"] and re.search(r"<note>In tokens, about: the text of all 30 pages \d+; the picture of one page 2,\d00, small 1,000; one overview picture of 20 pages 2,\d00\.</note>", r["text"]), r["text"][-400:]
    r = engine.render(meta, picture="overview"); assert forms(r)[1] == ["p1-p20", "p21-p30"] and r["mode"] == "overview"
    scan = engine.convert(document(tmp_path, [SCAN] * 12, "scan.pdf"))
    assert len(engine.render(scan)["images"]) == 1 and engine.render(scan, picture="none")["images"] == []


def test_the_limits_count_pictures_and_pages(engine, tmp_path, monkeypatch):
    """Claude Code's result holds 15 pictures and 100,000 units, Grok Build's 5 pictures: pages that share one picture may be 20."""
    monkeypatch.setattr(engine, "PAGES_PER_READ", 5)
    meta = engine.convert(document(tmp_path, [TEXT] * 25)); read = lambda r: re.search(r'read="([^"]+)"', r["text"])[1]
    assert read(engine.render(meta, "p1-p25")) == "p1-p20"
    r = engine.render(meta, "p1-p25", picture="small"); assert read(r) == "p1-p5" and "5 pages with a picture each, 20 pages in all" in r["text"], r["text"][-300:]
    monkeypatch.setattr(engine, "RESULT_UNITS", engine.UNITS_RESERVE + engine.IMAGE_UNITS + 500)  # room for one picture and a few pages of text
    r = engine.render(meta, "p1-p20"); n = len(forms(r)[0])
    assert 1 < n < 20 and forms(r)[1] == [f"p1-p{n}"] and len(r["text"]) + engine.IMAGE_UNITS <= engine.RESULT_UNITS, (n, forms(r)[1])


def test_without_contact_sheets_each_page_brings_a_small_picture(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "CONTACT_SHEETS", False); meta = engine.convert(document(tmp_path, [TEXT] * 4))
    assert forms(engine.render(meta)) == (dict.fromkeys(("p1", "p2", "p3", "p4"), 1000), [])
    with pytest.raises(engine.Unreadable, match="XREAD_CONTACT_SHEETS=off"): engine.render(meta, picture="overview")


def test_a_notebook_without_its_pictures(engine, tmp_path):
    import base64, io
    png = io.BytesIO(); Image.new("RGB", (60, 40), "navy").save(png, "PNG")
    cell = {"cell_type": "code", "metadata": {}, "execution_count": 1, "source": "plot()", "outputs": [{"output_type": "display_data", "metadata": {}, "data": {"image/png": base64.b64encode(png.getvalue()).decode()}}]}
    (tmp_path / "plot.ipynb").write_text(json.dumps({"cells": [cell], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}), encoding="utf-8")
    meta = engine.convert(tmp_path / "plot.ipynb"); assert len(engine.render(meta)["images"]) == 1
    r = engine.render(meta, picture="none"); assert r["images"] == [] and 'output-images="not asked for"' in r["text"] and "plot()" in r["text"]


def test_a_deck_as_text_does_not_wait_for_powerpoint(engine, tmp_path, monkeypatch):
    from pptx import Presentation
    monkeypatch.setattr(engine, "office_to_pdf", lambda *a, **k: pytest.fail("the export ran"))
    prs = Presentation()
    for k in range(1, 6): prs.slides.add_slide(prs.slide_layouts[1]).shapes.title.text = f"Levy {k}"
    prs.save(tmp_path / "levies.pptx"); r = engine.render(engine.convert(tmp_path / "levies.pptx"), "s1-s4", picture="none")
    assert "Levy 4" in r["text"] and r["images"] == [] and "A read of slides with a picture checks it." in r["text"], r["text"]


def test_the_choice_reaches_the_engine_in_every_harness(tmp_path, extension_call):
    doc = document(tmp_path, [TEXT] * 4); pictures = lambda r: sum(c["type"] == "image" for c in r["content"])
    for idle in ("900", "0"):  # the kept engine, and one process for each call
        srv = start_server(plugin(tmp_path), tmp_path, XREAD_ENGINE_IDLE=idle)
        try: assert [pictures(server_read(srv, 1, path=str(doc), **a)) for a in ({}, {"picture": "page"}, {"picture": "text-only"})] == [1, 4, 0]
        finally: srv.stdin.close(); srv.wait(30)
        assert [extension_call(doc, picture=p, XREAD_ENGINE_IDLE=idle)["images"] for p in (None, "small", "text-only")] == [1, 4, 0]
