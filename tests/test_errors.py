"""A file xread cannot read gets one line that says what it is and what to do next, with no traceback and no local path; the traceback of
an engine error goes to <cache>/errors.log."""
import io
import os
import re
import subprocess
import sys
import zipfile

import pytest

from conftest import ENGINE, SAMPLE, write_pdf

LOCAL_PATH = re.compile(r"[A-Za-z]:[\\/]|\\\\|(?<![\w.])/(?:Users|home|tmp|var|private)/")
NEXT_STEP = re.compile(r"ask the user|tell the user|save it|extract it|convert it|export it|read it|check th(?:at|e)", re.I)


def damaged_pptx():
    from pptx import Presentation
    buf = io.BytesIO(); Presentation().save(buf)
    src = zipfile.ZipFile(buf); out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for item in src.infolist():
            data = src.read(item.filename)
            z.writestr(item, data[: len(data) // 2] if item.filename == "ppt/presentation.xml" else data)  # XML cut off
    return out.getvalue()


def protected_pdf():
    """A one-page PDF that asks for a password: its trailer names the standard security handler, and the empty password does
    not open it."""
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>", b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] >>",
            b"<< /Filter /Standard /V 1 /R 2 /O <" + b"11" * 32 + b"> /U <" + b"22" * 32 + b"> /P -44 >>"]
    out = b"%PDF-1.4\n"; offs = []
    for k, o in enumerate(objs, 1): offs.append(len(out)); out += b"%d 0 obj\n" % k + o + b"\nendobj\n"
    xref = len(out); out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offs)
    return out + b"trailer\n<< /Size %d /Root 1 0 R /Encrypt 4 0 R /ID [<%s> <%s>] >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, b"ab" * 16, b"ab" * 16, xref)


CASES = {  # name -> (file name, bytes or None for a file that does not exist), what the line must name
    "truncated-pdf": ("report.pdf", lambda: SAMPLE.read_bytes()[:200_000], "damaged"),
    "empty": ("notes.pdf", lambda: b"", "empty"),
    "damaged-zip": ("broken.xlsx", lambda: b"PK\x03\x04 not really a workbook", "damaged"),
    "damaged-pptx-xml": ("budget.pptx", damaged_pptx, "damaged"),
    "encrypted-ooxml": ("secret.xlsx", lambda: b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 4096, "password"),
    "password-pdf": ("sealed.pdf", protected_pdf, "password"),
    "missing": ("missing.pdf", lambda: None, "not found"),
}


def assert_one_clear_line(error, name, word):
    assert "\n" not in error and "Traceback" not in error and 'File "' not in error, error
    assert not LOCAL_PATH.search(error), f"local path in: {error}"
    assert error.startswith(name) and word in error.lower(), error
    assert NEXT_STEP.search(error), f"no next step in: {error}"


@pytest.mark.parametrize("case", list(CASES))
def test_unreadable_files_get_one_clear_line(engine_cli, tmp_path, case):
    name, make, word = CASES[case]
    f = tmp_path / name; data = make()
    if data is not None: f.write_bytes(data)
    assert_one_clear_line(engine_cli(f)["error"], name, word)


ENGINE_BUG = """import sys, runpy, pypdfium2
def fails(*a, **k): raise RuntimeError(r"cannot map C:\\Users\\someone\\private\\scratch.bin")  # an engine error naming a local path
pypdfium2.PdfDocument.__init__ = fails
sys.argv = [sys.argv[1], "readjson", sys.argv[2]]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def test_an_engine_error_is_one_line_and_its_traceback_is_logged(tmp_path):
    wrapper = tmp_path / "engine_bug.py"; wrapper.write_text(ENGINE_BUG, encoding="utf-8")
    cache = tmp_path / "cache"
    r = subprocess.run([sys.executable, str(wrapper), str(ENGINE), str(SAMPLE)], capture_output=True, text=True, encoding="utf-8",
                       env={**os.environ, "XREAD_CACHE": str(cache)})
    import json
    error = json.loads(r.stdout)["error"]
    assert_one_clear_line(error, SAMPLE.name, "xread")
    log = cache / "errors.log"
    assert log.exists() and "Traceback" in log.read_text(encoding="utf-8") and "RuntimeError" in log.read_text(encoding="utf-8")


CRASHING_ENGINE = """import sys
sys.stderr.write("Traceback (most recent call last):\\n  File \\"C:\\\\Users\\\\someone\\\\xread.py\\", line 1\\nMemoryError\\n")
sys.exit(1)
"""


def test_a_crashing_engine_gives_one_line_through_the_extension(extension_call, tmp_path):
    fake = tmp_path / "crashing_engine.py"; fake.write_text(CRASHING_ENGINE, encoding="utf-8")
    r = extension_call(SAMPLE, XREAD_CLI=str(fake))
    assert r["thrown"] is None, f"the extension threw: {r['thrown'][:300]}"
    assert r["isError"] and len(r["texts"]) == 1
    assert_one_clear_line(r["texts"][0], SAMPLE.name, "xread")
    assert "MemoryError" in (tmp_path / "cache" / "errors.log").read_text(encoding="utf-8")


def test_a_pages_value_that_is_not_understood_is_refused(engine_cli, tmp_path):
    """A pages value that selects nothing gets one line. Bare page numbers are taken as pages, as Claude Code's Read takes them."""
    from openpyxl import Workbook
    pdf = write_pdf(tmp_path / "three.pdf", [[{"text": f"Page {k} total 4{k}", "at": (40, 200)}] for k in (1, 2, 3)])
    assert "total 42" in engine_cli(pdf, pages="2")["text"] and "total 41" not in engine_cli(pdf, pages="2")["text"]
    for value, word in (("chapter two", "p3-p5"), ("p9", "3 pages")):
        assert_one_clear_line(engine_cli(pdf, pages=value)["error"], "three.pdf", word)
    part = engine_cli(pdf, pages="p2-p9")["text"]
    assert 'read="p2-p3"' in part and "p4-p9" in part and "3 pages" in part, part[-300:]
    wb = Workbook(); wb.active.title = "Data"; wb.active["A1"] = "x"; wb.save(tmp_path / "book.xlsx")
    assert_one_clear_line(engine_cli(tmp_path / "book.xlsx", pages="Data!??")["error"], "book.xlsx", "data!100:200")
    assert_one_clear_line(engine_cli(tmp_path / "book.xlsx", pages="Budget")["error"], "book.xlsx", "sheets: data")
