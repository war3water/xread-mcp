"""Cache files are written under a temporary name and moved into place, meta.json last, with one lock per cache entry, so parallel first
reads convert a file once and no reader meets a half-written file."""
import json
import os
import subprocess
import sys


from conftest import ENGINE, SAMPLE

TRIALS = int(os.environ.get("XREAD_TEST_TRIALS", "20"))  # 8 parallel cold reads each


def test_parallel_first_reads_convert_once(tmp_path):
    for t in range(TRIALS):
        cache = tmp_path / f"trial{t}"
        env = {**os.environ, "XREAD_CACHE": str(cache), "XREAD_TRACE": "1"}
        procs = [subprocess.Popen([sys.executable, str(ENGINE), "readjson", str(SAMPLE), "--pages=p1"], stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=env) for _ in range(8)]
        outs = [p.communicate(timeout=300)[0].decode("utf-8") for p in procs]
        errors = [json.loads(o).get("error") if o.strip() else "no output" for o in outs]
        assert errors == [None] * 8, f"trial {t}: {errors}"
        assert len(set(outs)) == 1, f"trial {t}: {len(set(outs))} different results"
        conversions = (cache / "trace.log").read_text(encoding="utf-8").count("cache miss")
        assert conversions == 1, f"trial {t}: the file was converted {conversions} times"
