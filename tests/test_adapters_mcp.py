"""xread as an MCP server for Claude Code, Codex and Grok Build (adapters/xread_adapter.py).
- One tool, read, returns xread's text and the page images in one result, as pi's read tool does.
- The tool's description, input schema and the server's instructions carry pi's read tool text for documents.
- Each harness gets the profile that keeps a result within what that harness passes on to the model.
- Only Claude Code gets a router for its own Read."""
import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from conftest import ENGINE, SAMPLE

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "adapters"))


def server(tmp_path):
    import xread_adapter as a
    return a.write_mcp_server(tmp_path / "xread_mcp.py", python=sys.executable, engine=ENGINE)


def talk(script, messages, tmp_path):
    """Send newline-delimited JSON-RPC messages to the server on stdin; return its replies by id."""
    r = subprocess.run([sys.executable, str(script)], input="".join(json.dumps(m) + "\n" for m in messages), capture_output=True, text=True,
                       encoding="utf-8", timeout=300, env={**os.environ, "XREAD_CACHE": str(tmp_path / "cache")})
    return {m["id"]: m for m in map(json.loads, r.stdout.splitlines())}


def call(i, **arguments):
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "read", "arguments": arguments}}


def test_mcp_server_returns_text_and_page_images_in_one_result(tmp_path):
    out = talk(server(tmp_path), [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}}},
                                  {"jsonrpc": "2.0", "method": "notifications/initialized"},
                                  {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                                  call(3, path=str(SAMPLE), pages="p3-p4")], tmp_path)
    init = out[1]["result"]
    assert init["protocolVersion"] == "2025-06-18" and "tools" in init["capabilities"] and "find:" in init["instructions"], init
    tools = out[2]["result"]["tools"]
    assert [t["name"] for t in tools] == ["read"] and tools[0]["inputSchema"]["required"] == ["path"], tools
    content = out[3]["result"]["content"]
    assert out[3]["result"]["isError"] is False and content[0]["type"] == "text" and '<page n="3"' in content[0]["text"], content[0]
    images = [c for c in content if c["type"] == "image"]
    assert len(images) == 2 and all(c["mimeType"] == "image/webp" and base64.b64decode(c["data"])[8:12] == b"WEBP" for c in images)


def test_mcp_profile_keeps_a_result_within_what_claude_code_delivers(tmp_path):
    """Claude Code cuts an MCP result over its token limit. The engine counts the result as Claude Code does (1 unit per text character,
    6,400 per image, 100,000 in all) and returns only the pages that fit, up to 15; it names the rest."""
    content = talk(server(tmp_path), [call(1, path=str(SAMPLE), pages="p1-p20", picture="page")], tmp_path)[1]["result"]["content"]
    text = content[0]["text"]; n = sum(c["type"] == "image" for c in content)
    assert 1 <= n <= 15 and len(text) + 6400 * n <= 100_000, (n, len(text))
    assert f'read="p1-p{n}"' in text and f'omitted="p{n + 1}-p20"' in text and f'pages="p{n + 1}-p20"' in text, text[:300]


