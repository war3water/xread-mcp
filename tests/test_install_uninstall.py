"""Install and clean uninstall per harness, with the harnesses' own CLIs, against throwaway config homes (CLAUDE_CONFIG_DIR, CODEX_HOME,
GROK_HOME, PI_CODING_AGENT_DIR) and a throwaway TEMP; the user's own configuration is never touched. After uninstall no xread entry is
left in the harness's config and the install home is gone."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import PI_RESOLVER, ROOT

LIST = {"pi": ["list"], "claude": ["plugin", "list"], "codex": ["plugin", "list"], "grok": ["plugin", "list"]}
GROK_NPM = Path(os.environ.get("APPDATA", "")) / "npm" / "grok.cmd"  # honours GROK_HOME (see test_harness_cli_can_be_pinned)


def program(harness, tmp_path):
    """The harness's program, or None: on Windows the npm package's grok, and pi from its source."""
    if harness == "grok" and os.name == "nt": return str(GROK_NPM) if GROK_NPM.exists() else None
    if harness == "pi" and not shutil.which("pi") and PI_RESOLVER.exists() and os.name == "nt":
        cmd = tmp_path / "pi.cmd"; cmd.write_text(f'@node --import "{PI_RESOLVER.as_uri()}" "{PI_RESOLVER.parents[1] / "cli.ts"}" %*\n', encoding="utf-8"); return str(cmd)
    return shutil.which(harness)


def env_for(tmp_path):
    e = {k: v for k, v in os.environ.items() if not k.startswith("XREAD_")}
    e.update(CLAUDE_CONFIG_DIR=str(tmp_path / "cc_home"), CODEX_HOME=str(tmp_path / "codex_home"), GROK_HOME=str(tmp_path / "grok_home"),
             PI_CODING_AGENT_DIR=str(tmp_path / "pi_home"), TEMP=str(tmp_path / "temp"), TMP=str(tmp_path / "temp"))
    e.update({f"{h.upper()}_BIN": p for h in LIST if (p := program(h, tmp_path))})
    for d in ("cc_home", "codex_home", "grok_home", "pi_home", "temp"): (tmp_path / d).mkdir(exist_ok=True)
    return e


def installer(tmp_path, env, *args):
    return subprocess.run([sys.executable, str(ROOT / "adapters" / "install.py"), "--home", str(tmp_path / "home"), "--python", sys.executable, *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=300)


def xread_in_config(tmp_path):
    """xread left in a harness's config. Claude Code's own bookkeeping is allowed: its uninstall marks the cached copy of the plugin
    with .orphaned_at for its own cleanup, and records the plugin under declinedPlugins in .claude.json; a reinstall works with both
    there. Grok Build's uninstall keeps the name in its config's [plugins] enabled list; no plugin of that name is left."""
    hits = []
    for d in ("cc_home", "codex_home", "grok_home", "pi_home"):
        for f in (tmp_path / d).rglob("*"):
            if not (f.is_file() and f.suffix in (".json", ".toml")): continue
            text = f.read_text(encoding="utf-8", errors="replace")
            if "xread" not in text: continue
            if any((q / ".orphaned_at").exists() for q in f.parents if re.fullmatch(r"[\d.]+", q.name)): continue
            if f.name == "config.toml" and d == "grok_home":  # Grok Build's uninstall keeps the name in [plugins] enabled
                import tomllib
                j = tomllib.loads(text); pl = j.get("plugins") or {}
                for k in ("enabled", "disabled"): pl[k] = [x for x in pl.get(k, []) if x != "xread"]
                if "xread" not in json.dumps(j): continue
            if f.name == ".claude.json":
                j = json.loads(text); j.pop("declinedPlugins", None)
                if "xread" not in json.dumps(j): continue
            hits.append(str(f))
    return hits


@pytest.mark.parametrize("harness", list(LIST))
def test_install_then_uninstall_leaves_nothing(tmp_path, harness):
    """README.md's three lines: install, the same line again (an update), uninstall. The installer reads a page through what it
    wrote before it registers it."""
    env = env_for(tmp_path); cli = env.get(f"{harness.upper()}_BIN")
    if not cli: pytest.skip(f"{harness} is not installed")
    listed = lambda: subprocess.run([cli, *LIST[harness]], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=120)
    for _ in range(2):
        r = installer(tmp_path, env, "--harness", harness, "--register")
        assert r.returncode == 0 and "Checked: xread read page 40" in r.stdout and "Done." in r.stdout, r.stdout + r.stderr
        out = listed(); assert "xread" in out.stdout + out.stderr, out.stdout + out.stderr
    if harness == "grok": assert (tmp_path / "grok_home" / "installed-plugins" / "registry.json").exists()  # in the throwaway home
    r = installer(tmp_path, env, "--harness", harness, "--uninstall")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (tmp_path / "home").exists(), r.stdout
    assert xread_in_config(tmp_path) == [], (xread_in_config(tmp_path), r.stdout)
    assert "xread" not in listed().stdout, listed().stdout


def test_uninstall_keeps_what_another_harness_still_uses(tmp_path):
    env = env_for(tmp_path)
    for h in ("claude", "pi"): assert installer(tmp_path, env, "--harness", h).returncode == 0
    r = installer(tmp_path, env, "--harness", "claude", "--uninstall"); home = tmp_path / "home"
    assert "Still installed for: pi" in r.stdout, r.stdout
    assert (home / "engine").exists() and (home / "plugins" / "pi").exists() and not (home / "plugins" / "claude").exists()


@pytest.mark.skipif(os.name != "nt", reason="only Windows keeps a file that is in use")
def test_uninstall_names_what_it_could_not_remove_and_can_run_again(tmp_path):
    """An uninstall that leaves files behind says so, and a second run finishes it."""
    env = env_for(tmp_path); assert installer(tmp_path, env, "--harness", "claude").returncode == 0
    engine = tmp_path / "home" / "engine" / "xread.py"
    with open(engine, "rb"): r = installer(tmp_path, env, "--harness", "claude", "--uninstall")
    assert r.returncode == 1 and "Could not remove" in r.stdout and str(engine) in r.stdout, r.stdout + r.stderr
    assert installer(tmp_path, env, "--harness", "claude", "--uninstall").returncode == 0 and not engine.parent.parent.exists()


def test_a_folder_the_installer_did_not_make_is_never_removed(tmp_path):
    env = env_for(tmp_path); (tmp_path / "home").mkdir(); (tmp_path / "home" / "mine.txt").write_text("user file")
    r = installer(tmp_path, env, "--harness", "claude", "--uninstall")
    assert r.returncode == 0 and (tmp_path / "home" / "mine.txt").exists(), r.stdout


def test_harness_cli_can_be_pinned(monkeypatch):
    """<NAME>_BIN pins a harness's CLI: a launcher on the PATH may ignore GROK_HOME. Without it the installer uses the PATH lookup, as
    the user's shell does."""
    import install
    monkeypatch.setenv("GROK_BIN", r"C:\x\grok.cmd")
    assert install.harness_bin("grok") == r"C:\x\grok.cmd"
    monkeypatch.delenv("GROK_BIN")
    assert install.harness_bin("grok") == shutil.which("grok")


