"""xread for Claude Code, Codex and Grok Build: one Claude-style plugin folder per harness, written by write_plugin and installed by install.py; and the
package that install.py gives pi (write_pi_package), which is the extension pi-extension/xread.ts as it is.

  mcp      lib/xread_mcp.py, an MCP server with one tool, read(path, pages, text, picture, region), that returns xread's text and the page
           images in one result, as pi's read tool does. Declared in the plugin's .mcp.json.
  profiles engine settings per harness, baked into the server (MCP_PROFILES): what one tool result may hold in that harness.
  router   Claude Code: hooks/register.ts (ROUTER), a hooks module. Claude Code's own Read of a PDF, a spreadsheet or an EPUB is
           answered by xread's server; the original Read runs for every other file, and once for a PDF when the failure is xread's
           own. Codex and Grok Build get none: Codex has no read tool, and Grok Build cannot send
           a read_file call to another tool.
"""
import json, shutil
from pathlib import Path

HARNESSES = ("claude", "codex", "grok")  # with a plugin; pi gets a package of its own kind
EXTENSION = Path(__file__).resolve().parent.parent / "pi-extension" / "xread.ts"


# Claude Code's MCP profile: Claude Code cuts a tool result over MAX_MCP_OUTPUT_TOKENS (25,000 by default), and with page
# images it drops the images past the limit. The engine therefore counts as Claude Code does (1 unit per text character,
# 6,400 per image) and returns only the pages that fit, naming the rest; up to 15 pages, as 15 images
# are the most 100,000 units can hold.
MCP_PROFILE = {"XREAD_MAX_PAGES_PER_READ": "15", "XREAD_RESULT_UNITS": "100000"}
# Codex (0.174, codex-rs/utils/output-truncation/src/lib.rs:290-345) keeps every image of an MCP result and cuts its text to
# the model's tool-output budget, 10,000 tokens x 1.2 at 4 bytes a token = 48,000 bytes, in the middle: 40 KB of text a read.
# Grok Build 1.0.106 cuts an MCP result's text past 20,000 bytes by default ([mcp] max_output_bytes, GROK_MAX_MCP_OUTPUT_BYTES;
# docs user-guide/07-mcp-servers.md), and passes at most 5 large images of one tool result on to the model, replacing the rest
# with "[additional image omitted]" (small images all pass).
MCP_PROFILES = {"claude": MCP_PROFILE, "codex": {"XREAD_MAX_BYTES": str(40 * 1024)},
                "grok": {"XREAD_MAX_BYTES": str(16 * 1024), "XREAD_MAX_PAGES_PER_READ": "5"}}
# .mcp.json keys per harness. Claude Code: loaded at start. Codex: calls approved, which exec
# mode needs (codex-rs/config/src/mcp_types.rs:289), and longer timeouts. Grok Build: none, its defaults
# (30 s to start, 6,000 s a call; docs user-guide/07-mcp-servers.md) are enough; a user approves the tool on first use.
# Codex starts a server with a few variables of its own choice and those named in env_vars: without the list no setting reached
# xread there (codex-cli 0.179.0).
SETTINGS = ("XREAD_CACHE", "XREAD_CACHE_DAYS", "XREAD_RENDERER", "XREAD_SOFFICE", "XREAD_TIMEOUT", "XREAD_RENDER_TIMEOUT", "XREAD_PAGE_FORMAT", "XREAD_CONTACT_SHEETS",
            "XREAD_ENGINE_IDLE", "XREAD_WORKERS", "XREAD_TRACE")  # those that README.md offers a user
MCP_SERVER_KEYS = {"claude": {"alwaysLoad": True},
                   "codex": {"default_tools_approval_mode": "approve", "startup_timeout_sec": 60, "tool_timeout_sec": 600, "env_vars": list(SETTINGS)}}


