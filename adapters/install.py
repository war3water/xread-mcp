"""Install xread in pi, Claude Code, Codex or Grok Build, or remove it again. The guide is README.md, "Install".

  python adapters/install.py --harness pi|claude|codex|grok --register     install, and tell the harness
  python adapters/install.py --harness pi|claude|codex|grok --uninstall    remove

What it does:
1. Copies the engine to <home>/engine/xread.py. <home> is %LOCALAPPDATA%\\xread on Windows, else ~/.local/share/xread
   (or $XDG_DATA_HOME/xread). It is not the page cache, ~/.cache/xread, which can be emptied at any time.
2. Makes a Python environment in <home>/venv with uv, or with this Python's venv and pip, and installs engine/requirements.txt.
3. Writes the plugin to <home>/plugins/<harness>/xread with the absolute paths of that Python and engine: a package for pi
   (xread_adapter.write_pi_package), an MCP server for the others (xread_adapter.write_plugin).
4. Reads a sample document through what it wrote, and says what came back.
5. Prints the harness's own commands that register the plugin; with --register it runs them. The PATH is not changed.

--uninstall runs the harness's own commands to remove the plugin, then removes <home>/plugins/<harness>, and all of <home> when
no other harness is left. <home> goes only when it holds the installer's marker file (.xread-home). The page cache is shared
by all harnesses and goes only with --purge-cache.
"""
import argparse, json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import xread_adapter as a

ENGINE = HERE.parent / "engine" / "xread.py"; REQUIREMENTS = ENGINE.with_name("requirements.txt"); SAMPLE = HERE.parent / "samples" / "digest-62-pages.pdf"
HARNESSES = ("pi", *a.HARNESSES); NAMES = {"pi": "pi", "claude": "Claude Code", "codex": "Codex", "grok": "Grok Build"}
MARKET = "xread-local"; MARKER = ".xread-home"; OLDEST = (3, 10)  # the Python that the engine's packages need
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
CODEX_STAYS = "Codex keeps a service running after its window is closed, and an xread that it has started: end it with  codex app-server daemon stop"


def default_home():
    if os.name == "nt": return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "xread"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "xread"


def call(cmd):
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)


def find_uv():
    """uv: the one that runs this script ("uv run" names itself in UV), the one on the PATH, or the one in the folder where uv's own
    installer puts it: the terminal in which it was installed does not have that folder on its PATH yet."""
    return os.environ.get("UV") or shutil.which("uv") or shutil.which("uv", path=str(Path.home() / ".local" / "bin"))


def make_venv(home):
    """<home>/venv with the engine's packages. Run again it only adds what is missing or has another version now. A file marks it as
    complete: one whose making failed or was cut off is made anew."""
    venv = home / "venv"; py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python"); done = venv / ".complete"; uv = find_uv()
    if not uv and not done.exists() and sys.version_info < OLDEST:
        raise SystemExit(f"xread needs Python 3.10 or newer; this is {sys.version.split()[0]}. Install uv (https://docs.astral.sh/uv/), which brings a Python along, or run this with a newer Python.")
    steps = []
    if not (done.exists() and py.exists()):
        print("Making xread's Python environment (this downloads some packages: half a minute to two minutes, without a sign of progress) ...", flush=True); shutil.rmtree(venv, ignore_errors=True)
        steps.append([uv, "venv", venv, "--python", ">=3.10", "--allow-existing"] if uv else [sys.executable, "-m", "venv", venv])
    steps.append([uv, "pip", "install", "-r", REQUIREMENTS, "--python", py] if uv else [py, "-m", "pip", "install", "-r", REQUIREMENTS])
    for c in steps:
        r = call(c)
        if r.returncode:
            # Each step fails for its own reason.
            helps = ("this step downloads packages. Check the network, or the proxy, and run the same line again." if uv or c is steps[-1] else
                     "on Debian and Ubuntu, sudo apt install python3-venv; anywhere, uv (https://docs.astral.sh/uv/), which needs no Python of the system. Then run the same line again.")
            raise SystemExit("This step failed:\n  " + subprocess.list2cmdline(map(str, c)) + "\n" + (r.stdout + r.stderr).strip()[-1500:] + "\n\nWhat helps: " + helps)
    done.write_text("", encoding="utf-8")
    return py


