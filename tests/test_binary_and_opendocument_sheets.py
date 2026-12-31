"""Excel's binary workbooks (.xlsb) and OpenDocument spreadsheets (.ods) are read from their own parts, without an Office program.
The .xlsb is made by make_xls_fixture.py and committed; the .ods files are written here, in the form LibreOffice gives them.
XREAD_RENDERER=none stands for a machine without Office."""
import zipfile
from pathlib import Path

from openpyxl import Workbook

DATA = Path(__file__).parent / "data"
ODS = "application/vnd.oasis.opendocument.spreadsheet"
CONTENT = """<?xml version="1.0" encoding="UTF-8"?>
<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"
 xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" xmlns:dc="http://purl.org/dc/elements/1.1/"
 xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:of="urn:oasis:names:tc:opendocument:xmlns:of:1.2">
<office:automatic-styles><style:style style:name="ta2" style:family="table"><style:table-properties table:display="false"/></style:style></office:automatic-styles>
<office:body><office:spreadsheet>
<table:table table:name="Depots"><table:table-column table:number-columns-repeated="4"/><table:table-column table:visibility="collapse"/>
<table:table-row><table:table-cell office:value-type="string"><text:p>Depot</text:p></table:table-cell><table:table-cell office:value-type="string"><text:p>Crates</text:p></table:table-cell><table:table-cell office:value-type="string"><text:p>Double</text:p></table:table-cell><table:table-cell office:value-type="string"><text:p>Opened</text:p></table:table-cell><table:table-cell office:value-type="string"><text:p>Site</text:p></table:table-cell></table:table-row>
<table:table-row><table:table-cell office:value-type="string" table:number-rows-spanned="2" table:number-columns-spanned="1"><text:p>North</text:p></table:table-cell><table:table-cell office:value-type="float" office:value="120"><office:annotation><text:p>checked by hand</text:p></office:annotation><text:p>120</text:p></table:table-cell><table:table-cell table:formula="of:=[.B2]*2" office:value-type="float" office:value="240"><text:p>240</text:p></table:table-cell><table:table-cell office:value-type="date" office:date-value="2024-03-05"><text:p>05.03.24</text:p></table:table-cell><table:table-cell office:value-type="string"><text:p><text:a xlink:href="https://example.com/kestrel">Kestrel yard</text:a></text:p></table:table-cell></table:table-row>
<table:table-row><table:covered-table-cell/><table:table-cell table:number-columns-repeated="2" office:value-type="float" office:value="80"><text:p>80</text:p></table:table-cell></table:table-row>
<table:table-row table:visibility="collapse"><table:table-cell office:value-type="string"><text:p>South</text:p></table:table-cell><table:table-cell office:value-type="float" office:value="45"><text:p>45</text:p></table:table-cell></table:table-row>
<table:table-row><table:table-cell office:value-type="string"><text:p>Total</text:p></table:table-cell><table:table-cell table:formula="of:=SUM([.B2:.B4];[$'Old stock'.A1])" office:value-type="float" office:value="252"><text:p>252</text:p></table:table-cell><table:table-cell table:formula="of:=[.B5]/[.#REF!]" office:value-type="string" office:string-value="" ><text:p>#REF!</text:p></table:table-cell></table:table-row>
</table:table>
<table:table table:name="Old stock" table:style-name="ta2"><table:table-row><table:table-cell office:value-type="float" office:value="7"><text:p>7</text:p></table:table-cell></table:table-row></table:table>
</office:spreadsheet></office:body></office:document-content>"""


def ods(path, mimetype=True, entry="", content=CONTENT):
    """A spreadsheet as LibreOffice writes it. mimetype=False: without the entry that names the type, as Google Sheets did."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        if mimetype: z.writestr("mimetype", ODS)
        z.writestr("META-INF/manifest.xml", f'<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"><manifest:file-entry manifest:full-path="/" manifest:media-type="{ODS}"/>'
                                            f'<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml">{entry}</manifest:file-entry></manifest:manifest>')
        z.writestr("content.xml", content)
    return path


def rows_of(text):
    """{first cell: line} of the first sheet's table."""
    first = text.split("</sheet>")[0]
    return {line.split(" | ")[0].strip("| "): line for line in first.split("\n") if line.startswith("| ")}


