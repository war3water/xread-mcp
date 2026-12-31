"""In Claude Code the plugin's router answers Claude Code's own Read of a PDF, a spreadsheet or an EPUB with xread's result, by the file's
content. The original Read runs for every other file, and once for a PDF when the failure is xread's own; a damaged, locked or empty
file, a page past the end and a failed spreadsheet get xread's line, since the original Read could do no better."""
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from conftest import plugin, server_read, start_server, write_pdf

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="node not installed")
FAKE = """import json, os, sys
if sys.argv[1] != "serve": sys.exit(1)
for line in sys.stdin:
    a = json.loads(line); open(os.environ["FAKE_LOG"], "a").write(os.path.basename(a["path"]) + chr(10))
    print(json.dumps({"error": "an error in xread.", "failed": "reader"} if "breaks" in a["path"] else {"text": "xread's answer"}), flush=True)
"""  # stands for the engine: which files it was asked for, and an error of its own on some


def route(tmp_path, calls, fake=False):
    """What Claude Code's Read returns for each call {file_path, ...}, through the plugin's router (router_check.ts)."""
    p = plugin(tmp_path)
    if fake:
        import xread_adapter as a
        (tmp_path / "fake.py").write_text(FAKE, encoding="utf-8"); a.write_plugin(p, harness="claude", python=sys.executable, engine=tmp_path / "fake.py")
    r = subprocess.run([NODE, str(Path(__file__).parent / "router_check.ts"), str(p / "hooks" / "register.ts"), sys.executable, str(p / "lib" / "xread_mcp.py")],
                       input=json.dumps([{**c, "file_path": str(c["file_path"])} for c in calls]), capture_output=True, text=True, encoding="utf-8", timeout=120,
                       env={**os.environ, "XREAD_CACHE": str(tmp_path / "cache"), "FAKE_LOG": str(tmp_path / "asked.txt")})
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout)


def package(path, *parts, mimetype=None):
    with zipfile.ZipFile(path, "w") as z:
        if mimetype: z.writestr("mimetype", mimetype)
        for n in parts: z.writestr(n, "<x/>")
    return path


def test_the_files_xread_answers_are_told_by_their_content(tmp_path):
    ole = bytes.fromhex("d0cf11e0a1b11ae1") + b"\0" * 504; pdf = write_pdf(tmp_path / "report.pdf", [[{"text": "Report", "at": (20, 200)}]])
    write = lambda name, data: (tmp_path / name).write_bytes(data) and tmp_path / name; types = "[Content_Types].xml"
    files = {"pdf": pdf, "pdf saved as .dat": write("report.dat", pdf.read_bytes()), "workbook": package(tmp_path / "b.xlsx", types, "xl/workbook.xml"),
             "workbook saved as .bin": package(tmp_path / "b.bin", types, "xl/workbook.xml"), "epub": package(tmp_path / "c.epub", mimetype="application/epub+zip"), "xls": write("old.xls", ole)}
    others = {"text named .pdf": write("notes.pdf", b"just text"), "html": write("a.html", b"<html></html>"), "archive": package(tmp_path / "d.zip", "a.txt"), "doc": write("old.doc", ole),
              "docx": package(tmp_path / "e.docx", types, "word/document.xml"), "pptx": package(tmp_path / "f.pptx", types, "ppt/presentation.xml"), "missing": tmp_path / "none.pdf"}
    out = dict(zip([*files, *others], route(tmp_path, [{"file_path": f} for f in [*files.values(), *others.values()]], fake=True)))
    assert {k for k, r in out.items() if r.get("original")} == set(others), out
    assert all(out[k]["result"]["file"]["content"] == "xread's answer" for k in files), out


def test_read_of_a_pdf_returns_text_and_page_image(tmp_path):
    pdf = write_pdf(tmp_path / "a.pdf", [[{"text": f"Page number {k}", "at": (20, 200)}] for k in range(1, 5)])
    whole, part, past = route(tmp_path, [{"file_path": pdf}, {"file_path": pdf, "pages": "2-3"}, {"file_path": pdf, "pages": "40"}])
    assert "Page number 4" in whole["content"][0]["text"] and [c["type"] for c in whole["content"]] == ["text", "image"] and '<overview pages="p1-p4"' in whole["content"][0]["text"]  # 4 pages: one picture of all
    source = whole["content"][1]["source"]; assert source["type"] == "base64" and source["media_type"] == "image/webp" and len(source["data"]) > 100
    assert 'read="p2-p3"' in part["content"][0]["text"] and len(part["content"]) == 3, part["content"][0]["text"]
    assert "p1-p4" in past["deny"] and "Read can" not in past["deny"], past  # the request's failure: the pages there are, no second reader


