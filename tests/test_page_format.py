"""Page images are WebP, 1600 px on the long side, and the extension sends them as image/webp: lossless (pixel-exact) up to 256,000 bytes,
else the smaller of lossless and quality 85; scans go straight to quality 85. A zoom (region) is lossless WebP when smaller than PNG.
Pictures stay PNG."""
from pathlib import Path

from PIL import Image

from conftest import SAMPLE, write_pdf


def test_page_images_are_webp(engine):
    r = engine.render(engine.convert(SAMPLE), "p40")
    assert 'image-file="pages/p040.webp"' in r["text"], r["text"][:400]
    page = r["images"][0]
    assert page.endswith(".webp"), page
    with open(page, "rb") as f: head = f.read(12)
    assert head[:4] == b"RIFF" and head[8:12] == b"WEBP", head
    with Image.open(page) as im: assert max(im.size) == engine.MAX_SIDE, im.size
    assert '<embedded-image file="media/p040-1.png"' in r["text"]  # pictures stay PNG


def test_extension_sends_the_format_it_reads(extension_call, tmp_path):
    r = extension_call(SAMPLE, "p40")
    assert r["imageTypes"] == ["image/webp"] and r["imageMagic"][0].startswith("RIFF"), (r["imageTypes"], r["imageMagic"])
    zoom = extension_call(SAMPLE, "p40", region="0,0,0.5,0.5")  # a zoomed area: lossless WebP, smaller than its PNG
    assert zoom["imageTypes"] == ["image/webp"] and zoom["imageMagic"][0].startswith("RIFF"), (zoom["imageTypes"], zoom["imageMagic"])
    for fmt, mime, magic in (("png", "image/png", "\x89PNG"), ("jpeg", "image/jpeg", "\xff\xd8\xff")):  # the format that is set
        r = extension_call(SAMPLE, "p40", XREAD_PAGE_FORMAT=fmt)
        assert r["imageTypes"] == [mime] and r["imageMagic"][0].startswith(magic), (fmt, r["imageTypes"], r["imageMagic"])


# XREAD_PAGE_FORMAT picks the page-image format, for model servers that cannot
# decode WebP (llama.cpp decodes it only with ffmpeg). png and jpeg (quality 85) are the other two encodings that passed the
# legibility check. The format is part of the cache key, so one cache serves each format its own files.
def test_the_page_format_can_be_set(engine_cli):
    for fmt, name, magic in (("png", "p040.png", b"\x89PNG"), ("jpeg", "p040.jpg", b"\xff\xd8\xff"), ("webp", "p040.webp", b"RIFF")):
        r = engine_cli(SAMPLE, "p40", XREAD_PAGE_FORMAT=fmt)  # one cache folder for all three
        assert f'image-file="pages/{name}"' in r["text"], (fmt, r["text"][:400])
        with open(r["images"][0], "rb") as f: assert f.read(4).startswith(magic), fmt
        with Image.open(r["images"][0]) as im: assert max(im.size) == 1600, (fmt, im.size)


def test_an_unknown_page_format_is_one_line(engine_cli):
    r = engine_cli(SAMPLE, "p40", XREAD_PAGE_FORMAT="gif")
    assert "XREAD_PAGE_FORMAT" in r.get("error", "") and "webp, png or jpeg" in r["error"], r


def drawn(engine, pdf, n):
    """Page n as render_pages draws it, before encoding."""
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(str(pdf)); page = doc[n - 1]
    im = page.render(scale=engine.MAX_SIDE / max(page.get_width(), page.get_height())).to_pil().convert("RGB"); doc.close(); return im


def bitstream(path):
    """The WebP's first chunk: b"VP8L" for lossless, b"VP8 " for lossy."""
    with open(path, "rb") as f: return f.read(16)[12:16]


def webp(img, **opts):
    import io
    buf = io.BytesIO(); img.save(buf, "WEBP", **opts); return buf.getvalue()


def test_a_page_with_text_is_exact(engine):
    page = engine.render(engine.convert(SAMPLE), "p40")["images"][0]
    assert bitstream(page) == b"VP8L", bitstream(page)
    with Image.open(page) as im: assert im.convert("RGB").tobytes() == drawn(engine, SAMPLE, 40).tobytes()
    assert Path(page).stat().st_size <= 256000


def test_a_page_whose_exact_image_is_large_gets_the_smaller_encoding(engine, tmp_path):
    pdf = write_pdf(tmp_path / "photo.pdf", [[{"text": "Figure 1. A photograph.", "at": (20, 282)}, {"picture": (20, 20, 380, 270), "noise": True}]])
    r = engine.render(engine.convert(pdf), "p1")
    assert 'text-layer' not in r["text"], r["text"][:300]
    img = drawn(engine, pdf, 1); exact, lossy = webp(img, lossless=True), webp(img, quality=85, method=2)
    assert len(exact) > 256000, len(exact)
    assert Path(r["images"][0]).read_bytes() == min(exact, lossy, key=len)
