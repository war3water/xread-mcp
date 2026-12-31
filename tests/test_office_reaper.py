"""An Office program that xread started for a conversion is stopped OFFICE_GRACE seconds after it, by a helper process. A harness may put
its tools into a Windows job object that ends with the tool call; the helper is therefore created by Windows' management service
(Win32_Process.Create), outside the job, or as a child process on a machine where that fails."""
import json
import os
import subprocess
import sys

import pytest

from conftest import ENGINE
from test_formats import pptx
from test_timeouts import gone

HARNESS = r'''"""Stands for a harness: puts itself into a job object (kill on close, no breakaway), runs the engine, ends at once."""
import ctypes, subprocess, sys
from ctypes import wintypes
k = ctypes.windll.kernel32
k.CreateJobObjectW.restype = wintypes.HANDLE; k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]; k.GetCurrentProcess.restype = wintypes.HANDLE
class BASIC(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD), ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]
class IO(ctypes.Structure): _fields_ = [(n, ctypes.c_uint64) for n in "abcdef"]
class EXT(ctypes.Structure):
    _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]
job = k.CreateJobObjectW(None, None); info = EXT(); info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE; leaving the job is not allowed
assert k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)) and k.AssignProcessToJobObject(job, k.GetCurrentProcess()), ctypes.GetLastError()
r = subprocess.run(sys.argv[2:], capture_output=True, text=True, encoding="utf-8", creationflags=0x08000000)
open(sys.argv[1], "w", encoding="utf-8").write(r.stdout or r.stderr)
# the harness ends here: its job handle closes, and Windows ends every process that is still in the job
'''


def powerpoint_pids():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq POWERPNT.EXE", "/FO", "CSV", "/NH"], capture_output=True, text=True, creationflags=0x08000000).stdout
    return {int(l.split('","')[1]) for l in out.splitlines() if l.startswith('"')}


def test_office_is_stopped_when_the_harness_ends_its_job_with_the_tool_call(engine, tmp_path):
    if sys.platform != "win32" or engine.detect_renderer() != "office": pytest.skip("needs Windows and Microsoft Office")
    if powerpoint_pids(): pytest.skip("a PowerPoint is already running: xread never stops one it did not start")
    harness = tmp_path / "harness.py"; harness.write_text(HARNESS, encoding="utf-8"); answer = tmp_path / "answer.json"
    deck = pptx(tmp_path / "budget.pptx")
    subprocess.run([sys.executable, str(harness), str(answer), sys.executable, str(ENGINE), "readjson", str(deck), "--pages=s1"], timeout=300, creationflags=0x08000000,
                   env={**os.environ, "XREAD_CACHE": str(tmp_path / "cache"), "XREAD_OFFICE_GRACE": "2"})
    r = json.loads(answer.read_text(encoding="utf-8"))
    assert len(r.get("images", [])) == 1, f"expected the slide's picture, which PowerPoint's export makes: {str(r)[:300]}"
    left = gone(sorted(powerpoint_pids()), within=25)
    for pid in left: subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, creationflags=0x08000000)  # the test's own instance: not left behind when it fails
    assert left == [], "the PowerPoint that xread started is still running after the harness ended"
