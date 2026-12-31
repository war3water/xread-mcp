"""When a page image is smaller than the page (fewer pixels than the page has points), the page tag states the page size, image size and
scale, and one note says which pages and what print may be unreadable; region="x0,y0,x1,y1" (fractions of the image the model saw,
origin top-left) returns that area again at up to 1600 px and up to 288 dpi, stating its own scale. Image files are cropped at their own
pixels. Ordinary pages (letter, A4) are not shrunk and carry no note."""
import re
from pathlib import Path

import pytest
from PIL import Image, ImageChops

from conftest import SAMPLE, write_pdf


def tag(text, n=1):
    return re.search(rf'<(?:page|slide) n="{n}"[^>]*>', text).group(0)


@pytest.fixture
def strip_pdf(tmp_path):
    """One 600 x 6000 pt page (a long strip) with 9-pt lines down its length, and one letter page."""
    lines = [{"text": f"Row {k}: value {k * 7}", "at": (40, 5900 - k * 120), "size": 9} for k in range(48)]
    return write_pdf(tmp_path / "strip.pdf", [lines, [{"text": "An ordinary letter page.", "at": (72, 700)}]], size=(600, 6000))


def letter_pdf(tmp_path):
    return write_pdf(tmp_path / "letter.pdf", [[{"text": "An ordinary letter page.", "at": (72, 700)}]], size=(612, 792))


def test_shrunk_page_says_so(engine, strip_pdf, tmp_path):
    text = engine.render(engine.convert(strip_pdf), "p1")["text"]
    t = tag(text)
    assert 'scale="0.27"' in t and 'page-size="600x6000 pt"' in t and 'image-size="160x1600"' in t, t
    note = re.search(r"<note>(.*?)</note>", text, re.S)
    assert note and "p1" in note.group(1) and "region" in note.group(1), text[-500:]
    text = engine.render(engine.convert(letter_pdf(tmp_path)), "p1")["text"]  # a letter page is drawn at about twice its size in points: no note
    assert "<note>" not in text and "scale=" not in tag(text), text


def region_vs_page(engine, pdf, page, box):
    """(region image, the same area cut from a page image drawn at the region's scale) for comparison."""
    import pypdfium2 as pdfium
    r = engine.render(engine.convert(pdf), f"p{page}", region=",".join(map(str, box)))
    assert len(r["images"]) == 1, r["text"]
    img = Image.open(r["images"][0]).convert("L")
    scale = float(re.search(r'scale="([\d.]+)"', r["text"]).group(1))
    p = pdfium.PdfDocument(str(pdf))[page - 1]; full = p.render(scale=scale).to_pil().convert("L")
    W, H = full.size
    ref = full.crop((round(box[0] * W), round(box[1] * H), round(box[2] * W), round(box[3] * H)))
    return img, ref, scale, r["text"]


def test_region_zooms_into_the_page(engine, strip_pdf):
    img, ref, scale, text = region_vs_page(engine, strip_pdf, 1, (0, 0, 1, 0.1))
    assert scale > 2.5 and max(img.size) <= 1600, (scale, img.size)  # 600 x 600 pt area: 1600 / 600 = 2.67 px per pt
    assert abs(img.width - ref.width) <= 2 and abs(img.height - ref.height) <= 2
    d = ImageChops.difference(img, ref.resize(img.size)); mean = sum(d.tobytes()) / (d.width * d.height)
    assert mean < 6, f"mean grey difference {mean:.1f} between the region and the same area of the page: {text}"