def mcp_text(per_read=int(MCP_PROFILE["XREAD_MAX_PAGES_PER_READ"]), dense=True, kb=50):
    """xread as an MCP tool, in the words that pi has as well (engine/tool_text.json), with the profile's limits. Returns (description, instructions, input schema)."""
    words = json.loads((EXTENSION.parent.parent / "engine" / "tool_text.json").read_text(encoding="utf-8"))
    most = "20 pages" + (f", {per_read} of them with a picture each," if per_read < 20 else "") + (" fewer when they are dense," if dense else "")
    fill = lambda s: s.replace("{pages}", most.rstrip(",")).replace("{kb}", str(kb)).replace("{tool}", "xread's read tool")
    form = {"text": ["full", "index", "file", "none"], "picture": ["page", "small", "overview", "none"]}
    return ("Reads documents: " + fill(words["description"]) + " Plain text files and images: use Read.", "\n".join("- " + fill(g) for g in words["guidelines"]),
            {"type": "object", "properties": {k: {"type": "string", **({"enum": form[k]} if k in form else {}), "description": fill(v)} for k, v in words["parameters"].items()}, "required": ["path"]})


MCP_SERVER = r'''"""xread as an MCP server (stdio, newline-delimited JSON-RPC; xread_adapter.py): one tool, read(path, pages, text, picture, region),
that returns xread's text and the page images in one result, as pi's read tool does. In Claude Code the plugin's router
(hooks/register.ts) asks it as well, for a call of Claude Code's own Read (routed)."""
import base64, json, os, re, subprocess, sys, threading
from pathlib import Path
PY, ENGINE, HARNESS, VERSION, PROFILE = %r, %r, %r, %r, %r
DESCRIPTION, INSTRUCTIONS, SCHEMA = %r, %r, %r
MIME = {".webp": "image/webp", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif"}
TIMEOUT = float(os.environ.get("XREAD_TIMEOUT") or 180)
IDLE = float(os.environ.get("XREAD_ENGINE_IDLE") or 600)  # seconds without a call after which the kept engine is stopped; 0: none is kept
NO_WINDOW = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW: no terminal window when the harness has no console

ROUTED_BYTES = 48000  # of text in an answer to Read: from a hook Claude Code takes 50,000 characters beside images, and drops the images of a longer one
FAILED = {}  # PDFs on which xread itself failed, as they were then: their next Read goes to the original without another try here

def stamp(path):
    try: s = os.stat(path); return s.st_mtime_ns, s.st_size
    except OSError: return None

def kind(path):
    """"pdf"; "binary": a spreadsheet, or another ZIP or OLE2 file; "" for the rest, by the first bytes."""
    try:
        with open(path, "rb") as f: h = f.read(8)
    except OSError: return ""
    return "pdf" if h[:5] == b"\x25PDF-" else "binary" if h[:4] == b"PK\x03\x04" or h == bytes.fromhex("d0cf11e0a1b11ae1") else ""

def is_document(path):
    """A document whose Read xread answers, by its content: a PDF, a spreadsheet (a ZIP holding xl/ parts or an OpenDocument spreadsheet;
    the old Excel format, an OLE2 file named .xls or .xlt) or an EPUB. Word files and presentations stay with the harness's own
    means, as do text (HTML included: Edit needs a Read first), images, archives and anything unknown."""
    k = kind(path)
    if k != "binary": return k == "pdf"
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if "[Content_Types].xml" in names: return any(n.startswith("xl/") for n in names)
            return "mimetype" in names and z.read("mimetype")[:80].startswith((b"application/vnd.oasis.opendocument.spreadsheet", b"application/epub+zip"))
    except Exception: return path.lower().endswith((".xls", ".xlt", ".xlsx", ".xlsm", ".xlsb", ".ods"))  # the old format; a damaged or locked one

def hint(path, failed):
    """After a failure: whether the harness's own read tool is worth a try. On a damaged or locked PDF Claude Code's Read says "PDF
    file read" and gives nothing; a ZIP or OLE2 file it refuses."""
    k = kind(path); tool = "Read" if HARNESS == "claude" else "read_file"
    if HARNESS == "codex" or failed == "request" or not k or HARNESS == "grok" and path.lower().endswith(".pptx"): return ""
    if failed in ("reader", "page"): return f" {tool} can open this file." if k == "pdf" else f" {tool} cannot open this kind of file; use a script."
    return "" if k == "pdf" and HARNESS == "grok" else f" {tool} cannot open it either."

def routed(path, args):
    """The answer to Claude Code's own Read of this file, for the router: xread's content; or "xread-route:original", the original Read
    is to run (not a document of xread's, or xread itself failed on a PDF, now or before); or "xread-route:refuse" and xread's line,
    when the original Read could do no better."""
    if not is_document(path) or FAILED.get(path) == stamp(path) is not None: return [text("xread-route:original")]
    content, err = read(args)
    if not err: return content
    return [text("xread-route:original" if FAILED.get(path) == stamp(path) is not None else "xread-route:refuse\n" + content[0]["text"])]

def text(t): return {"type": "text", "text": t}

def engine_env():
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONHOME", "PYTHONPATH")}  # another Python's: ours would load the wrong library
    for k, v in PROFILE.items(): env.setdefault(k, v)  # a setting already in the environment wins
    return env

class Kept:
    """The engine process kept for the session (its command serve): a call then does not wait for Python's start and
    the imports. Started with the server, stopped after IDLE seconds without a call; the next call starts one again."""
    def __init__(self): self.p = None; self.lock = threading.Lock(); self.timer = None
    def start(self):
        self.p = subprocess.Popen([PY, ENGINE, "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                  env=engine_env(), creationflags=NO_WINDOW, start_new_session=os.name != "nt"); self.wait_idle()
    def wait_idle(self):
        if self.timer: self.timer.cancel()
        self.timer = threading.Timer(IDLE, self.stop); self.timer.daemon = True; self.timer.start()
    def kill(self):
        """The engine and all it started: its workers, a converter."""
        if os.name == "nt": subprocess.run([os.path.join(os.environ.get("SystemRoot", "C:/Windows"), "System32", "taskkill.exe"), "/F", "/T", "/PID", str(self.p.pid)], capture_output=True, creationflags=NO_WINDOW)
        else:
            try: os.killpg(self.p.pid, 9)
            except OSError: pass
        self.p.wait()
    def stop(self):
        with self.lock:
            if self.timer: self.timer.cancel()
            if self.p is None or self.p.poll() is not None: return
            try: self.p.stdin.close(); self.p.wait(5)  # its input closed: it ends by itself, with its workers
            except (OSError, subprocess.TimeoutExpired): self.kill()
    def ask(self, request):
        """Its answer line; "" when it took longer than TIMEOUT and was stopped; None when there is none (it ended, or could not start)."""
        with self.lock:
            try:
                if self.p is None or self.p.poll() is not None: self.start()
                self.timer.cancel(); p, got = self.p, []
                p.stdin.write(json.dumps(request) + "\n"); p.stdin.flush()
                t = threading.Thread(target=lambda: got.append(p.stdout.readline()), daemon=True); t.start(); t.join(TIMEOUT)
                if t.is_alive(): self.kill(); return ""
                return got[0] if got and got[0] else None
            except (OSError, ValueError): return None
            finally: self.wait_idle()
KEPT = Kept()

def place(path):
    """The absolute path, with the spellings a shell knows: ~ is the home folder and, on Windows, /d/x (Git Bash) and /mnt/d/x (WSL) are D:/x."""
    if path[:2] in ("~", "~/", "~" + os.sep): path = os.path.expanduser(path)
    elif os.name == "nt" and (m := re.fullmatch(r"/(?:mnt/|cygdrive/)?([A-Za-z])(/.*)?", path)): path = f"{m[1]}:{m[2] or '/'}"
    return os.path.abspath(path)

def read(args):
    env = engine_env(); routing = args.get("via") == "Read"
    if routing: env["XREAD_MAX_BYTES"] = str(ROUTED_BYTES)
    path = str(args.get("path") or "").strip()
    if not path: return [text("read needs a path.")], True
    full = place(path)
    opts = {k: str(args[k]) for k in ("pages", "region", "picture", "text") if args.get(k)} | {"shown": path}
    out = KEPT.ask({"path": full} | opts | ({"max_bytes": ROUTED_BYTES} if routing else {})) if IDLE else None
    if out is None:  # no kept engine, or this file ended it: one process for this call
        try: out = subprocess.run([PY, ENGINE, "readjson", full, *(f"--{k}={v}" for k, v in opts.items())], capture_output=True, text=True, encoding="utf-8",
                                  env=env, timeout=TIMEOUT, creationflags=NO_WINDOW).stdout
        except subprocess.TimeoutExpired: out = ""
    try: j = json.loads(out.strip().splitlines()[-1])
    except Exception:
        j = {"failed": "reader", "error": f"{os.path.basename(path)} could not be read because the xread engine stopped with an error. Do not retry; read the file another way or tell the user."}
    if "error" in j:
        file, failed = j.get("file") or full, j.get("failed")  # file: the one document of a folder
        if failed in ("reader", "page") and kind(file) == "pdf": FAILED[file] = stamp(file)
        return [text(j["error"] + ("" if j.get("scope") == "harness" or routing and failed == "file" else hint(file, failed)))], True  # scope: a kind of file left to the harness; its line says how it is read
    content = [text(j["text"])]
    for p in j.get("images") or []:
        try: content.append({"type": "image", "data": base64.b64encode(Path(p).read_bytes()).decode("ascii"), "mimeType": MIME.get(Path(p).suffix.lower(), "image/png")})
        except OSError: content.append(text(f"[image {len(content)}: {Path(p).as_posix()} could not be attached]"))
    return content, False

def reply(i, result=None, error=None):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": i, **({"error": error} if error else {"result": result})}) + "\n"); sys.stdout.flush()


def main():
    sys.stdin.reconfigure(encoding="utf-8"); sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    try:
        if IDLE: KEPT.start()  # now, so that it is ready at the first call
    except OSError: pass  # each read then says that the engine could not be started
    for line in sys.stdin:
        try: m = json.loads(line)
        except Exception: continue
        if not isinstance(m, dict) or m.get("id") is None: continue  # notifications need no reply
        i, method, p = m["id"], m.get("method"), m.get("params") or {}
        if method == "initialize":
            reply(i, {"protocolVersion": p.get("protocolVersion") or "2025-06-18", "capabilities": {"tools": {}},
                      "serverInfo": {"name": "xread", "version": VERSION}, "instructions": INSTRUCTIONS})
        elif method == "ping": reply(i, {})
        elif method == "tools/list": reply(i, {"tools": [{"name": "read", "description": DESCRIPTION, "inputSchema": SCHEMA}]})
        elif method == "tools/call" and p.get("name") == "read":
            args = p.get("arguments") or {}
            try: content, err = (routed(place(args["path"]), args), False) if args.get("via") == "Read" else read(args)
            except Exception as e: content, err = [text(f"xread failed: {e}")], True
            reply(i, {"content": content, "isError": err})
        elif method == "tools/call": reply(i, error={"code": -32602, "message": f"unknown tool: {p.get('name')}"})
        else: reply(i, error={"code": -32601, "message": f"method not found: {method}"})
    KEPT.stop()

if __name__ == "__main__":
    main()
'''

