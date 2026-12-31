"""Makes the Excel files the tests read (tests/data/old_excel.xls, old_excel_chart.xls, binary_excel.xlsb). Run once,
on a machine with Microsoft Excel: python tests/make_xls_fixture.py [file name ...] (no name: all three). The files
are committed, so the tests need no Excel.
Excel is started hidden and is told to quit at the end; only the instance this script started.

What old_excel.xls holds, each for one thing the reader returns: sheet "Depots" with a text, numbers and a date; a formula
(B5), a formula filled down (C2:C4); a merged cell (A2:A3); a hidden row (4) and a hidden column (F); a link (E2); a
comment (B2); a picture (anchored at H2); and a hidden sheet "Vault". old_excel_chart.xls is the same with a chart, and
binary_excel.xlsb is old_excel_chart.xls in Excel's binary format, with a formula of two functions that .xls does not have (C5)."""
import shutil, sys, tempfile
from pathlib import Path
import win32com.client as w
from PIL import Image, ImageDraw
out = Path(__file__).parent / "data"; out.mkdir(exist_ok=True); tmp = Path(tempfile.mkdtemp(prefix="xls_fixture_"))
img = Image.new("RGB", (96, 64), "white"); d = ImageDraw.Draw(img); d.rectangle([8, 8, 88, 56], outline="navy", width=4); d.line([8, 56, 88, 8], fill="firebrick", width=4); img.save(tmp / "mark.png")
a = w.DispatchEx("Excel.Application"); a.Visible = False; a.DisplayAlerts = False
try:
    for name, chart, code in (("old_excel.xls", False, 56), ("old_excel_chart.xls", True, 56), ("binary_excel.xlsb", True, 50)):
        if sys.argv[1:] and name not in sys.argv[1:]: continue
        b = a.Workbooks.Add(); s = b.Worksheets(1); s.Name = "Depots"
        for k, v in enumerate(("Depot", "Crates", "Double", "Opened", "Site", "Secret"), 1): s.Cells(1, k).Value = v
        s.Cells(2, 1).Value = "North"; s.Range("A2:A3").Merge(); s.Cells(4, 1).Value = "South"; s.Cells(5, 1).Value = "Total"
        s.Cells(2, 2).Value = 120; s.Cells(3, 2).Value = 80; s.Cells(4, 2).Value = 45; s.Cells(5, 2).Formula = "=SUM(B2:B4)"
        s.Cells(2, 3).Formula = "=B2*2"; s.Range("C2:C4").FillDown()
        if code == 50: s.Cells(5, 3).Formula = "=IFERROR(SUMIFS(C2:C4,B2:B4,45),0)"
        s.Cells(2, 4).Formula = "=DATE(2024,3,5)"; s.Cells(2, 4).Value = s.Cells(2, 4).Value; s.Cells(2, 4).NumberFormat = "yyyy-mm-dd"
        s.Cells(2, 5).Value = "Kestrel yard"; s.Hyperlinks.Add(s.Cells(2, 5), "https://example.com/kestrel")
        s.Cells(2, 6).Value = "KESTREL-HIDDEN"; s.Columns(6).Hidden = True; s.Rows(4).Hidden = True
        s.Cells(2, 2).AddComment("checked by hand")
        s.Shapes.AddPicture(str(tmp / "mark.png"), False, True, s.Cells(2, 8).Left, s.Cells(2, 8).Top, 96, 64)
        if chart:
            c = s.Shapes.AddChart2(-1, 51, s.Cells(8, 1).Left, s.Cells(8, 1).Top, 300, 180).Chart; c.SetSourceData(s.Range("A1:B3")); c.HasTitle = True; c.ChartTitle.Text = "Crates per depot"
        v = b.Worksheets.Add(None, s); v.Name = "Vault"; v.Cells(1, 1).Value = "KESTREL-VAULT"; v.Visible = 0
        b.RemovePersonalInformation = True  # no author name in the file
        s.Activate(); b.SaveAs(str(tmp / name), FileFormat=code); b.Close(False); shutil.copy(tmp / name, out / name)
        print(name, (out / name).stat().st_size, "bytes")
finally: a.Quit()
shutil.rmtree(tmp, ignore_errors=True)
