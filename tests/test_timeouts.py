"""The engine call has a timeout that kills the whole process tree, as pi's bash tool does (killProcessTree in pi's
packages/coding-agent/src/utils/shell.ts); a converter run has its own, shorter timeout that kills the converter's process tree and the
Office process it started (test_office_reaper.py)."""
import os
import sys
import time

import pytest

from conftest import SAMPLE

SLEEPER = """import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(40)"])
open(os.environ["FAKE_PIDS"], "w").write(f"{os.getpid()} {child.pid}")
time.sleep(40)
"""  # stands for a hung program that started a program of its own; both end by themselves after 40 s


def alive(pid):
    if sys.platform == "win32":
        import ctypes
        k = ctypes.windll.kernel32; h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h: return False
        code = ctypes.c_ulong(); k.GetExitCodeProcess(h, ctypes.byref(code)); k.CloseHandle(h)
        return code.value == 259  # STILL_ACTIVE
    try: os.kill(pid, 0); return True
    except OSError: return False


def gone(pids, within=10):
    end = time.time() + within
    while time.time() < end and any(alive(p) for p in pids): time.sleep(0.2)
    return [p for p in pids if alive(p)]


def fake_program(tmp_path, name):
    """An executable that runs SLEEPER: a .cmd on Windows, a shell script elsewhere."""
    (tmp_path / f"{name}.py").write_text(SLEEPER, encoding="utf-8")
    if sys.platform == "win32":
        exe = tmp_path / f"{name}.cmd"; exe.write_text(f'@"{sys.executable}" "{tmp_path / name}.py" %*\n', encoding="utf-8")
    else:
        exe = tmp_path / name; exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{tmp_path / name}.py" "$@"\n', encoding="utf-8"); exe.chmod(0o755)
    return exe


def test_the_extension_stops_a_hung_engine_and_its_children(extension_call, tmp_path):
    (tmp_path / "hung_engine.py").write_text(SLEEPER, encoding="utf-8"); pids = tmp_path / "pids.txt"
    r = extension_call(SAMPLE, XREAD_CLI=str(tmp_path / "hung_engine.py"), XREAD_TIMEOUT="3", FAKE_PIDS=str(pids), timeout=120)
    assert r["ms"] < 20000, f"the extension waited {r['ms']} ms for a hung engine"
    assert r.get("thrown") is None and r["isError"] and len(r["texts"]) == 1 and "\n" not in r["texts"][0]
    assert "stopped after 3 s" in r["texts"][0] and "tell the user" in r["texts"][0], r["texts"][0]
    assert gone([int(p) for p in pids.read_text().split()]) == [], "the engine or the program it started is still running"


def test_a_hung_converter_is_stopped_with_its_children(engine_cli, tmp_path):
    soffice = fake_program(tmp_path, "fake_soffice"); pids = tmp_path / "pids.txt"
    doc = tmp_path / "levies.ppt"; doc.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 4096)  # an old PowerPoint file by its first bytes: it goes to the converter
    t0 = time.time()
    r = engine_cli(doc, XREAD_RENDERER="libreoffice", XREAD_SOFFICE=str(soffice), XREAD_RENDER_TIMEOUT="3", FAKE_PIDS=str(pids))
    assert time.time() - t0 < 20
    error = r["error"]
    assert error.startswith("levies.ppt") and "took longer than 3 s" in error and "save it as .pptx or PDF" in error, error
    assert str(tmp_path) not in error and "fake_soffice" not in error, f"local path in: {error}"
    assert gone([int(p) for p in pids.read_text().split()]) == [], "the converter or the program it started is still running"


def test_the_helper_that_stops_office_opens_no_window(engine, monkeypatch):
    """The helper started after an Office conversion gets a console without a window (CREATE_NO_WINDOW), not no console at all
    (DETACHED_PROCESS): without one, the interpreter that a virtual environment's python.exe starts is given a terminal window."""
    if sys.platform != "win32": pytest.skip("Windows only")
    seen = []
    monkeypatch.setattr(engine, "start_outside", lambda args: False)  # the helper as this process's child: the way left when Windows' management service does not start it
    monkeypatch.setattr(engine.subprocess, "Popen", lambda args, **kw: seen.append(kw.get("creationflags", 0)))
    engine.stop_office_later({"app": "excel", "pids": {"1": 1}, "exact": True})
    assert seen and seen[0] & 0x08000000 and not seen[0] & 0x00000008, [hex(f) for f in seen]