ROUTER = r'''// xread's router (written by adapters/xread_adapter.py): Claude Code's own Read of a PDF, a spreadsheet or an EPUB is answered by xread's
// MCP server, which decides by the file and by the kind of failure (routed in lib/xread_mcp.py). Whatever goes wrong here, and every
// other file, is next(e): the original Read, as if xread were not installed. No time limit of its own: the server's holds.
import type { Register } from 'claude-code'

type Answer = { refuse?: string; content?: any[] } | undefined // undefined: the original Read

const KINDS: Record<string, string> = { JVBE: 'pdf', UEsD: 'binary', '0M8R': 'binary' } // the first three bytes in base64: %PD, PK\x03, OLE2
const kind = async ($: any, path: string) => {
	try { return KINDS[(await $.fs.read(path, { as: 'bytes', length: 3 })).base64] } catch { return undefined }
}

const ask = async ($: any, e: any): Promise<Answer> => {
	try {
		const xread = await $.mcp.connect('xread')
		if (!xread.isConnected) return undefined
		const r = await $.mcp.call(xread.server, 'read', { path: e.file_path, via: 'Read', ...(e.pages ? { pages: e.pages } : {}) })
		const first = r.content?.[0]?.text
		if (r.isError || typeof first !== 'string' || first === 'xread-route:original') return undefined
		if (first.startsWith('xread-route:refuse')) return { refuse: first.slice(first.indexOf('\n') + 1) }
		return { content: r.content.map((c: any) => c.type !== 'image' ? { type: 'text', text: c.text }
			: { type: 'image', source: c.source ?? { type: 'base64', media_type: c.mimeType, data: c.data } }) }
	} catch { return undefined }
}

const result = (path: string, content: any[]) => {
	const text = content.filter(c => c.type === 'text').map(c => c.text).join('\n'), lines = text.split('\n').length
	return { type: 'text', file: { filePath: path, content: text, numLines: lines, startLine: 1, totalLines: lines } } as any
}

export const register: Register = on => {
	on('tool.run', { tool: 'Read' }, async ($: any, e: any, next: any) => {
		if (await kind($, e.file_path) !== 'pdf') return next(e)
		const a = await ask($, e)
		return !a ? next(e) : a.content ? { result: result(e.file_path, a.content), content: a.content } : { deny: a.refuse }
	})
	// Read refuses a spreadsheet before tool.run; xread's answer for one is text alone, which tool.call can carry. It comes before
	// Claude Code's permission check, so that is asked for here.
	on('tool.call', { tool: 'Read' }, async ($: any, e: any, next: any) => {
		if (await kind($, e.file_path) !== 'binary') return next(e)
		const { tool, tool_use_id, agentId, consent, ...input } = e
		if ((await $.tool.check({ tool: 'Read', input })).decision !== 'allow') return next(e)
		const a = await ask($, { file_path: e.file_path })
		return !a ? next(e) : a.content ? { result: result(e.file_path, a.content) } : { deny: a.refuse }
	})
}
'''


