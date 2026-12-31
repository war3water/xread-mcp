"""What the model may ask for besides pages with their pictures: the index, the whole text as a file, pictures without text, and passages
(N whole lines around each match), in one document or a folder."""
import re
import shutil

import pytest

from conftest import ROOT, SAMPLE

WORDS = "lessons were shared with Westmoor"


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "docs"; d.mkdir(); shutil.copy2(SAMPLE, d / "a.pdf"); shutil.copy2(ROOT / "samples" / "macro-workbook.xlsm", d / "b.xlsm"); return d


def test_an_index_names_the_pages_without_text_or_pictures(engine):
    r = engine.read_path(str(SAMPLE), None, "p1-p3", text="index")
    assert r["images"] == [] and "<outline>" in r["text"] and re.search(r"^p3 +\d+ chars", r["text"], re.M) and "<page " not in r["text"], r["text"]


def test_the_text_file_holds_the_whole_text_and_its_line_numbers(engine):
    r = engine.read_path(str(SAMPLE), None, text="file"); path, lines = re.search(r'<text-file path="([^"]+)".*? lines="(\d+)"', r["text"]).groups()
    whole = open(path, encoding="utf-8").read(); at = int(re.search(r"^p11-p20: line (\d+)", r["text"], re.M)[1])
    assert WORDS in whole and abs(len(whole.splitlines()) - int(lines)) <= 1 and r["images"] == []
    assert any('n="11"' in l for l in whole.splitlines()[at - 1:at + 2]), whole.splitlines()[at - 1:at + 2]


def test_pictures_without_text(engine):
    r = engine.read_path(str(SAMPLE), None, "p2", text="none", picture="small")
    assert len(r["images"]) == 1 and 'text="not asked for"' in r["text"] and "lessons" not in r["text"], r["text"]


def test_a_call_for_nothing_or_for_an_unknown_form_is_one_line(engine):
    nothing = engine.read_path(str(SAMPLE), None, "p1", text="none", picture="none")
    assert nothing["error"].endswith("leaves nothing to return.")
    assert engine.read_path(str(SAMPLE), None, "p1", text="large")["error"] == "text is one of full, index, file, none, not large."


def test_passages_hold_the_lines_around_a_match(engine):
    hit = lambda pages: re.search(r'<hit unit="p40"[^>]*>\n(.*?)\n</hit>', engine.read_path(str(SAMPLE), None, pages)["text"], re.S)[1].splitlines()
    short, passage = hit("find:" + WORDS), hit("find 5:" + WORDS)
    assert WORDS in " ".join(l.strip() for l in passage) and len(passage) > len(short), (short, passage)
    page = [l.strip() for l in engine.read_path(str(SAMPLE), None, "p40", picture="none")["text"].splitlines()]
    assert all(l.strip() in page for l in passage if l != "--"), passage  # whole lines, not cut
    assert hit("find:" + WORDS) == short  # the number holds for one read only


def test_a_folder_in_one_call(engine, folder):
    index, files, passages = (engine.read_path(str(folder), None, **k)["text"] for k in ({"text": "index"}, {"text": "file"}, {"spec": "find 2:Westmoor"}))
    assert index.count("<outline>") == 2 and "a.pdf" in index and "b.xlsm" in index
    assert files.count("<text-file ") == 2
    assert '<xread file="a.pdf"' in passages and "<hit " in passages and "b.xlsm" in passages
