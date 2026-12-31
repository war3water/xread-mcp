"""xread's tests guard its basic functions and public behaviour. Every test builds its own files; none needs a file outside the repository.
Tests of pi's extension need node and a checkout of pi (PI_SOURCE names its folder, else pi beside this repository); tests of slide pictures need PowerPoint or LibreOffice.
Without them they are skipped.
Run from the repository root: .venv/Scripts/python.exe -m pytest tests -q -p no:cacheprovider
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / "engine" / "xread.py"; EXTENSION = ROOT / "pi-extension" / "xread.ts"
SAMPLE = ROOT / "samples" / "digest-62-pages.pdf"
os.environ.setdefault("PI_SOURCE", str(ROOT.parent / "pi"))
PI_RESOLVER = Path(os.environ["PI_SOURCE"]) / "packages/coding-agent/src/experimental/source-resolver.ts"  # lets node run pi's TypeScript from source
sys.path[:0] = [str(ROOT / "engine"), str(ROOT / "adapters")]  # xread, xread_adapter and install import by name


def write_pdf(path, pages, size=(400, 300), sizes=None):
    """Write a PDF for a test, built from objects drawn in the order given. pages: one list per page of
      {"text": s, "at": (x, y), "size": pt, "mode": render mode (0 fill, 3 invisible), "rgba": fill colour}
      {"picture": (left, bottom, right, top)}   a striped grey picture over that box, as a scan or a photo
                                                ("noise": True: random colour pixels instead, which no encoder can shrink much;
                                                "line": height of its lines in half points, 8 by default)
      {"rect": (left, bottom, right, top), "rgba": fill colour}
    sizes: each page's own size, in place of one size for all."""
    import ctypes
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw
    from PIL import Image, ImageDraw
    pdf = pdfium.PdfDocument.new()
    for k, items in enumerate(pages):
        page = pdf.new_page(*(sizes[k] if sizes else size))
        for it in items:
            if "text" in it:
                obj = raw.FPDFPageObj_NewTextObj(pdf.raw, b"Helvetica", ctypes.c_float(it.get("size", 12)))
                buf = (it["text"] + "\x00").encode("utf-16-le")
                raw.FPDFText_SetText(obj, ctypes.cast(ctypes.c_char_p(buf), ctypes.POINTER(ctypes.c_ushort)))
                raw.FPDFTextObj_SetTextRenderMode(obj, it.get("mode", 0))
                raw.FPDFPageObj_SetFillColor(obj, *it.get("rgba", (0, 0, 0, 255)))
                raw.FPDFPageObj_Transform(obj, 1, 0, 0, 1, *it["at"])
                raw.FPDFPage_InsertObject(page.raw, obj)
            elif "picture" in it:
                l, b, r, t = it["picture"]
                im = Image.new("L", (int(r - l) * 2, int(t - b) * 2), 235); d = ImageDraw.Draw(im)
                for y in range(10, im.height - 10, 24): d.rectangle((20, y, im.width - 20, y + it.get("line", 8)), fill=60)  # lines of "print"
                if it.get("noise"): im = Image.merge("RGB", [Image.effect_noise(im.size, 80) for _ in range(3)])
                img = pdfium.PdfImage.new(pdf); img.set_bitmap(pdfium.PdfBitmap.from_pil(im.convert("RGB")))
                img.set_matrix(pdfium.PdfMatrix(r - l, 0, 0, t - b, l, b)); page.insert_obj(img)
            elif "rect" in it:
                l, b, r, t = it["rect"]
                obj = raw.FPDFPageObj_CreateNewRect(l, b, r - l, t - b)
                raw.FPDFPageObj_SetFillColor(obj, *it.get("rgba", (0, 0, 0, 255))); raw.FPDFPath_SetDrawMode(obj, raw.FPDF_FILLMODE_ALTERNATE, 0)
                raw.FPDFPage_InsertObject(page.raw, obj)
        page.gen_content()
    pdf.save(path)
    return path


@pytest.fixture
def engine(tmp_path, monkeypatch):
    """The engine module with an empty cache folder of its own."""
    import xread
    monkeypatch.setattr(xread, "CACHE", tmp_path / "cache")
    return xread


@pytest.fixture
def engine_cli(tmp_path):
    """Run the engine as the extension does: one `readjson` process per read, with an empty cache folder of its own.
    Returns a function (file, pages=None, **env) -> the parsed JSON answer."""
    def run(file, pages=None, **env):
        args = [sys.executable, str(ENGINE), "readjson", str(file)] + ([f"--pages={pages}"] if pages else [])
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=600,
                           env={**os.environ, "XREAD_CACHE": str(tmp_path / "cache"), **env})
        assert r.returncode == 0, r.stderr[-2000:]
        return json.loads(r.stdout)
    return run


@pytest.fixture
def extension_call(tmp_path):
    """Call the pi extension's read tool once, without pi or a model (ext_call.ts), with an empty cache folder of its own.
    Returns a function (file, pages=None, timeout=300, **env) -> {thrown, isError, texts, images, ms}. With session=[more files]:
    all of them read in one pi session (ext_session.ts) -> [{isError, text, images}]."""
    import shutil
    if not PI_RESOLVER.exists() or not shutil.which("node"): pytest.skip("needs node and pi's source")
    def run(file, pages=None, timeout=300, region=None, picture=None, session=(), extension=EXTENSION, **env):
        args = [shutil.which("node"), "--import", PI_RESOLVER.as_uri(), str(Path(__file__).parent / ("ext_session.ts" if session else "ext_call.ts")), str(extension), str(file)] + \
               (list(map(str, session)) or ([pages or "-", region or "-", picture or "-"] if region or picture else ([pages] if pages else [])))
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=timeout,
                           env={**os.environ, "XREAD_PY": sys.executable, "XREAD_CACHE": str(tmp_path / "cache"), **env})
        assert r.returncode == 0, r.stderr[-2000:]
        return json.loads(r.stdout)
    return run


# ---- xread's plugin for Claude Code, Codex and Grok Build (adapters/xread_adapter.py)

def plugin(tmp_path, harness="claude"):
    """The plugin folder for a harness."""
    import xread_adapter as a
    return a.write_plugin(tmp_path / f"plugin_{harness}", harness=harness, python=sys.executable, engine=ENGINE)


def start_server(p, tmp_path, **env):
    """Start the plugin's MCP server as a harness would and wait for its answer to initialize. Close with srv.stdin.close(); srv.wait(30)."""
    srv = subprocess.Popen([sys.executable, str(p / "lib" / "xread_mcp.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
                           env={**os.environ, "XREAD_CACHE": str(tmp_path / "cache"), **env})
    srv.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"); srv.stdin.flush()
    srv.stdout.readline()
    return srv


def server_read(srv, i, **arguments):
    """One read call on a running server; returns the tool result."""
    srv.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "read", "arguments": arguments}}) + "\n"); srv.stdin.flush()
    return json.loads(srv.stdout.readline())["result"]
