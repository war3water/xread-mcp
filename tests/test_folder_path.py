"""The path may be a folder. Its one document is read, after a line that names it; of several the result is their list, and
pages="find:..." searches each. The names can be given back as path. And the spellings of a path that a shell knows: ~ and, on
Windows, /d/folder."""
import os
from pathlib import Path

from conftest import plugin, server_read, start_server, write_pdf


def report(path, words):
    path.parent.mkdir(parents=True, exist_ok=True)
    return write_pdf(path, [[{"text": words, "at": (20, 200)}]])


def test_the_one_document_of_a_folder_is_read(engine, tmp_path):
    report(tmp_path / "docs" / "sub" / "report.pdf", "Quarterly report")
    for other in ("notes.txt", "letter.docx", ".hidden.pdf", "~$report.xlsx"): (tmp_path / "docs" / other).write_bytes(b"x")
    r = engine.read_path(tmp_path / "docs", "docs")
    first, _, rest = r["text"].partition("\n")
    assert first == "<note>docs holds one document: docs/sub/report.pdf. Other files: docs/letter.docx, docs/notes.txt.</note>", first  # a Word file is not xread's; hidden and lock files are not named
    assert rest.startswith("<xread ") and "Quarterly report" in rest and len(r["images"]) == 1 and r["file"] == str(tmp_path / "docs" / "sub" / "report.pdf")


def test_several_documents_are_listed_and_searched(engine, tmp_path):
    report(tmp_path / "docs" / "north" / "report.pdf", "Sales in the north: 41"); report(tmp_path / "docs" / "south" / "report.pdf", "Sales in the south: 17")
    write_pdf(tmp_path / "docs" / "scan.pdf", [[{"picture": (0, 0, 400, 300)}]])
    r = engine.read_path(tmp_path / "docs", "docs")
    assert r["text"] == "<note>docs holds 3 documents: docs/scan.pdf, docs/north/report.pdf, docs/south/report.pdf.</note>" and r["images"] == []
    found = engine.read_path(tmp_path / "docs", "docs", "find:south")["text"]
    assert "<note>docs/south/report.pdf:</note>\n<xread " in found and "Sales in the south: 17" in found and "Sales in the north" not in found, found  # two files of one name: told apart
    assert "docs/scan.pdf: it has no text to search" in found, found


def test_a_folder_without_documents_and_a_long_list(engine, tmp_path, monkeypatch):
    (tmp_path / "code").mkdir(); (tmp_path / "code" / "main.py").write_text("pass")
    assert engine.read_path(tmp_path / "code", "code")["text"] == "<note>code holds no document that xread reads. Other files: code/main.py.</note>"
    for k in range(400): (tmp_path / "code" / f"a document with a long name {k:03d}.pdf").write_bytes(b"%PDF-")
    text = engine.read_path(tmp_path / "code", "code")["text"]
    assert "holds 400 documents" in text and " more." in text and len(text) < 4000, text[-300:]
    monkeypatch.setattr(engine, "FOLDER_ENTRIES", 100)
    assert "Only the first 100 files and folders were looked at." in engine.read_path(tmp_path / "code", "code")["text"]


def test_a_folder_in_the_mcp_server_and_in_pi(extension_call, tmp_path):
    pdf = report(tmp_path / "docs" / "report.pdf", "Quarterly report")
    srv = start_server(plugin(tmp_path), tmp_path)
    try: r = server_read(srv, 2, path=str(tmp_path / "docs"))
    finally: srv.stdin.close(); srv.wait(30)
    assert r["isError"] is False and "holds one document" in r["content"][0]["text"] and pdf.as_posix() in r["content"][0]["text"] and r["content"][1]["type"] == "image", r["content"][0]
    e = extension_call(tmp_path / "docs")
    assert not e["isError"] and "holds one document" in e["texts"][0] and e["images"] == 1, e


def test_the_spellings_of_a_path_that_a_shell_knows(extension_call, tmp_path):
    """~ is the home folder and, on Windows, /d/folder (Git Bash) and /mnt/d/folder (WSL) are D:/folder."""
    pdf = report(Path(tmp_path) / "docs" / "report.pdf", "Quarterly report"); home = {"HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    names = ["~/docs/report.pdf"]
    if os.name == "nt": inside = pdf.as_posix().replace(":", "", 1); names += [f"/{inside}", f"/mnt/{inside[0].lower()}{inside[1:]}"]
    srv = start_server(plugin(tmp_path), tmp_path, **home)
    try:
        for k, name in enumerate(names, 2):
            r = server_read(srv, k, path=name); assert not r["isError"] and "Quarterly report" in r["content"][0]["text"], (name, r["content"][0])
    finally: srv.stdin.close(); srv.wait(30)
    for name in names + [f"file://{'/' if os.name == 'nt' else ''}{pdf.as_posix()}"]:
        e = extension_call(name, **home); assert e["texts"][0].startswith("<xread ") and "Quarterly report" in e["texts"][0] and e["images"] == 1, (name, e["texts"][0][:200])
