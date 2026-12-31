"""The cache folder's name covers the file, the engine version and the render settings, and a hit is checked against the file's hash and size."""
import json
import re
from pathlib import Path

import pytest
from PIL import Image

from conftest import SAMPLE


def cache_of(text):
    return Path(re.search(r'cache="([^"]+)"', text).group(1))


def test_render_settings_are_part_of_the_key(engine_cli):
    big = engine_cli(SAMPLE, "p1", XREAD_MAX_SIDE="1600")
    small = engine_cli(SAMPLE, "p1", XREAD_MAX_SIDE="800")
    assert max(Image.open(big["images"][0]).size) == 1600
    assert max(Image.open(small["images"][0]).size) == 800


def test_a_new_engine_version_does_not_serve_old_images(engine, monkeypatch):
    first = engine.render(engine.convert(SAMPLE), "p1")["images"][0]
    Image.new("RGB", (10, 10), "red").save(first)  # stands for a page image made by the old engine
    monkeypatch.setattr(engine, "VERSION", engine.VERSION + "-next")
    again = engine.render(engine.convert(SAMPLE), "p1")["images"][0]
    assert Image.open(again).size != (10, 10)


@pytest.mark.parametrize("field, wrong", [("sha256", "0" * 64), ("size", 1)])
def test_a_hit_is_checked_against_the_file(engine, field, wrong):
    meta = engine.convert(SAMPLE)
    entry = Path(meta["cache"])
    stored = json.loads((entry / "meta.json").read_text(encoding="utf-8"))
    stored[field] = wrong  # the entry now claims to hold another file (a collision, or a damaged entry)
    (entry / "meta.json").write_text(json.dumps(stored), encoding="utf-8")
    (entry / "units.json").write_text(json.dumps({u["id"]: "TEXT OF ANOTHER FILE" for u in meta["units"]}), encoding="utf-8")
    text = engine.render(engine.convert(SAMPLE), "p1", images=False)["text"]
    assert "TEXT OF ANOTHER FILE" not in text
