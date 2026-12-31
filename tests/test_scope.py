"""xread's scope by kind of file. Word files, in the new and the old formats, are left to the harness's own means: a read of one is answered
at once with one line that says what the file is and that xread does not read it; nothing is converted and no cache entry is made.
The tool text of pi's read and of the MCP tool names that boundary and not how the model should read such a file.
A search in a presentation returns the whole text of each slide that matches."""
import zipfile

import pytest

from conftest import ROOT, plugin, server_read, start_server

LEGACY_DOC = ROOT / "samples" / "legacy-word.doc"


def docx(path):
    from docx import Document
    d = Document(); d.add_heading("Minutes", 1); d.add_paragraph("Harbour levy 230 pounds"); d.save(path); return path


def rtf(path):
    path.write_bytes(b"{\\rtf1\\ansi Harbour levy 230 pounds}"); return path


def odt(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.text"); z.writestr("content.xml", "<office:document-content/>")
    return path


def legacy_doc(path):
    path.write_bytes(LEGACY_DOC.read_bytes()); return path


WORD_FILES = {"minutes.docx": docx, "minutes.docm": docx, "old.doc": legacy_doc, "minutes.odt": odt, "minutes.rtf": rtf}  # file name -> how it is made


@pytest.mark.parametrize("name", list(WORD_FILES))
def test_a_word_file_is_handed_back_in_one_line(engine_cli, tmp_path, name):
    r = engine_cli(WORD_FILES[name](tmp_path / name))
    assert set(r) == {"error", "scope"} and r["scope"] == "harness", r
    assert r["error"] == f"{name} is a Word file. xread does not read Word files.", r  # the boundary, and not how to read the file
    assert not list((tmp_path / "cache").glob("*/meta.json")), "a Word file is not converted and gets no cache entry"


def test_a_search_in_a_presentation_returns_the_whole_slide(engine_cli, tmp_path):
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    for title, lines in (("Budget", ["Harbour levy 230 pounds", "", "", "", "", "", "Pilot fees 75 pounds"]), ("Staff", ["Twelve pilots"]),
                         ("Long", ["Harbour ledger"] + [f"row {k} " + "x" * 60 for k in range(80)])):
        s = prs.slides.add_slide(prs.slide_layouts[5]); s.shapes.title.text = title
        s.shapes.add_textbox(Inches(1), Inches(2), Inches(6), Inches(3)).text_frame.text = "\n".join(lines)
    prs.save(tmp_path / "budget.pptx")
    r = engine_cli(tmp_path / "budget.pptx", pages="find:harbour", XREAD_RENDERER="none")
    import re
    hits = dict(re.findall(r'<hit unit="(s\d)"[^>]*text="whole slide"[^>]*>\n(.*?)\n</hit>', r["text"], re.S))
    assert set(hits) == {"s1", "s3"} and not r["images"], r["text"]
    assert "Budget" in hits["s1"] and "Pilot fees 75 pounds" in hits["s1"], hits["s1"]  # a line far from the match: the model need not read the slide again
    assert len(hits["s3"]) < 4100 and hits["s3"].endswith("… (cut: read the slide for the rest)") and "row 79" not in hits["s3"], hits["s3"][-200:]


def test_pi_read_answers_a_word_file_with_that_line(extension_call, tmp_path):
    r = extension_call(docx(tmp_path / "minutes.docx"))
    assert r["isError"] and len(r["texts"]) == 1 and "xread does not read" in r["texts"][0] and not r["images"], r


def check_tool_text(description, guidelines, pages):
    documents = description.split("Documents: ")[-1].split(". Not Word files")[0]
    assert "Word" not in documents and "RTF" not in documents and "PowerPoint" in documents and "Excel" in documents, documents
    assert ". Not Word files. " in description, description  # the boundary is named, and not how the model reads a Word file
    assert "locate:" not in pages and "Word" not in pages, pages
    assert not any("script of your own" in g or "ZIP" in g or "Word" in g for g in guidelines), guidelines
    assert "rendered-page" not in description, description  # a tag no result holds
    assert "the text of a matching slide" in pages, pages  # what a search returns for a slide


def test_pi_tool_text_names_the_scope(extension_call):
    d = extension_call("--definition")["xread"]
    check_tool_text(d["description"], d["promptGuidelines"], d["parameters"]["properties"]["pages"]["description"])


def test_mcp_tool_text_names_the_scope():
    import xread_adapter as a
    description, instructions, schema = a.mcp_text()
    check_tool_text(description, [g[2:] for g in instructions.split("\n")], schema["properties"]["pages"]["description"])
    assert "TIFF scans. Not Word files. Returns" in description, description  # Codex may show the model the description only


def test_mcp_server_hands_a_word_file_back_without_a_hint_to_ask_the_user(tmp_path):
    p = plugin(tmp_path, "claude"); srv = start_server(p, tmp_path)
    try: result = server_read(srv, 2, path=str(docx(tmp_path / "minutes.docx")))
    finally: srv.stdin.close(); srv.wait(30)
    out = result["content"][0]["text"]
    assert result["isError"] is True and "xread does not read" in out and "ask the user" not in out and "Read cannot open" not in out, out
