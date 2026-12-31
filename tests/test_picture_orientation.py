"""A picture inside a PDF is saved as the page shows it, with the picture's own flip matrix and the page's /Rotate applied.
Check: the saved picture must look like the page image at the picture's place (correlation of grayscale pixels)."""
import re
from pathlib import Path

import pytest
from PIL import Image, ImageChops


def quadrants():
    """200 x 100 px, a different colour in each quarter, so any flip or turn changes what sits top-left."""
    im = Image.new("RGB", (200, 100))
    for (x, y), c in {(0, 0): (220, 30, 30), (1, 0): (30, 180, 30), (0, 1): (30, 30, 220), (1, 1): (240, 200, 0)}.items():
        im.paste(c, (x * 100, y * 50, x * 100 + 100, y * 50 + 50))
    return im


@pytest.fixture(scope="module")
def traps_pdf(tmp_path_factory):
    """p1: the picture drawn with a negative d (flipped top to bottom, as the 1997 NACA scan); p2: drawn upright on a page
    with /Rotate 90 (as NACA p71); p3: upright on an unrotated page (control)."""
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument.new()
    for matrix, rotation in [((200, 0, 0, -100, 100, 200), 0), ((200, 0, 0, 100, 100, 100), 90), ((200, 0, 0, 100, 100, 100), 0)]:
        page = pdf.new_page(400, 300)
        img = pdfium.PdfImage.new(pdf); img.set_bitmap(pdfium.PdfBitmap.from_pil(quadrants())); img.set_matrix(pdfium.PdfMatrix(*matrix))
        page.insert_obj(img); page.set_rotation(rotation); page.gen_content()
    path = tmp_path_factory.mktemp("f1") / "picture_traps.pdf"
    pdf.save(path)
    return path


def correlation(a, b):
    """Pearson correlation of two images' grayscale pixels, both shrunk to 64 x 64."""
    xs, ys = (list(im.convert("L").resize((64, 64)).tobytes()) for im in (a, b))
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx, syy = sum((x - mx) ** 2 for x in xs), sum((y - my) ** 2 for y in ys)
    return sxy / (sxx * syy) ** 0.5 if sxx and syy else 0.0


def picture_and_page(engine, pdf, page, whole_page=False):
    """Read one page; return (saved picture, the page image cropped to where the page shows the picture). On the trap
    pages the picture is the only ink on white; a scan covers the whole page, white margins included (whole_page)."""
    r = engine.render(engine.convert(pdf), f"p{page}")
    cache = Path(re.search(r'cache="([^"]+)"', r["text"]).group(1))
    rel = re.search(r'<embedded-image file="([^"]+)"', r["text"]).group(1)
    picture, page_img = Image.open(cache / rel), Image.open(r["images"][0]).convert("RGB")
    if whole_page: return picture, page_img
    ink = ImageChops.difference(page_img, Image.new("RGB", page_img.size, "white")).convert("L").point(lambda v: 255 if v > 40 else 0)  # not the faint fringe that lossy WebP leaves around a flat colour
    return picture, page_img.crop(ink.getbbox())


def assert_as_shown(picture, shown):
    aspect = (picture.width / picture.height) / (shown.width / shown.height)
    r = correlation(picture, shown)
    assert 0.9 < aspect < 1.1 and r > 0.8, f"picture {picture.size} vs page area {shown.size}: aspect ratio x{aspect:.2f}, correlation {r:.2f}"


@pytest.mark.parametrize("page", [1, 2, 3], ids=["flip-matrix", "page-rotate-90", "upright-control"])
def test_picture_saved_as_the_page_shows_it(engine, traps_pdf, page):
    assert_as_shown(*picture_and_page(engine, traps_pdf, page))


@pytest.fixture(scope="module")
def nested_pdf(tmp_path_factory):
    """The picture is drawn by a form XObject (as LaTeX draws an included PDF figure), placed at half size, 150 pt right
    and 40 pt up. pdfium gives the bounds of an object inside a form in the form's own space."""
    import pypdfium2 as pdfium
    src = pdfium.PdfDocument.new(); sp = src.new_page(400, 300)
    img = pdfium.PdfImage.new(src); img.set_bitmap(pdfium.PdfBitmap.from_pil(quadrants())); img.set_matrix(pdfium.PdfMatrix(200, 0, 0, 100, 100, 100))
    sp.insert_obj(img); sp.gen_content()
    pdf = pdfium.PdfDocument.new(); page = pdf.new_page(400, 300)
    form = src.page_as_xobject(0, pdf).as_pageobject(); form.transform(pdfium.PdfMatrix(0.5, 0, 0, 0.5, 150, 40))
    page.insert_obj(form); page.gen_content()
    path = tmp_path_factory.mktemp("f1") / "picture_in_form.pdf"
    pdf.save(path)
    return path


def test_picture_inside_a_form(engine, nested_pdf):
    assert_as_shown(*picture_and_page(engine, nested_pdf, 1))
    assert engine.convert(nested_pdf)["units"][0]["pdf_images"][0]["covers"] == "4%"  # 100 x 50 pt of a 400 x 300 pt page
