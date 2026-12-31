"""The MCP server and pi's extension keep one engine process for the session (the engine's command serve), so a call does not wait for
Python's start. What must stay as with one process a call: the same text, no file held open, a hung engine stopped with its children, a
crash that costs one call at most, nothing left when the server ends."""
import sys

from conftest import plugin, server_read, start_server, write_pdf
from test_timeouts import gone

FAKE = """import json, os, subprocess, sys, time
if sys.argv[1] != "serve": print(json.dumps({"text": f"one-off {os.getpid()}"})); sys.exit()
for line in sys.stdin:
    path = json.loads(line)["path"]
    if path.endswith("crash.pdf"): os._exit(3)
    if path.endswith("hang.pdf"):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(40)"])
        open(os.environ["FAKE_PIDS"], "w").write(f"{os.getpid()} {child.pid}"); time.sleep(40)
    print(json.dumps({"text": f"kept {os.getpid()}"}), flush=True)
"""  # stands for the engine: says which process answered


def fake_server(tmp_path, **env):
    import xread_adapter as a
    (tmp_path / "fake_engine.py").write_text(FAKE, encoding="utf-8")
    p = a.write_plugin(tmp_path / "plugin", harness="claude", python=sys.executable, engine=tmp_path / "fake_engine.py")
    return start_server(p, tmp_path, FAKE_PIDS=str(tmp_path / "pids.txt"), **env)


def ask(srv, name):
    r = server_read(srv, 1, path=name); kind, _, pid = r["content"][0]["text"].partition(" "); return r["isError"], kind, pid


def test_one_engine_answers_every_call_and_a_crash_or_a_hang_costs_one(tmp_path):
    srv = fake_server(tmp_path, XREAD_TIMEOUT="3")
    try:
        first = ask(srv, "a.pdf"); assert first[:2] == (False, "kept") and ask(srv, "b.pdf") == first
        assert ask(srv, "crash.pdf")[:2] == (False, "one-off")  # the engine ended on this file: a process of its own tries it once more
        second = ask(srv, "a.pdf"); assert second[1] == "kept" and second[2] != first[2]
        r = server_read(srv, 2, path="hang.pdf"); assert r["isError"] and "could not be read" in r["content"][0]["text"], r
        assert gone([int(x) for x in (tmp_path / "pids.txt").read_text().split()]) == [], "the hung engine or the program it started is still running"
        third = ask(srv, "a.pdf"); assert third[1] == "kept"
    finally: srv.stdin.close(); srv.wait(30)
    assert gone([int(third[2])]) == [], "the engine outlived its server"


def test_the_engine_stops_when_idle_and_comes_back(tmp_path):
    srv = fake_server(tmp_path, XREAD_ENGINE_IDLE="1")
    try:
        first = ask(srv, "a.pdf"); assert first[1] == "kept" and gone([int(first[2])]) == [], "still running after its idle time"
        assert ask(srv, "a.pdf")[1] == "kept"
    finally: srv.stdin.close(); srv.wait(30)
    srv = fake_server(tmp_path, XREAD_ENGINE_IDLE="0")
    try: assert ask(srv, "a.pdf")[1] == "one-off"
    finally: srv.stdin.close(); srv.wait(30)


def test_a_kept_engine_gives_the_same_text_and_holds_no_file_open(engine_cli, tmp_path):
    from openpyxl import Workbook
    docs = [write_pdf(tmp_path / "text.pdf", [[{"text": f"Page {k}", "at": (20, 200)}] for k in range(4)]),
            write_pdf(tmp_path / "scan.pdf", [[{"picture": (0, 0, 400, 300)}] for _ in range(12)]), tmp_path / "book.xlsx", tmp_path / "page.html"]
    wb = Workbook(); wb.active.append(["Depot", 41]); wb.save(docs[2]); wb.close(); docs[3].write_text("<html><body><h1>Depots</h1></body></html>")
    srv = start_server(plugin(tmp_path), tmp_path)
    try:
        for d in docs:
            r = server_read(srv, 2, path=str(d)); assert r["isError"] is False, r
            one = engine_cli(d, XREAD_RESULT_UNITS="100000", XREAD_MAX_PAGES_PER_READ="15")
            assert r["content"][0]["text"] == one["text"] and len(r["content"]) == 1 + len(one["images"])
            d.unlink()  # Windows refuses while a process has the file open
    finally: srv.stdin.close(); srv.wait(30)


def test_pi_keeps_one_engine_for_the_session(extension_call, tmp_path):
    (tmp_path / "fake_engine.py").write_text(FAKE, encoding="utf-8")
    files = [write_pdf(tmp_path / f"{n}.pdf", [[]]) for n in ("a", "b", "crash", "c", "hang", "d")]
    r = extension_call(files[0], session=files[1:], XREAD_CLI=str(tmp_path / "fake_engine.py"), XREAD_TIMEOUT="3", FAKE_PIDS=str(tmp_path / "pids.txt"), timeout=60)
    a, b, crash, c, hang, d = [x["text"].split() for x in r]
    assert a[0] == "kept" and a == b, r
    assert crash[0] == "one-off" and c[0] == "kept" and c != a, r  # the engine ended on that file: a process of its own tries it once more
    assert r[4]["isError"] and "stopped after 3 s" in r[4]["text"], r
    assert gone([int(x) for x in (tmp_path / "pids.txt").read_text().split()]) == [], "the hung engine or the program it started is still running"
    assert d[0] == "kept" and gone([int(d[1])]) == [], "the engine outlived the session"
    assert extension_call(files[0], session=files[1:2], XREAD_CLI=str(tmp_path / "fake_engine.py"), XREAD_ENGINE_IDLE="0")[0]["text"].startswith("one-off")


def test_pi_gives_the_same_with_a_kept_engine(extension_call, engine_cli, tmp_path):
    docs = [write_pdf(tmp_path / "text.pdf", [[{"text": f"Page {k}", "at": (20, 200)}] for k in range(4)]),
            write_pdf(tmp_path / "scan.pdf", [[{"picture": (0, 0, 400, 300)}] for _ in range(12)])]
    for d, r in zip(docs, extension_call(docs[0], session=docs[1:])):
        one = engine_cli(d); assert (r["isError"], r["text"], r["images"]) == (False, one["text"], len(one["images"])), r