def test_region_on_a_rotated_page(engine, tmp_path):
    """The fractions are of the page as displayed (after /Rotate), as for the page image the model saw."""
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument.new(); page = pdf.new_page(400, 300)
    im = Image.new("RGB", (200, 100))
    for (x, y), c in {(0, 0): (220, 30, 30), (1, 0): (30, 180, 30), (0, 1): (30, 30, 220), (1, 1): (240, 200, 0)}.items():
        im.paste(c, (x * 100, y * 50, x * 100 + 100, y * 50 + 50))
    img = pdfium.PdfImage.new(pdf); img.set_bitmap(pdfium.PdfBitmap.from_pil(im)); img.set_matrix(pdfium.PdfMatrix(400, 0, 0, 300, 0, 0))
    page.insert_obj(img); page.set_rotation(90); page.gen_content(); f = tmp_path / "rotated.pdf"; pdf.save(f)
    r = engine.render(engine.convert(f), "p1", region="0,0,0.5,0.5"); text = r["text"]
    a = Image.open(r["images"][0]).convert("RGB").resize((8, 8)).getpixel((4, 4))
    b = Image.open(engine.render(engine.convert(f), "p1")["images"][0]).convert("RGB")
    b = b.crop((0, 0, b.width // 2, b.height // 2)).resize((8, 8)).getpixel((4, 4))
    assert max(abs(x - y) for x, y in zip(a, b)) < 40, (a, b, text)  # the same quarter, in the same colour


def test_region_on_an_image_file(engine, tmp_path):
    big = Image.new("RGB", (8000, 2000), "white")
    big.paste((200, 0, 0), (6000, 0, 8000, 2000)); f = tmp_path / "plan.png"; big.save(f)
    r = engine.render_region_of_image(f, "0.75,0,1,1")
    out = Image.open(r["images"][0]).convert("RGB")
    assert out.size == (2000, 2000) and out.getpixel((1000, 1000)) == (200, 0, 0), (out.size, r["text"])
    assert 'covers="0.75,0,1,1"' in r["text"] and 'scale="1.00"' in r["text"], r["text"]


def test_region_errors_are_one_line(strip_pdf, tmp_path):
    import json, os, subprocess, sys
    from conftest import ENGINE
    for pages, region, word in (("p1-p2", "0,0,1,1", "one page"), ("p1", "0.5,0,0.2,1", "fractions")):
        out = json.loads(subprocess.run([sys.executable, str(ENGINE), "readjson", str(strip_pdf), f"--pages={pages}", f"--region={region}"],
                                        capture_output=True, text=True, encoding="utf-8",
                                        env={**os.environ, "XREAD_CACHE": str(tmp_path / "cache")}).stdout)  # a cache folder of its own
        assert "error" in out and "\n" not in out["error"] and word in out["error"], out


def test_extension_sends_an_image_region_to_the_engine(extension_call, tmp_path):
    """An image file goes to pi's own read, except with region: then xread crops it."""
    big = Image.new("RGB", (8000, 2000), "white"); big.paste((200, 0, 0), (6000, 0, 8000, 2000)); f = tmp_path / "plan.png"; big.save(f)
    r = extension_call(f, region="0.75,0,1,1")
    assert r["thrown"] is None and not r["isError"] and r["images"] == 1 and '<region covers="0.75,0,1,1"' in r["texts"][0], r


def test_a_zoom_is_exact_in_either_format(engine, tmp_path, monkeypatch):
    """A zoomed area is lossless: WebP by default (smaller than its PNG), PNG when XREAD_PAGE_FORMAT says so, the same
    pixels in both; for a page of a document and for an image file."""
    from PIL import Image, ImageDraw
    from test_page_format import SAMPLE, bitstream
    f = tmp_path / "plan.png"; im = Image.new("RGB", (3000, 1000), "white"); d = ImageDraw.Draw(im)
    for x in range(0, 3000, 40): d.line((x, 0, 3000 - x, 1000), fill=(x % 255, 40, 160), width=2)
    im.save(f)
    page = lambda: engine.render(engine.convert(SAMPLE), "p40", region="0,0,0.5,0.5")["images"][0]
    picture = lambda: engine.render_region_of_image(f, "0,0,0.5,1")["images"][0]
    webp = [page(), picture()]
    monkeypatch.setattr(engine, "PAGE_FORMAT", "png")  # also another cache folder: the format is part of the key
    png = [page(), picture()]
    for a, b in zip(webp, png):
        assert a.endswith(".webp") and bitstream(a) == b"VP8L" and b.endswith(".png"), (a, b)
        with Image.open(a) as x, Image.open(b) as y: assert x.convert("RGB").tobytes() == y.convert("RGB").tobytes()
    assert Path(webp[0]).stat().st_size < Path(png[0]).stat().st_size


def test_an_empty_argument_is_none(engine):
    """Some models fill every argument of a tool: an empty region counts as none."""
    plain = engine.read_path(str(SAMPLE), None, "p40"); filled = engine.read_path(str(SAMPLE), "", "p40", True, ""); outline = engine.read_path(str(SAMPLE), None, "", True, " ")
    assert filled["text"] == plain["text"] and len(filled["images"]) == 1 and outline["text"] == engine.read_path(str(SAMPLE))["text"]
