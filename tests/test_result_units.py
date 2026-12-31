"""With XREAD_RESULT_UNITS set (Claude Code's MCP profile), a read returns only the pages whose text and images fit that many units, counted
as Claude Code counts an MCP result before cutting it (1 unit per text character, 6,400 per image, 100,000 in all), and names the rest."""
import re

from conftest import write_pdf

UNITS = 100_000


def dense(tmp_path, n, lines=40):
    """Pages of about 4,400 characters each, like the 10-K pages of mmlb-1069."""
    return write_pdf(tmp_path / "dense.pdf", [[{"text": f"Page {k} line {i}: " + "net revenue by segment " * 4, "at": (10, 780 - 19 * i), "size": 5}
                                               for i in range(lines)] for k in range(1, n + 1)], size=(612, 792))


def light(tmp_path, n):
    return write_pdf(tmp_path / "light.pdf", [[{"text": f"Slide-like page {k}", "at": (40, 400), "size": 24}] for k in range(1, n + 1)])


def units(r):
    return len(r["text"]) + 6400 * len(r["images"])


def read_ids(text):
    m = re.search(r'read="([^"]+)"', text.splitlines()[0]); return m.group(1) if m else ""


def test_dense_pages_are_returned_only_as_far_as_they_fit(engine, tmp_path, monkeypatch):
    meta = engine.convert(dense(tmp_path, 12))
    r = engine.render(meta, "p1-p10", picture="page")  # without the setting nothing changes
    assert read_ids(r["text"]) == "p1-p10" and len(r["images"]) == 10
    monkeypatch.setattr(engine, "RESULT_UNITS", UNITS); monkeypatch.setattr(engine, "PAGES_PER_READ", 15)
    assert sum(len(t) for t in engine.unit_texts(meta).values()) / 12 > 3600, "the test pages must be dense"
    r = engine.render(meta, "p1-p10", picture="page")
    kept = read_ids(r["text"]); n = int(kept.split("-p")[-1]) if "-p" in kept else 1
    assert 1 <= n < 10 and kept == (f"p1-p{n}" if n > 1 else "p1"), kept
    assert units(r) <= UNITS, units(r)
    assert len(r["images"]) == n, "every page returned comes with its image"
    note = re.search(r"<note>(.*?)</note>", r["text"], re.S).group(1)
    rest = f"p{n + 1}-p10" if n + 1 < 10 else "p10"
    assert rest in note and "size limit" in note and f'pages="{rest}"' in note, note


def test_light_pages_may_come_more_than_ten_at_a_time(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "RESULT_UNITS", UNITS); monkeypatch.setattr(engine, "PAGES_PER_READ", 15)
    r = engine.render(engine.convert(light(tmp_path, 14)), "p1-p12", picture="page")
    assert read_ids(r["text"]) == "p1-p12" and len(r["images"]) == 12 and units(r) <= UNITS, (read_ids(r["text"]), units(r))