def register_commands(harness, market_dir, plugin_dir):
    if harness == "pi": return [["pi", "install", str(plugin_dir)]]
    if harness == "claude": return [["claude", "plugin", "marketplace", "add", str(market_dir)], ["claude", "plugin", "install", f"xread@{MARKET}"]]
    if harness == "codex": return [["codex", "plugin", "marketplace", "add", str(market_dir)], ["codex", "plugin", "add", f"xread@{MARKET}"]]
    return [["grok", "plugin", "install", str(plugin_dir), "--trust"]]


def uninstall_commands(harness, plugin_dir):
    if harness == "pi": return [["pi", "remove", str(plugin_dir)]]
    if harness == "claude": return [["claude", "plugin", "uninstall", f"xread@{MARKET}"], ["claude", "plugin", "marketplace", "remove", MARKET]]
    if harness == "codex": return [["codex", "plugin", "remove", f"xread@{MARKET}"], ["codex", "plugin", "marketplace", "remove", MARKET]]
    return [["grok", "plugin", "uninstall", "xread"]]


def harness_bin(name):
    """The harness's program: <NAME>_BIN if set, else the one on the PATH; None when there is none. (The tests pin a program that
    honours a throwaway configuration folder: a launcher on the PATH may not.)"""
    return os.environ.get(f"{name.upper()}_BIN") or shutil.which(name)


def run(cmds, check):
    """Run the harness's own commands and show what they say; check: stop at the first that fails."""
    for c in cmds:
        print("  " + subprocess.list2cmdline(c), flush=True)
        r = call([harness_bin(c[0]), *c[1:]]); said = (r.stdout + r.stderr).strip()
        print("    " + said.replace("\n", "\n    ")[:600])
        if check and r.returncode: raise SystemExit(f"{c[0]} did not accept this command (exit {r.returncode}). xread's files are in place; the harness does not know them yet.")