def test_install_writes_the_mcp_plugin_with_each_harness_profile(tmp_path):
    """One delivery in the three harnesses: the plugin's .mcp.json declares xread's MCP server, with the profile of the harness baked into
    the server, and the installer prints the harness's own install commands. Claude Code: loaded at session start, the router for Read.
    Codex: tool calls approved, which exec mode needs, 40 KB of text a read, and the settings Codex has to hand on; no hook. Grok Build:
    5 pages and 16 KB a read; no hook."""
    env = env_for(tmp_path)
    expect = {"claude": ("claude plugin install xread@", "'XREAD_MAX_PAGES_PER_READ': '15'", True),
              "codex": ("codex plugin add xread@", "40960", False),
              "grok": ("grok plugin install", "'XREAD_MAX_PAGES_PER_READ': '5'", False)}
    for harness, (command, profile, hooked) in expect.items():
        r = installer(tmp_path, env, "--harness", harness)
        assert r.returncode == 0 and command in r.stdout, r.stdout + r.stderr
        p = tmp_path / "home" / "plugins" / harness / "xread"
        server = json.loads((p / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["xread"]
        assert server["args"] == ["-E", str(p / "lib" / "xread_mcp.py")], server
        assert profile in (p / "lib" / "xread_mcp.py").read_text(encoding="utf-8"), f"{harness}'s profile"
        assert (p / "hooks" / "hooks.json").exists() == hooked and not (p / "skills").exists() and not (p / "bin").exists()
        if hooked: assert (p / "hooks" / "register.ts").exists()
    codex = json.loads((tmp_path / "home" / "plugins" / "codex" / "xread" / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["xread"]
    assert codex["default_tools_approval_mode"] == "approve" and "XREAD_CACHE" in codex["env_vars"], codex