def test_mcp_plugin_declares_the_server(tmp_path):
    import xread_adapter as a
    p = a.write_plugin(tmp_path / "plugin", harness="claude", python=sys.executable, engine=ENGINE)
    spec = json.loads((p / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["xread"]
    # -E: without it a PYTHONHOME that the harness inherited, as from a program run by uv on Windows, kept the server from starting
    assert spec["command"] == sys.executable and spec["args"] == ["-E", str(p / "lib" / "xread_mcp.py")] and not (p / "skills").exists(), spec
    # loaded at session start: without "alwaysLoad" Claude Code defers the tool, and the model calls it before it has the schema
    assert spec.get("alwaysLoad") is True, spec


def test_mcp_tool_text_is_pi_read_tool_text(extension_call):
    """pi and the MCP server take their words from one file, engine/tool_text.json: word for word the same, except
    the tool's name and the limits of each harness (15 pages with a picture each in Claude Code, fewer when they are dense)."""
    import xread_adapter as a
    pi = extension_call("--definition")["xread"]; description, instructions, schema = a.mcp_text(); props = schema["properties"]
    assert set(props) == {"path", "pages", "text", "picture", "region"} and props["text"]["enum"] == ["full", "index", "file", "none"] and props["picture"]["enum"] == ["page", "small", "overview", "none"]
    for name in ("pages", "text", "picture", "region"): assert props[name]["description"] == pi["parameters"]["properties"][name]["description"], name
    lines = [g[2:].replace("xread's read tool", "read") for g in instructions.split("\n")]
    assert lines == pi["promptGuidelines"][-len(lines):], lines
    limit = "at most 20 pages, 15 of them with a picture each, fewer when they are dense"
    assert limit in description and "at most 20 pages and" in a.mcp_text(20, dense=False)[0] and "5 of them with a picture each" in a.mcp_text(5, dense=False)[0]
    assert "{" not in description + instructions + "".join(p["description"] for p in props.values()), "a limit or name was not filled in"
    assert len(lines[0].replace("read", "xread's read tool", 1)) <= 248 and "first" in lines[0]  # Codex shows the first line only, cut at 250 characters
    assert "<not-covered>" in instructions and "Your other tools and scripts stay available" in instructions  # the hand-over


def test_codex_mcp_profile_keeps_text_within_codex_tool_output_budget(tmp_path):
    """Codex (codex-rs/utils/output-truncation/src/lib.rs:290-345, 0.174) keeps every image of an MCP result but cuts its
    text to the model's tool-output budget: 10,000 tokens for every model in models-manager/models.json, times 1.2, at 4
    bytes a token = 48,000 bytes, cut in the middle. So Codex's MCP server sends at most 40 KB of text a read (all 20 pages
    of images, as in pi); Claude Code's unit count (6,400 per image) does not apply there."""
    import xread_adapter as a
    from conftest import write_pdf
    pdf = write_pdf(tmp_path / "dense.pdf", [[{"text": ("Revenue line %d of a long filing, with amounts and notes. " % k) * 2, "at": (20, 760 - 18 * j)} for j in range(40)] for k in range(1, 21)], size=(612, 792))
    srv = a.write_mcp_server(tmp_path / "codex" / "xread_mcp.py", python=sys.executable, engine=ENGINE, harness="codex")
    content = talk(srv, [call(1, path=str(pdf), pages="p1-p20")], tmp_path)[1]["result"]["content"]
    text = content[0]["text"]
    assert len(text.encode("utf-8")) <= 41 * 1024 and "omitted=" in text, len(text)
    assert sum(c["type"] == "image" for c in content) >= 1
    assert "XREAD_RESULT_UNITS" not in srv.read_text(encoding="utf-8")


def test_only_claude_code_gets_a_router(tmp_path):
    """Claude Code: a hooks module that answers its own Read (test_read_router.py). Codex has no read tool, and Grok Build cannot send
    a read_file call to another tool: no hook there. An older install's hook, which refused Read, goes."""
    import xread_adapter as a
    for h in ("claude", "codex", "grok"):
        (tmp_path / h / "hooks").mkdir(parents=True); (tmp_path / h / "hooks" / "route_read.py").write_text("old"); (tmp_path / h / "hooks" / "hooks.json").write_text("{}")
    c, x, g = (a.write_plugin(tmp_path / h, harness=h, python=sys.executable, engine=ENGINE) for h in ("claude", "codex", "grok"))
    assert json.loads((c / "hooks" / "hooks.json").read_text(encoding="utf-8")) == {"modules": ["./register.ts"]} and sorted(f.name for f in (c / "hooks").iterdir()) == ["hooks.json", "register.ts"]
    assert not (x / "hooks").exists() and not (g / "hooks").exists() and (x / ".mcp.json").exists() and (g / ".mcp.json").exists()
