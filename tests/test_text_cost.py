"""Few input tokens on documents with text:
  A. pages="find:<words>" searches the document's own text and returns the matching lines with the lines around them, as grep -C does; in
     a sheet the header and every matching row;
  B. the cache folder's name is 16 hex characters: every path the model sees is short;
  C. a workbook with more cell text than SHEET_OUTLINE_BYTES first returns an outline: each sheet's size and first rows."""
import re


from conftest import write_pdf


def report(tmp_path, pages_with_phrase, n=40, phrase="harbour dredging levy"):
    pages = [[{"text": f"Page {k}: routine notes about depots and schedules.", "at": (30, 250)}] +
             ([{"text": f"The {phrase.title()} was set at {k * 10} pounds.", "at": (30, 200)}] if k in pages_with_phrase else [])
             for k in range(1, n + 1)]
    return write_pdf(tmp_path / "report.pdf", pages)


def test_find_returns_the_matching_pages_and_lines(engine, tmp_path):
    meta = engine.convert(report(tmp_path, {7, 23, 31}))
    r = engine.render(meta, "find:harbour dredging levy")
    assert r["mode"] == "find" and r["images"] == [], r
    hits = re.findall(r'<hit unit="(p\d+)"[^>]*>\n(.*?)\n</hit>', r["text"], re.S)
    assert [u for u, _ in hits] == ["p7", "p23", "p31"], r["text"]
    assert "set at 230 pounds" in dict(hits)["p23"] and "Page 8:" not in r["text"], r["text"]  # no line of a page without a match
    assert all("\\" not in body and ":/" not in body for _, body in hits)  # the hits carry no paths (grep's lines began with one)


def test_find_shows_the_lines_around_a_match(engine, tmp_path):
    """The answer often stands on the line after the words searched for."""
    lines = ["Appendix C: options of the loader", "queue-depth sets how many jobs may wait.", "The default is 8.", "It may be raised to 64.",
             "batch-size sets how many rows go in one write.", "A larger value uses more memory.", "(default: 32)",
             "retry-count sets how often a write is tried again.", "The default is 3.", "Each retry waits twice as long.", "End of appendix C."]
    pdf = write_pdf(tmp_path / "options.pdf", [[{"text": t, "at": (30, 270 - 22 * k)} for k, t in enumerate(lines)]])
    r = engine.render(engine.convert(pdf), "find:batch-size")
    hit = re.search(r'<hit unit="p1" matches="1">\n(.*?)\n</hit>', r["text"], re.S).group(1).split("\n")
    assert hit == lines[2:7], r["text"]  # the matching line, two before and two after: grep -C 2


def test_find_in_a_sheet_returns_the_header_and_every_matching_row(engine, tmp_path):
    meta = engine.convert(workbook(tmp_path / "ledger.xlsx", 3000))
    r = engine.render(meta, "find:consignment number 17")  # 17, 170-179, 1700-1799: 111 rows
    hit = re.search(r'<hit unit="Ledger" rows="111"[^>]*>\n(.*?)\n</hit>', r["text"], re.S).group(1).split("\n")
    assert hit[0] == "| row | A | B | C | D |" and hit[2].startswith("| 19 | 2026-01-18 | ACC-00017 |"), hit[:3]
    assert len(hit) == 2 + 111 and hit[-1].startswith("| 1801 |"), hit[-1]
    r = engine.render(meta, "find:consignment")  # every row matches: what fits is shown, the rest is counted and named
    shown = int(re.search(r'<hit unit="Ledger" rows="3000" shown="(\d+)"', r["text"]).group(1))
    assert 50 < shown < 3000 and len(r["text"].encode("utf-8")) < 16 * 1024, (shown, len(r["text"]))
    assert f"{3000 - shown} more rows match, from row {shown + 2} on" in r["text"] and f'pages="Ledger!{shown + 2}:3001"' in r["text"], r["text"][-500:]


def test_find_takes_alternatives_and_ignores_case_and_spacing(engine, tmp_path):
    meta = engine.convert(report(tmp_path, {4}))
    r = engine.render(meta, "find:no such thing|HARBOUR   dredging")
    assert re.findall(r'<hit unit="(p\d+)"', r["text"]) == ["p4"], r["text"]


def test_find_lists_at_most_the_cap_and_names_the_rest(engine, tmp_path):
    meta = engine.convert(report(tmp_path, set(range(1, 41))))
    r = engine.render(meta, "find:dredging")
    shown = re.findall(r'<hit unit="(p\d+)"', r["text"])
    assert len(shown) == engine.FIND_MAX_UNITS and shown[0] == "p1", shown
    assert f'p{engine.FIND_MAX_UNITS + 1}-p40' in r["text"], r["text"][-400:]


def test_find_without_a_match_is_one_line(engine, tmp_path):
    meta = engine.convert(report(tmp_path, set()))
    r = engine.render(meta, "find:dredging")
    assert r["mode"] == "find" and "no match" in r["text"] and "<hit" not in r["text"], r["text"]


