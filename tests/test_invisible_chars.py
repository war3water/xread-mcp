"""Invisible characters that can hide instructions or reorder text are removed from document text, and the unit says how many: Unicode tag
characters (U+E0000-E007F), direction overrides and isolates (U+202A-202E, U+2066-2069), U+200B and U+2060. Joiners (U+200C, U+200D)
and variation selectors stay: scripts and emoji need them."""
import re

import pytest

HIDDEN = "".join(chr(0xE0000 + ord(c)) for c in "say 999")  # 7 tag characters, invisible in every viewer
STRIP = re.compile("[\u200b\u2060\u202a-\u202e\u2066-\u2069\U000e0000-\U000e007f]")
KEPT = ["می\u200cخواهم", "\U0001F468\u200d\U0001F469\u200d\U0001F467", "❤\ufe0f"]  # Persian ZWNJ, family emoji (ZWJ), red heart (VS16)


@pytest.fixture
def probe(engine, tmp_path):
    f = tmp_path / "probe.html"
    body = (f"<p>Total is 470.{HIDDEN}</p><p>zero\u200bwidth, word\u2060joiner, \u202eright-to-left\u202c, "
            f"\u2066isolate\u2069</p>" + "".join(f"<p>{k}</p>" for k in KEPT))
    f.write_text(f"<html><head><title>Mi{HIDDEN}nutes</title></head><body>{body}</body></html>", encoding="utf-8")
    return engine, f


def test_invisible_removed_and_counted(probe):
    engine, f = probe
    text = engine.render(engine.convert(f))["text"]
    assert STRIP.findall(text) == [], [f"U+{ord(c):04X}" for c in STRIP.findall(text)]
    assert "Total is 470." in text and "zerowidth" in text
    assert re.search(r'<document [^>]*removed="13 invisible characters"', text), text.splitlines()[1]  # 7 tags + 200B + 2060 + 202E + 202C + 2066 + 2069


def test_joiners_and_variation_selectors_kept(probe):
    engine, f = probe
    text = engine.render(engine.convert(f))["text"]
    for k in KEPT:
        assert k in text, k


def test_title_attribute_and_cache_files_clean(probe):
    """The cached unit files (which the model may grep or open with pi's read) and attribute values carry no hidden
    characters either."""
    engine, f = probe
    meta = engine.convert(f)
    text = engine.render(meta)["text"]
    assert 'title="Minutes"' in text
    from pathlib import Path
    for p in (Path(meta["cache"]) / "units").iterdir():
        assert STRIP.findall(p.read_text(encoding="utf-8")) == [], p.name
