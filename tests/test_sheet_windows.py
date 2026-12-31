"""A sheet with more than 12 KB of cell text is read in row windows: the first rows up to about 12 KB, which rows they are and how to ask for
the next ones; pages="<sheet>!a:b" (Excel's row-range notation) returns rows a to b, within the read's text limit.
Every row and column that holds a value is read, and only the used range is written. A cell range "<sheet>!BJ1:BJ5" selects columns, and
a merged cell's value is repeated, marked [merged], on the rows it covers."""
import re

from openpyxl import Workbook


def workbook(path, rows=2000):
    wb = Workbook(); ws = wb.active; ws.title = "Raw Data"
    ws.append(["Region", "Product", "Units", "Price", "Note"])
    for r in range(2, rows + 1): ws.append([f"Region {r % 7}", f"Product {r % 13}", r * 3, round(r * 1.25, 2), f"row {r} note"])
    ws.row_dimensions[1500].hidden = True
    small = wb.create_sheet("Small"); small["A1"] = "tiny"
    wb.save(path); return path


def sheet(text, name):
    return re.search(rf'<sheet [^>]*name="{name}"[^>]*>.*?</sheet>', text, re.S).group(0)


def row_numbers(block):
    return [int(m.group(1)) for m in re.finditer(r"^\| (\d+)(?: \(hidden\))? \|", block, re.M)]


def test_a_large_sheet_comes_in_a_first_window(engine_cli, tmp_path):
    r = engine_cli(workbook(tmp_path / "book.xlsx"), pages="Raw Data")
    block = sheet(r["text"], "Raw Data"); rows = row_numbers(block)
    assert rows[0] == 1 and 50 < len(rows) < 2000 and rows == list(range(1, len(rows) + 1)), rows[:3] + rows[-3:]
    assert len(block.encode("utf-8")) < 14 * 1024, len(block.encode("utf-8"))
    assert f'rows="1-{rows[-1]}"' in block.splitlines()[0], block.splitlines()[0]
    nxt = f'pages="Raw Data!{rows[-1] + 1}:'
    assert nxt in r["text"] and "find:" in r["text"], r["text"][-600:]


def test_a_row_range_returns_those_rows(engine_cli, tmp_path):
    r = engine_cli(workbook(tmp_path / "book.xlsx"), pages="Raw Data!1495:1505")
    block = sheet(r["text"], "Raw Data")
    assert row_numbers(block) == list(range(1495, 1506)), row_numbers(block)
    assert "| 1500 (hidden) |" in block and 'rows="1495-1505"' in block.splitlines()[0]
    assert "| row | A |" in block, "the column letters stay at the top of every window"


def test_a_small_sheet_is_read_whole(engine_cli, tmp_path):
    r = engine_cli(workbook(tmp_path / "book.xlsx"), pages="Small")
    block = sheet(r["text"], "Small")
    assert "tiny" in block and "rows=" not in block.splitlines()[0] and "Raw Data!" not in r["text"]


def zones(path):
    """5,000 rows; one value in column BJ; a cell merged over rows 4700-4900; a formatted empty cell far to the right."""
    from openpyxl.styles import Font
    wb = Workbook(); ws = wb.active; ws.title = "Zones"
    ws.append(["District", "School", "Address"])
    for r in range(2, 5001): ws.append([None, None, f"Lane {r} No. {r % 97}"])
    ws["B4700"] = "Harbour Kindergarten"; ws.merge_cells("B4700:B4900")
    ws["BJ3"] = "centre distance 412.5"
    ws.cell(5000, 200).font = Font(bold=True)  # the declared range reaches column GR; nothing is there
    wb.save(path); return path


def test_rows_and_columns_past_row_2000_and_column_an_are_read(engine_cli, tmp_path):
    book = zones(tmp_path / "zones.xlsx")
    r = engine_cli(book, pages="find:Lane 4801 No")
    assert 'matches="1"' in r["text"] and "| 4801 |" in r["text"], r["text"][:600]
    assert "Harbour Kindergarten [merged]" in r["text"], "the merged cell's value on the row it covers"
    assert "centre distance 412.5" in engine_cli(book, pages="find:centre distance")["text"]
    block = sheet(engine_cli(book, pages="Zones!4800:4802")["text"], "Zones")
    assert row_numbers(block) == [4800, 4801, 4802] and "Lane 4801 No" in block, block[:400]
    head = next(l for l in block.splitlines() if l.startswith("| row |"))
    assert head.rstrip().endswith("| BJ |"), "columns end at the last one that holds a value: " + head[-60:]
    block = sheet(engine_cli(book, pages="Zones!BJ1:BJ5")["text"], "Zones")
    assert "| row | BJ |" in block and "centre distance 412.5" in block and "Lane" not in block, block[:400]