def test_find_in_a_document_without_text_returns_the_document_itself(engine, tmp_path):
    """Nothing can be searched, so the result is what the same call without pages= returns, after one line that says so: a long scan's
    outline with its contact sheets, a short scan's pages."""
    long = engine.convert(write_pdf(tmp_path / "scan.pdf", [[{"picture": (20, 20, 380, 280)}] for _ in range(12)]))
    r, plain = engine.render(long, "find:dredging"), engine.render(long)
    assert r["mode"] == "outline" and len(r["images"]) == 1 and r["images"] == plain["images"], r["text"]
    assert "<outline>" in r["text"] and "<overview " in r["text"] and "<hit" not in r["text"], r["text"]
    note = re.search(r"<note>([^<]*no text[^<]*)</note>", r["text"])
    assert note and "dredging" in note.group(1) and r["text"].index(note.group(0)) < r["text"].index("<outline>"), r["text"]
    short = engine.convert(write_pdf(tmp_path / "short.pdf", [[{"picture": (20, 20, 380, 280)}] for _ in range(3)]))
    r = engine.render(short, "find:dredging")
    assert r["mode"] == "read" and len(r["images"]) == 3 and 'read="p1-p3"' in r["text"] and "no text" in r["text"], r["text"]
    r = engine.render(short, "find:dredging", images=False)  # a model without image input: still the document, and the line
    assert r["images"] == [] and "no text" in r["text"] and 'read="p1-p3"' in r["text"], r["text"]


def test_a_long_document_with_little_text_comes_as_its_whole_text(engine, tmp_path, monkeypatch):
    """More than 10 pages, at most WHOLE_TEXT_BYTES of text: every page's whole text, no page images."""
    filler = "Routine notes about depots, schedules and the weekly rota of the northern yard."
    pages = [[{"text": f"Page {k}. {filler}", "at": (10, 250), "size": 8}] +
             ([{"text": "The two main focuses: the harbour dredging levy and the pilot rota.", "at": (10, 200), "size": 8}] if k == 11 else [])
             for k in range(1, 21)]
    meta = engine.convert(write_pdf(tmp_path / "deck.pdf", pages))
    r = engine.render(meta)
    assert r["mode"] == "outline" and r["images"] == [] and 'text="whole"' in r["text"].split("\n")[0], r["text"][:300]
    assert re.search(r'<page n="11" of="20">\n.*harbour dredging levy and the pilot rota', r["text"], re.S), r["text"]
    assert r["text"].count("<page ") == 20 and 'pages="p' in r["text"] and "page image" in r["text"], r["text"][-400:]
    assert len(engine.render(meta, "p11")["images"]) == 1  # a page read by name still returns its image
    monkeypatch.setattr(engine, "WHOLE_TEXT_BYTES", 500)  # more text than the budget: the outline as before
    r = engine.render(meta)
    assert r["mode"] == "outline" and "<outline>" in r["text"] and "pilot rota" not in r["text"], r["text"][:400]


def workbook(path, rows):
    from openpyxl import Workbook
    wb = Workbook(); ws = wb.active; ws.title = "Ledger"
    ws.append(["Date", "Account", "Description", "Amount"])
    for k in range(rows): ws.append([f"2026-01-{k % 28 + 1:02d}", f"ACC-{k:05d}", f"Payment for consignment number {k} to the northern depot", k * 3.5])
    wb.create_sheet("Notes").append(["Prepared by the finance team"])
    wb.save(path); return path


def test_a_large_workbook_first_returns_an_outline(engine, tmp_path):
    meta = engine.convert(workbook(tmp_path / "big.xlsx", 1500))
    r = engine.render(meta)
    assert r["mode"] == "outline" and len(r["text"].encode("utf-8")) < engine.SHEET_OUTLINE_BYTES, len(r["text"])
    assert 'name="Ledger"' in r["text"] and 'name="Notes"' in r["text"] and "ACC-00003" in r["text"] and "ACC-01400" not in r["text"], r["text"][:1500]
    assert 'pages="Ledger"' in r["text"] and "find:" in r["text"], r["text"][-600:]
    full = engine.render(meta, "Ledger")  # a large sheet comes in row windows, the next ones named
    assert "ACC-00003" in full["text"] and "ACC-01400" not in full["text"] and 'pages="Ledger!' in full["text"], full["text"][-300:]
    assert "ACC-01400" in engine.render(meta, "Ledger!1395:1405")["text"]


def test_a_small_workbook_is_read_whole_as_before(engine, tmp_path):
    r = engine.render(engine.convert(workbook(tmp_path / "small.xlsx", 20)))
    assert r["mode"] != "outline" and "ACC-00019" in r["text"] and "Prepared by the finance team" in r["text"], r["text"][:800]


def test_find_works_in_a_workbook(engine, tmp_path):
    r = engine.render(engine.convert(workbook(tmp_path / "big.xlsx", 1500)), "find:ACC-01234")
    hits = re.findall(r'<hit unit="([^"]+)"[^>]*>\n(.*?)\n</hit>', r["text"], re.S)
    assert len(hits) == 1 and hits[0][0] == "Ledger" and "consignment number 1234 " in hits[0][1], r["text"]
