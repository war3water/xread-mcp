"""When xread covers only part of a file, the result names what it did not return and the next step, in a <not-covered> element.
What happens when xread fails on a file: test_read_router.py."""
import re

from conftest import write_pdf


def with_attached_file(src, dst):
    """A copy of a PDF with a file attached to it (a PDF can carry files, as an e-mail does)."""
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(str(src)); pdf.new_attachment("figures.csv").set_data(b"quarter,revenue\nQ1,120\n"); pdf.save(str(dst)); pdf.close()
    return dst


def not_covered(text):
    return re.findall(r"<not-covered>(.*?)</not-covered>", text, re.S)


def test_a_result_names_what_xread_does_not_return_and_the_next_step(engine, tmp_path):
    plain = write_pdf(tmp_path / "plain.pdf", [[{"text": "Quarterly report", "at": (20, 200)}]])
    r = engine.render(engine.convert(plain), images=False)
    assert not_covered(r["text"]) == [], r["text"]  # nothing left out: no note
    r = engine.render(engine.convert(with_attached_file(plain, tmp_path / "with_file.pdf")), images=False)
    notes = not_covered(r["text"])
    assert len(notes) == 1 and "1 attached file" in notes[0] and "your own tools" in notes[0], r["text"]

    from openpyxl import Workbook
    from openpyxl.comments import Comment
    wb = Workbook(); ws = wb.active; ws.title = "Ledger"; ws.append(["Account", "Amount"])
    for k in range(3000): ws.append([f"ACC-{k:05d}", k * 3.5])
    ws["B2"].comment = Comment("checked by audit", "auditor"); wb.save(tmp_path / "ledger.xlsx")
    r = engine.render(engine.convert(tmp_path / "ledger.xlsx"))
    notes = not_covered(r["text"])
    assert any("1 cell comment" in n and "xl/comments" in n for n in notes), notes  # a part of the file xread does not read
    assert any("does not calculate" in n and "script" in n for n in notes), notes  # rows are returned, sums are a script's work