def try_read(harness, python, plugin_dir):
    """Read one page of a sample document through what was just written; stops with the reason when no text and page image come back."""
    if harness == "pi":
        engine = json.loads((plugin_dir / "xread.json").read_text(encoding="utf-8"))["engine"]
        cmd, send = [str(python), "-E", engine, "readjson", str(SAMPLE), "--pages=p40"], ""
    else:
        server = json.loads((plugin_dir / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["xread"]; cmd = [server["command"], *server["args"]]
        send = "".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": m, "params": p}) + "\n" for i, m, p in
                       ((1, "initialize", {}), (2, "tools/call", {"name": "read", "arguments": {"path": str(SAMPLE), "pages": "p40"}})))
    cache = tempfile.mkdtemp(prefix="xread_check_")
    try:
        r = subprocess.run(cmd, input=send, capture_output=True, text=True, encoding="utf-8", errors="replace", env={**os.environ, "XREAD_CACHE": cache}, timeout=120, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e: raise SystemExit(f"The check failed: xread did not read {SAMPLE.name}: {e}")
    finally: shutil.rmtree(cache, ignore_errors=True)
    try:
        j = json.loads(r.stdout.strip().splitlines()[-1])
        if harness == "pi": text, images = j.get("text") or j.get("error"), len(j.get("images") or [])
        else: got = j["result"]["content"]; text, images = got[0]["text"], sum(c["type"] == "image" for c in got)
    except Exception: text, images = r.stdout + r.stderr, 0
    if "</page>" not in text or images != 1: raise SystemExit(f"The check failed: xread did not read {SAMPLE.name}:\n{text.strip()[-600:]}")
    print(f"Checked: xread read page 40 of samples/{SAMPLE.name}, its text and its page image.")


def uninstall(harness, home, purge_cache=False):
    """Undo install: the harness's registration, then xread's own files. False when something could not be removed."""
    print(f"Removing xread from {NAMES[harness]}:"); removed, kept = [], []
    if harness_bin(harness): run(uninstall_commands(harness, home / "plugins" / harness / "xread"), check=False)  # not registered (only written) is fine
    else: print(f"  {harness} is not on the PATH, so its own list of plugins was not changed.")
    def rm(p):
        if not p.exists(): return
        errors = []
        note = lambda f, path, exc: errors.append(f"{path} ({(exc[1] if isinstance(exc, tuple) else exc).__class__.__name__})")
        shutil.rmtree(p, **({"onexc": note} if sys.version_info >= (3, 12) else {"onerror": note}))
        if p.exists(): kept.append((p, [e for e in errors if "DirectoryNotEmpty" not in e and "(OSError)" not in e][:3] or errors[:3]))
        else: removed.append(str(p))
    ours = (home / MARKER).exists(); cache = Path(os.environ.get("XREAD_CACHE") or Path.home() / ".cache" / "xread"); rm(home / "plugins" / harness)
    left = [NAMES[h] for h in HARNESSES if (home / "plugins" / h).exists() and h != harness]
    if ours and not left:
        rm(home)
        if home.exists(): (home / MARKER).write_text("made by adapters/install.py\n", encoding="utf-8")  # so that the next try finds it
        if purge_cache: rm(cache)
    print("Removed: " + ("; ".join(removed) or "nothing") + (f". Still installed for: {', '.join(left)}" if left else ""))
    if ours and not left and cache.exists(): print(f"Kept: the page cache {cache} (--purge-cache removes it too).")
    if harness == "codex" and ours: print(CODEX_STAYS)
    for p, why in kept: print(f"Could not remove all of {p}: {'; '.join(why)}. A program may still use it: close {NAMES[harness]}, then run this again.")
    return not kept


def main():
    ap = argparse.ArgumentParser(description="Install xread in pi, Claude Code, Codex or Grok Build, or remove it. The guide is README.md.")
    ap.add_argument("--harness", required=True, choices=HARNESSES)
    ap.add_argument("--register", action="store_true", help="also run the harness's own commands that install the plugin; without it they are only printed")
    ap.add_argument("--uninstall", action="store_true", help="remove xread from the harness, and its files when no other harness uses them")
    ap.add_argument("--purge-cache", action="store_true", help="with --uninstall: also remove the page cache")
    ap.add_argument("--python", default="", help="use this Python, which must have engine/requirements.txt installed, in place of making an environment")
    ap.add_argument("--home", default="", help=f"xread's folder (default: {default_home()})".replace("%", "%%"))
    o = ap.parse_args(); home = Path(o.home).resolve() if o.home else default_home()
    if o.uninstall: sys.exit(0 if uninstall(o.harness, home, o.purge_cache) else 1)
    if o.register and not harness_bin(o.harness): raise SystemExit(f"{NAMES[o.harness]}'s program, {o.harness}, is not on the PATH. Install it first, or leave out --register to have its commands printed.")
    (home / "engine").mkdir(parents=True, exist_ok=True); (home / MARKER).write_text("made by adapters/install.py\n", encoding="utf-8")
    engine = home / "engine" / "xread.py"; shutil.copyfile(ENGINE, engine); shutil.copyfile(ENGINE.with_name("tool_text.json"), engine.with_name("tool_text.json"))
    python = Path(o.python) if o.python else make_venv(home)
    market_dir = home / "plugins" / o.harness; plugin_dir = market_dir / "xread"; update = plugin_dir.exists()
    version = re.search(r'^VERSION = "([\d.]+)"', ENGINE.read_text(encoding="utf-8"), re.M)[1]  # the harness's list of plugins shows it
    if o.harness == "pi": a.write_pi_package(plugin_dir, python=python, engine=engine, version=version)
    else: a.write_plugin(plugin_dir, harness=o.harness, python=python, engine=engine, version=version)
    if o.harness in ("claude", "codex"):
        (market_dir / ".claude-plugin").mkdir(parents=True, exist_ok=True)
        (market_dir / ".claude-plugin" / "marketplace.json").write_text(json.dumps({"name": MARKET, "owner": {"name": "xread"},
            "plugins": [{"name": "xread", "source": "./xread", "description": "xread: documents as tagged text plus page images"}]}, indent=1), encoding="utf-8")
    print(f"xread {version} for {NAMES[o.harness]} is in {plugin_dir}")
    try_read(o.harness, python, plugin_dir)
    try: renderer = json.loads(call([python, engine, "info"]).stdout)["renderer"]
    except Exception: renderer = None
    print("Slides: " + ("drawn with Microsoft PowerPoint." if renderer == "office" else "drawn with LibreOffice." if renderer else
          "neither PowerPoint nor LibreOffice was found, so a presentation comes as text without slide images. Install LibreOffice to get them."))
    cmds = register_commands(o.harness, market_dir, plugin_dir)
    if o.register:
        print(f"Registering it in {NAMES[o.harness]}:")
        if o.harness == "grok" and "xread" in call([harness_bin("grok"), "plugin", "list"]).stdout: cmds = uninstall_commands("grok", plugin_dir) + cmds  # an update: Grok Build keeps a copy and does not install over it
        run(cmds, check=True)
        if update and o.harness == "codex": print(CODEX_STAYS)
        print(f"Done. Start a new {NAMES[o.harness]} session to use it.")
    else: print("To register it, run this again with --register, or run:\n  " + "\n  ".join(subprocess.list2cmdline(c) for c in cmds))


if __name__ == "__main__":
    main()