def test_a_binary_workbook_is_read_without_office(engine_cli):
    r = engine_cli(DATA / "binary_excel.xlsb", XREAD_RENDERER="none")
    assert "error" not in r, r["error"]
    text = r["text"]; head = text.split("\n")[0]; rows = rows_of(text)
    assert 'format="xlsb"' in head and 'sheets="2"' in head and "converted=" not in head, head
    assert rows["2"] == "| 2 | North | 120 | 240 [=B2*2] | 2024-03-05 00:00:00 | [Kestrel yard](https://example.com/kestrel) | KESTREL-HIDDEN |"
    assert rows["3"].startswith("| 3 | North [merged] | 80 | 160 [=B3*2] |")
    assert rows["4 (hidden)"].startswith("| 4 (hidden) | South | 45 | 90 [=B4*2] |")
    assert rows["5"].startswith("| 5 | Total | 245 [=SUM(B2:B4)] | 90 [=IFERROR(SUMIFS(C2:C4,B2:B4,45),0)] |"), rows["5"]  # functions newer than the .xls format
    assert 'hidden-rows="4" hidden-cols="F"' in text and '<sheet name="Vault"' in text and 'state="hidden"' in text and "KESTREL-VAULT" in text
    assert "<embedded-image " in text and 'size="96x64"' in text and "Crates per depot" in text  # the picture and the chart
    note = [line for line in text.split("\n") if line.startswith("<not-covered>")]
    assert len(note) == 1 and "1 cell comment" in note[0] and "an Excel binary workbook" in note[0], note


def test_an_opendocument_spreadsheet_is_read_without_office(engine_cli, tmp_path):
    r = engine_cli(ods(tmp_path / "stock.ods"), XREAD_RENDERER="none")
    assert "error" not in r, r["error"]
    text = r["text"]; head = text.split("\n")[0]; rows = rows_of(text)
    assert 'format="ods"' in head and 'sheets="2"' in head and "converted=" not in head, head
    assert rows["2"] == "| 2 | North | 120 | 240 [=B2*2] | 2024-03-05 00:00:00 | [Kestrel yard](https://example.com/kestrel) |"
    assert rows["3"].startswith("| 3 | North [merged] | 80 | 80 |")  # a merged cell, and a cell written once for two columns
    assert rows["4 (hidden)"].startswith("| 4 (hidden) | South | 45 |")
    assert rows["5"].startswith("| 5 | Total | 252 [=SUM(B2:B4,'Old stock'!A1)] | #REF! [=B5/#REF!] |"), rows["5"]  # formulas in the form Excel writes them
    assert 'hidden-rows="4" hidden-cols="E"' in text and '<sheet name="Old stock"' in text and 'state="hidden"' in text
    assert text.count("<not-covered>") == 1 and "1 cell comment" in text and "an OpenDocument spreadsheet" in text


def test_neither_is_converted_where_office_is_installed(engine_cli, tmp_path):
    for f in (DATA / "binary_excel.xlsb", ods(tmp_path / "stock.ods")):
        here, there = engine_cli(f)["text"], engine_cli(f, XREAD_RENDERER="none")["text"]  # with whatever this machine has, and without
        assert "converted=" not in here.split("\n")[0], here.split("\n")[0]
        assert here.split("\n")[1:] == there.split("\n")[1:], f.name  # the first line names the cache folder, which is another one


def test_one_that_cannot_be_read_gets_one_line_and_no_conversion(engine_cli, tmp_path):
    """A file that is damaged inside or protected by a password; before, Office was asked to convert it."""
    cut = tmp_path / "ledger.xlsb"  # half of the first sheet is missing: its other rows alone would pass for the whole sheet
    with zipfile.ZipFile(DATA / "binary_excel.xlsb") as a, zipfile.ZipFile(cut, "w") as b:
        for n in a.namelist(): b.writestr(n, a.read(n)[:571] if n.endswith("sheet1.bin") else a.read(n))
    protected = tmp_path / "sealed.xlsb"; protected.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 4096)
    cases = {cut: "xread could not read", ods(tmp_path / "torn.ods", content=CONTENT[:2000]): "ask the user", protected: "password",
             ods(tmp_path / "locked.ods", entry='<manifest:encryption-data manifest:checksum="x"/>', content="\x01\x02"): "password-protected"}
    for f, word in cases.items():
        error = engine_cli(f)["error"]
        assert error.startswith(f.name) and word in error and "\n" not in error and "conver" not in error and str(tmp_path) not in error, error


def test_a_spreadsheet_is_known_by_what_it_holds(engine_cli, tmp_path):
    """An .ods without the entry that names its type, and an .xlsx under another name."""
    assert "240 [=B2*2]" in engine_cli(ods(tmp_path / "google.ods", mimetype=False), XREAD_RENDERER="none")["text"]
    wb = Workbook(); wb.active["A1"] = "Harbour levy 230 pounds"; wb.save(tmp_path / "book.xlsx"); (tmp_path / "book.xlsx").replace(tmp_path / "renamed.ods")
    r = engine_cli(tmp_path / "renamed.ods", XREAD_RENDERER="none"); assert "Harbour levy 230 pounds" in r.get("text", ""), r
