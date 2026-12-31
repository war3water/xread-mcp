"""Rows and columns hidden in Excel are named: the sheet tag lists them (hidden-rows, hidden-cols) and each hidden row's number and hidden
column's letter in the table says "(hidden)"; the cells stay, as with hidden text elsewhere."""
import re

from openpyxl import Workbook


def workbook(path):
    wb = Workbook(); ws = wb.active; ws.title = "Data"
    for r in range(1, 8):
        for c in range(1, 6): ws.cell(r, c, f"r{r}c{c}")
    ws.row_dimensions[3].hidden = True
    for r in (5, 6): ws.row_dimensions[r].hidden = True
    ws.column_dimensions["C"].hidden = True
    wb.create_sheet("Plain")["A1"] = "nothing hidden"
    wb.save(path); return path


def sheet_block(text, name):
    return re.search(rf'<sheet [^>]*name="{name}"[^>]*>.*?</sheet>', text, re.S).group(0)


def test_hidden_rows_and_columns_are_named(engine_cli, tmp_path):
    r = engine_cli(workbook(tmp_path / "book.xlsx"))
    block = sheet_block(r["text"], "Data"); tag = block.splitlines()[0]
    assert 'hidden-rows="3,5-6"' in tag and 'hidden-cols="C"' in tag, tag
    assert "r3c1" in block, "a hidden row's cells stay in the table"
    rows = {line.split("|")[1].strip(): line for line in block.splitlines() if line.startswith("|")}
    assert "3 (hidden)" in rows and "5 (hidden)" in rows and "4" in rows, list(rows)
    header = next(line for line in block.splitlines() if line.startswith("| row"))
    assert "C (hidden)" in header and "D (hidden)" not in header, header
    plain = sheet_block(r["text"], "Plain").splitlines()[0]  # a sheet without hidden rows has no such attributes
    assert "hidden-rows" not in plain and "hidden-cols" not in plain, plain
