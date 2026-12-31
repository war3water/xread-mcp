"""What xread does beside a read: one line in reads.log for the user, the same through the command line and the kept engine, and once a
day the deletion of what was not used for XREAD_CACHE_DAYS days."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from conftest import ENGINE, SAMPLE, write_pdf

DAY = 86400


def run(cache, *args, **env):
    return subprocess.run([sys.executable, str(ENGINE), "readjson", *map(str, args)], capture_output=True, text=True, encoding="utf-8",
                          env={**os.environ, "XREAD_CACHE": str(cache), **env}, check=True).stdout


def test_reads_log_says_what_was_read(tmp_path):
    cache = tmp_path / "cache"
    run(cache, os.path.relpath(SAMPLE)); run(cache, SAMPLE, "--pages=p3-p4"); run(cache, SAMPLE, "--pages=find:zzznothing"); run(cache, SAMPLE, "--pages=p99")
    ask = json.dumps({"path": str(SAMPLE), "pages": "p5", "region": "0,0,1,0.5"}) + "\n"
    subprocess.run([sys.executable, str(ENGINE), "serve"], input=ask, capture_output=True, text=True, encoding="utf-8",
                   env={**os.environ, "XREAD_CACHE": str(cache), "XREAD_WORKERS": "1"}, check=True)
    lines = (cache / "reads.log").read_text(encoding="utf-8").splitlines()
    assert all(f"  {SAMPLE}  " in l for l in lines)
    said = [l.split(f"  {SAMPLE}  ")[1] for l in lines]
    assert said[:3] == ["outline only", "read p3-p4, 2 pictures", "searched for zzznothing: nothing found"]
    assert said[3].startswith("not read: ") and said[4] == "read p5 (area 0,0,1,0.5), 1 picture"


def test_what_was_not_used_for_30_days_is_deleted(tmp_path):
    cache = tmp_path / "cache"; docs = [tmp_path / f"{n}.pdf" for n in ("unused", "used", "new")]
    for d in docs: write_pdf(d, [[{"text": d.stem, "at": (50, 200)}]])
    entry = {d.stem: Path(json.loads(run(cache, d))["images"][0]).parent.parent for d in docs}
    ago = time.time() - 31 * DAY
    for n in ("unused", "used"):
        for f in (entry[n] / "meta.json", entry[n] / ".lock"): os.utime(f, (ago, ago))
    (cache / "mine").mkdir(); (cache / "mine" / "note.txt").write_text("not xread's"); os.utime(cache / "mine", (ago, ago))
    log = cache / "reads.log"; log.write_text("2020-01-01 10:00:00  old.pdf  read p1\n" + log.read_text(encoding="utf-8"), encoding="utf-8")
    run(cache, docs[1])  # cleaned today already: nothing goes, and this read counts as a use
    assert entry["unused"].exists()
    os.utime(cache / ".cleaned", (ago, ago)); run(cache, docs[2])
    assert not entry["unused"].exists() and entry["used"].exists() and entry["new"].exists()
    assert (cache / "mine" / "note.txt").exists() and not list(cache.glob(".old-*"))
    assert "old.pdf" not in log.read_text(encoding="utf-8") and "used.pdf" in log.read_text(encoding="utf-8")