def write_mcp_server(path, python, engine, harness="claude", version="0.1.0"):
    """lib/xread_mcp.py: the MCP server (MCP_SERVER) with the Python, engine and texts baked in."""
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    profile = MCP_PROFILES.get(harness, MCP_PROFILE)
    per_read = int(profile.get("XREAD_MAX_PAGES_PER_READ", 20))
    text = mcp_text(per_read, dense="XREAD_RESULT_UNITS" in profile, kb=int(profile.get("XREAD_MAX_BYTES", 51200)) // 1024)
    path.write_text(MCP_SERVER % (str(python), str(engine), harness, version, profile, *text), encoding="utf-8")
    return path


def write_plugin(dst, harness, python, engine, version="0.1.0", mcp_json=True):
    """The plugin folder for one harness: .claude-plugin/plugin.json, lib/xread_mcp.py (the MCP server), .mcp.json that
    declares it (unless mcp_json=False, when the caller declares the server itself) and, for Claude Code, hooks/hooks.json with
    the router hooks/register.ts. python: the Python that runs the engine and the server; engine: the engine file. -E in .mcp.json:
    a harness that was started from a Python program passes on its PYTHONHOME, with which ours would not start."""
    assert harness in HARNESSES, harness
    dst = Path(dst); python = str(python); engine = str(engine)
    if (dst / "hooks").exists(): shutil.rmtree(dst / "hooks")  # an earlier version's
    (dst / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (dst / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "xread", "version": version,
        "description": "xread: documents (PDF, Office, EPUB) as tagged text plus page images"}, indent=1), encoding="utf-8")
    server = write_mcp_server(dst / "lib" / "xread_mcp.py", python, engine, harness, version)
    if mcp_json: (dst / ".mcp.json").write_text(json.dumps({"mcpServers": {"xread": {"command": python, "args": ["-E", str(server)], **MCP_SERVER_KEYS.get(harness, {})}}}, indent=1), encoding="utf-8")
    if harness == "claude":
        (dst / "hooks").mkdir(); (dst / "hooks" / "register.ts").write_text(ROUTER, encoding="utf-8")
        (dst / "hooks" / "hooks.json").write_text(json.dumps({"modules": ["./register.ts"]}), encoding="utf-8")
    return dst


def write_pi_package(dst, python, engine, version="0.1.0"):
    """The package folder for pi (its docs/packages.md): package.json, xread.ts (the extension) and xread.json, which tells the
    extension the Python and the engine to use."""
    dst = Path(dst); dst.mkdir(parents=True, exist_ok=True); shutil.copyfile(EXTENSION, dst / "xread.ts"); shutil.copyfile(EXTENSION.parent.parent / "engine" / "tool_text.json", dst / "tool_text.json")
    (dst / "package.json").write_text(json.dumps({"name": "xread", "version": version, "private": True, "type": "module",
        "description": "xread: documents as tagged text plus page images", "pi": {"extensions": ["./xread.ts"]},
        "peerDependencies": {"@earendil-works/pi-ai": "*", "@earendil-works/pi-coding-agent": "*", "@earendil-works/pi-tui": "*", "typebox": "*"}}, indent=1), encoding="utf-8")
    (dst / "xread.json").write_text(json.dumps({"python": str(python), "engine": str(engine)}, indent=1), encoding="utf-8")
    return dst
