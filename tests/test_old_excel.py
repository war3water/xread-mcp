"""Old Excel files (.xls, Excel 97-2003) are read from their own records, without Excel. The two files read here are made by
make_xls_fixture.py and committed, so these tests need no Excel; XREAD_RENDERER=none stands for a machine without Office."""
from pathlib import Path

DATA = Path(__file__).parent / "data"


def test_an_old_excel_file_is_read_without_office(engine_cli):
    r = engine_cli(DATA / "old_excel.xls", XREAD_RENDERER="none")
    assert "error" not in r, r["error"]
    text = r["text"]; head = text.split("\n")[0]
    assert 'format="xls"' in head and 'sheets="2"' in head and "converted=" not in head, head
    rows = {line.split(" | ")[0].strip("| "): line for line in text.split("\n") if line.startswith("| ")}
    assert rows["2"] == "| 2 | North | 120 | 240 [=B2*2] | 2024-03-05 00:00:00 | [Kestrel yard](https://example.com/kestrel) | KESTREL-HIDDEN |"  # number, formula, date, link
    assert rows["3"] == "| 3 | North [merged] | 80 | 160 [=B3*2] |  |  |  |"       # the merged cell's value on the row it covers; the filled-down formula at its own cell
    assert rows["4 (hidden)"] == "| 4 (hidden) | South | 45 | 90 [=B4*2] |  |  |  |"
    assert rows["5"] == "| 5 | Total | 245 [=SUM(B2:B4)] |  |  |  |  |"
    assert 'hidden-rows="4" hidden-cols="F"' in text and "| F (hidden) |" in text
    assert '<sheet name="Vault"' in text and 'state="hidden"' in text and "KESTREL-VAULT" in text
    assert '<embedded-image file="media/xls_image1.png" size="96x64" anchor="H2"/>' in text
    assert r["text"].count("<not-covered>") == 1 and "1 cell comment" in text   # the comment is named, not returned


def test_what_an_old_excel_file_holds_and_is_not_returned_is_named(engine_cli):
    """A chart cannot be taken from the records: without Office it is named, with the comment, and the note says what
    the file is. Before, the note of a converted .xls called the file a ZIP of XML parts."""
    text = engine_cli(DATA / "old_excel_chart.xls", XREAD_RENDERER="none")["text"]
    note = [line for line in text.split("\n") if line.startswith("<not-covered>")]
    assert len(note) == 1 and "1 chart, 1 cell comment" in note[0] and "an Excel 97-2003 workbook" in note[0] and "ZIP of XML parts" not in note[0], note
    assert "240 [=B2*2]" in text and "<chart " not in text


def test_an_old_excel_file_with_a_chart_is_read_without_office_where_office_is_installed(engine_cli):
    """Excel is never started for an .xls; its chart is named, on every machine."""
    here = engine_cli(DATA / "old_excel_chart.xls")["text"]  # with whatever this machine has
    assert "converted=" not in here.split("\n")[0], here.split("\n")[0]
    assert "<chart " not in here and "1 chart, 1 cell comment" in here and "240 [=B2*2]" in here


def test_an_old_excel_file_that_cannot_be_read_gets_one_line_and_no_conversion(engine_cli, tmp_path):
    """No Office program or LibreOffice is needed or asked for."""
    cut = tmp_path / "ledger.xls"; cut.write_bytes((DATA / "old_excel.xls").read_bytes()[:9000])
    error = engine_cli(cut)["error"]
    assert error.startswith("ledger.xls") and "Excel 97-2003" in error and "\n" not in error, error
    assert "conver" not in error and str(tmp_path) not in error, error