def test_a_dense_pdf_stays_within_what_claude_code_takes_from_a_hook(tmp_path):
    """Claude Code drops every image of an answer that holds images and over 50,000 characters of text (seen in Claude Code 2.1.358)."""
    pdf = write_pdf(tmp_path / "dense.pdf", [[{"text": (f"page {k} line {j} " + "abcdefghij klmnopqrst uvwxyz " * 4)[:104], "at": (10, 780 - 7.6 * j), "size": 5} for j in range(100)] for k in range(1, 8)], size=(612, 792))
    r = route(tmp_path, [{"file_path": pdf}])[0]; text = r["content"][0]["text"]
    assert len(text) <= 50_000 and len(r["content"]) == 2 and "omitted=" in text, (len(text), len(r["content"]))


def test_a_file_that_cannot_be_read_is_not_read_twice(tmp_path):
    good = write_pdf(tmp_path / "good.pdf", [[{"text": "Report", "at": (20, 200)}]]).read_bytes()
    damaged = tmp_path / "damaged.pdf"; damaged.write_bytes(good[:len(good) // 2]); workbook = package(tmp_path / "damaged.xlsx", "[Content_Types].xml", "xl/workbook.xml")
    cut = tmp_path / "cut.xlsx"; cut.write_bytes(workbook.read_bytes()[:150])
    out = route(tmp_path, [{"file_path": f} for f in (damaged, workbook, cut)])
    assert "damaged PDF" in out[0]["deny"] and "Read" not in out[0]["deny"], out[0]  # the reason alone: it is Read that was called
    assert all(r.get("deny") and "Read can open" not in r["deny"] for r in out[1:]), out[1:]


def test_an_error_in_xread_leaves_a_pdf_to_the_original_read_and_is_not_tried_again(tmp_path):
    pdf = write_pdf(tmp_path / "breaks.pdf", [[{"text": "Report", "at": (20, 200)}]]); workbook = package(tmp_path / "breaks.xlsx", "[Content_Types].xml", "xl/workbook.xml")
    first, again, sheet = route(tmp_path, [{"file_path": pdf}, {"file_path": pdf, "pages": "1"}, {"file_path": workbook}], fake=True)
    assert first == again == {"original": True} and "use a script" in sheet["deny"], (first, again, sheet)
    assert (tmp_path / "asked.txt").read_text().split() == ["breaks.pdf", "breaks.xlsx"]
    p = plugin(tmp_path); import xread_adapter as a; a.write_plugin(p, harness="claude", python=sys.executable, engine=tmp_path / "fake.py")
    srv = start_server(p, tmp_path, FAKE_LOG=str(tmp_path / "asked2.txt"))
    try:
        r = server_read(srv, 2, path=str(pdf)); assert r["isError"] and "Read can open this file." in r["content"][0]["text"], r  # the model asked xread itself: its Read is then not sent back here
        via = lambda i: server_read(srv, i, path=str(pdf), via="Read")["content"][0]["text"]
        assert via(3) == "xread-route:original" and len((tmp_path / "asked2.txt").read_text().split()) == 1
        write_pdf(pdf, [[{"text": "A new version of the report", "at": (20, 200)}]]); via(4)
        assert len((tmp_path / "asked2.txt").read_text().split()) == 2, "the file changed: xread tries it again"
    finally: srv.stdin.close(); srv.wait(30)


def test_without_xread_or_without_permission_claude_code_goes_its_own_way(tmp_path):
    pdf = write_pdf(tmp_path / "a.pdf", [[{"text": "Report", "at": (20, 200)}]]); workbook = package(tmp_path / "b.xlsx", "[Content_Types].xml", "xl/workbook.xml")
    out = route(tmp_path, [{"file_path": pdf, "connected": False}, {"file_path": workbook, "connected": False}, {"file_path": workbook, "permission": "ask"}, {"file_path": workbook, "permission": "deny"}], fake=True)
    assert out == [{"original": True}] * 4 and not (tmp_path / "asked.txt").exists()


@pytest.mark.parametrize("harness, line", [("codex", ""), ("grok", ""), ("claude", "Read cannot open it either.")])
def test_xreads_own_tool_says_whether_the_harness_can_open_the_file(tmp_path, harness, line):
    bad = tmp_path / "broken.pdf"; bad.write_bytes(b"\x25PDF-1.4 not really a pdf"); srv = start_server(plugin(tmp_path, harness), tmp_path)
    try: r = server_read(srv, 2, path=str(bad))
    finally: srv.stdin.close(); srv.wait(30)
    text = r["content"][0]["text"]; assert r["isError"] is True and "damaged" in text and text.endswith(line) and "can open" not in text, text
