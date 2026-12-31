"""A read names every page it was asked for and does not return, with the reason and the pages= value that gets them; a page's image comes
only with its text."""
import re

from conftest import write_pdf


def short_pages(tmp_path, n, chars=60):
    text = lambda k: (f"Page {k} of the register. " + "Entry " * 200)[:chars]
    return write_pdf(tmp_path / "register.pdf", [[{"text": text(k), "at": (20, 250), "size": 6}] for k in range(1, n + 1)])


def envelope(text):
    return text.splitlines()[0]


def note(text):
    m = re.search(r"<note>(.*?)</note>", text, re.S)
    return m.group(1) if m else ""


def test_pages_past_the_page_cap_are_named(engine, tmp_path):
    r = engine.render(engine.convert(short_pages(tmp_path, 30)), "p1-p25", images=False)
    env, n = envelope(r["text"]), note(r["text"])
    assert 'read="p1-p20"' in env and 'omitted="p21-p25"' in env, env
    assert "p21-p25" in n and "20 pages" in n and 'pages="p21-p25"' in n, n
    r = engine.render(engine.convert(short_pages(tmp_path, 30)), "p3-p7", images=False)  # nothing left out: no note
    assert "omitted=" not in envelope(r["text"]) and "<note>" not in r["text"], r["text"][:300]


def long_pages(tmp_path, n):
    """Pages of about 1.2 KB of text each, so a 2,600-byte budget holds the first two."""
    return write_pdf(tmp_path / "long.pdf", [[{"text": f"Page {k}: " + "measured value " * 6, "at": (20, 250 - 12 * i), "size": 6} for i in range(12)]
                                             for k in range(1, n + 1)])


def kept(env):
    m = re.search(r'read="p1(?:-p(\d+))?"', env)
    return int(m.group(1) or 1) if m else 0


def test_page_images_come_only_with_their_text(engine, tmp_path, monkeypatch):
    """Pages after the one where the text budget is reached are left out, text and image alike, and named."""
    monkeypatch.setattr(engine, "MAX_BYTES", 2600)
    r = engine.render(engine.convert(long_pages(tmp_path, 8)), "p1-p8", picture="page")
    env, n = envelope(r["text"]), note(r["text"]); k = kept(env)
    named = set(re.findall(r'\bimage="(\d+)"', r["text"]))
    assert 1 <= k < 8 and len(r["images"]) == len(named) == k, (env, len(r["images"]), sorted(named))
    assert f'omitted="p{k + 1}-p8"' in env, env
    assert f"p{k + 1}-p8" in n and "text limit" in n and f'pages="p{k + 1}-p8"' in n, n
    r = engine.render(engine.convert(long_pages(tmp_path, 8)), "p1-p8")  # one picture of all: of those whose text is here
    assert re.findall(r'<overview pages="([^"]+)"', r["text"]) == [f"p1-p{k}" if k > 1 else "p1"] and len(r["images"]) == 1, r["text"][-600:]


def test_both_reasons_in_one_note(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "MAX_BYTES", 2600)
    r = engine.render(engine.convert(long_pages(tmp_path, 25)), "p1-p25", images=False)
    env, n = envelope(r["text"]), note(r["text"]); k = kept(env)
    assert 1 <= k < 20 and f'omitted="p{k + 1}-p25"' in env, env
    assert f"p{k + 1}-p20" in n and "p21-p25" in n and f'pages="p{k + 1}-p25"' in n, n


def test_a_picture_that_cannot_be_decoded_is_named(engine, tmp_path):
    """What was left out is named."""
    import io
    import zipfile
    import openpyxl
    from openpyxl.drawing.image import Image as SheetImage
    from PIL import Image
    png = io.BytesIO(); Image.effect_noise((300, 200), 80).save(png, "PNG")
    wb = openpyxl.Workbook(); wb.active["A1"] = "Depot"; wb.active.add_image(SheetImage(png), "C3"); wb.save(tmp_path / "whole.xlsx")
    with zipfile.ZipFile(tmp_path / "whole.xlsx") as src, zipfile.ZipFile(tmp_path / "cut.xlsx", "w") as dst:
        for i in src.infolist(): dst.writestr(i, src.read(i)[:200] if i.filename.startswith("xl/media/") else src.read(i))
    assert '<embedded-image file="(picture image1.png, not readable)" anchor="C3"/>' in engine.render(engine.convert(tmp_path / "cut.xlsx"))["text"]
