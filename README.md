# xread

xread lets a coding agent read documents: PDFs and scans, spreadsheets, presentations, web pages, EPUB books and Jupyter notebooks, also in their older and OpenDocument forms. The agent gets each page's own text together with a picture of the page (4 or more pages at once: one overview picture of them all, unless it asks for more), and an index first for a long file. It can also ask for the index alone, the passages around a search word, pictures without text, a zoom into one area, or the whole text as a file for its own search, for one document or a whole folder.

It works in four agents ("harnesses" below): [pi](https://github.com/earendil-works/pi), Claude Code, Codex and Grok Build. It runs on Windows and Linux. It is built for macOS too, but nobody has tried it there yet ([Tested on](#tested-on)). Word files are left to the harness, which reads them well by itself.

## Install

You need your harness, installed and working. Get this repository (without git: "Code", then "Download ZIP" on its GitHub page) and go into its folder:

```bash
git clone https://github.com/war3water/xread-mcp.git
cd xread-mcp
```

Then run the lines for your system there, one at a time.

### Linux and macOS

First **uv**, a program that brings the right Python along (skip these two lines if `uv --version` prints a version):

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
source $HOME/.local/bin/env
```

Then the line for your harness:

| Harness | Line |
|---|---|
| Claude Code | `uv run --no-project adapters/install.py --harness claude --register` |
| Codex | `uv run --no-project adapters/install.py --harness codex --register` |
| Grok Build | `uv run --no-project adapters/install.py --harness grok --register` |
| pi | `uv run --no-project adapters/install.py --harness pi --register` |

### Windows (PowerShell)

The line for your harness:

| Harness | Line |
|---|---|
| Claude Code | `python adapters/install.py --harness claude --register` |
| Codex | `python adapters/install.py --harness codex --register` |
| Grok Build | `python adapters/install.py --harness grok --register` |
| pi | `python adapters/install.py --harness pi --register` |

If it says that `python` is not found or too old, install uv with `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`. Then open a **new** terminal, go into this folder again, and run the line with `uv run --no-project` in place of `python`.

### Wait for the word "Done."

The first line, "Making xread's Python environment", stands there for half a minute to two minutes without a sign of progress: xread's packages are being downloaded. This is the output for Claude Code (captured on Ubuntu 24.04 without LibreOffice, home folder shortened):

```text
Making xread's Python environment (this downloads some packages: half a minute to two minutes, without a sign of progress) ...
xread 1.0.0 for Claude Code is in ~/.local/share/xread/plugins/claude/xread
Checked: xread read page 40 of samples/digest-62-pages.pdf, its text and its page image.
Slides: neither PowerPoint nor LibreOffice was found, so a presentation comes as text without slide images. Install LibreOffice to get them.
Registering it in Claude Code:
  claude plugin marketplace add ~/.local/share/xread/plugins/claude
    Adding marketplace…✔ Successfully added marketplace: xread-local (declared in user settings)
  claude plugin install xread@xread-local
    Installing plugin "xread@xread-local"...✔ Successfully installed plugin: xread@xread-local (scope: user)
Done. Start a new Claude Code session to use it.
```

"Checked" means that xread has just read a page through what was installed. Claude Code may add this note, which is expected: "Review what xread@xread-local can do: A hook may approve or rewrite every tool call before you're asked". The hook is the router described [below](#what-each-harness-gets); it looks at calls of `Read` only. In Grok Build the installer adds `--trust` to its command: Grok Build then trusts the plugin without asking you first.

**Or let your agent do it.** Start your harness in a folder of your own and write, with the real path: "Install xread for yourself as path/to/xread/README.md says." Depending on its settings it asks you before it runs the installer. Start a new session afterwards.

**Optional, for pictures of slides** (and for `.ppt` and `.odp` files): Microsoft PowerPoint on Windows, or LibreOffice on any system. Without them a `.pptx` comes as text, and everything else works. Debian and Ubuntu: `sudo apt update && sudo apt install libreoffice-impress`; macOS: `brew install --cask libreoffice`; Windows: [libreoffice.org](https://www.libreoffice.org/download/).

### See that it works

Copy `samples/digest-62-pages.pdf` into a folder of your own, start a **new** session of your harness there (type `pi`, `claude`, `codex` or `grok`), and ask:

> What is section 14 on page 40 of digest-62-pages.pdf called?

The answer is "Cross-dock handovers". If the harness asks whether it may use xread, allow it.

**How to tell that xread read a document, and which pages,** here and in your own work:

| Harness | Where you see it |
|---|---|
| pi | the call names the page: `read digest-62-pages.pdf p40` (xread takes the place of pi's `read`, so its own name is not there). Ctrl+O opens the result: it starts with `<xread file="digest-62-pages.pdf" …>` |
| Claude Code | a line "Called plugin:xread:xread"; Ctrl+O shows the whole call |
| Codex | Ctrl+T opens the full record, with a line `Called xread.read(…)` |
| Grok Build | a line "called 1 tool", which does not name xread; the next row does |
| any | the last lines of `reads.log` in xread's folder `~/.cache/xread` (Windows: `%USERPROFILE%\.cache\xread`): one line for each read, with the time, the file and the pages |

A line of `reads.log` looks like this (illustrative path): `2026-12-25 14:03:11  C:\work\report.pdf  read p3-p4, 2 pictures`. The other kinds of line: `outline only`, `searched for <words>: found in p7, p12` or `nothing found`, and `not read: <why>`.

To check an answer, ask your agent for the file and the page, or the sheet and the cell, of each figure or quotation. xread gives it the page numbers of the file (page 40 is the 40th page of the PDF); the number printed on the page can differ.

In a script, without a screen: `codex exec` prints `mcp: xread/read (completed)`, and `claude -p` cannot ask you, so it needs `--allowedTools mcp__plugin_xread_xread__read`.

## What happens to your documents

- **xread sends nothing anywhere.** It works on your computer, and its code has no network access. Only the installation downloads something: xread's packages, and uv if you install it.
- **Your agent passes on what it reads.** The text and the pictures of the pages it asks xread for go to the model that your harness uses, as with every file that the harness reads by itself. For a confidential document, what counts is where that model runs.
- **Copies stay on your computer.** xread keeps the text and the page pictures of each document it has read in its cache, `~/.cache/xread` (Windows: `%USERPROFILE%\.cache\xread`), so that the next read is fast. What was not read for 30 days is deleted. The file `reads.log` beside them lists what was read, also for 30 days. You can empty that folder at any time.
- **xread does not change your documents.** It writes to its cache only.

## Look after it

### Update and remove

First end your open sessions. For Codex, closing its window is not enough: `codex app-server daemon stop` ends the service that it keeps running, and xread with it.

- **Update:** bring your copy of this repository up to date (`git pull` in a clone, else put the new folder in place of the old one), and run the same line again. It names the version that is now installed and ends with "Done." again.
- **Remove:** run the same line with `--uninstall` in place of `--register`. It lists what it removed. The page cache stays unless you add `--purge-cache`; uv and LibreOffice stay too. Traces that a harness keeps by itself are harmless: Claude Code a copy of the plugin marked for removal, Codex an empty folder, Grok Build the name in its `config.toml`.

### What the installer changes

Only these places, and not your PATH (uv or pip also keep what they downloaded in a cache of their own):
- **xread's own folder** (`%LOCALAPPDATA%\xread` on Windows, `~/.local/share/xread` on Linux and macOS): the engine, a Python environment for it, and one plugin folder for each harness. xread runs without your copy of this repository; you need the copy again to update or remove xread.
- **The harness's list of plugins,** through the harness's own commands, which the installer prints. Without `--register` it only prints them.

### What each harness gets

| Harness | What it gets |
|---|---|
| pi | a package that takes the place of pi's `read` tool. Images and text files still go to pi's own `read`; a text file that is not in UTF-8 goes to xread |
| Claude Code | a tool `read`, and a router: when Claude Code uses its own `Read` on a PDF, a spreadsheet or an EPUB, xread answers. The original `Read` takes over when xread fails on a PDF |
| Codex | a tool `read`, with at most 40 KB of text per result |
| Grok Build | a tool `read`, with at most 5 pages and 16 KB of text per result |

xread keeps one engine process for the session, with 4 workers that draw pages: together about 130 MB of memory before the first read and 150 to 210 MB after a few (measured on Windows). It stops after 10 minutes without a read and starts again at the next one.

### Settings

All are optional. Set them as environment variables before you start the harness, for example `export XREAD_TRACE=1` (Linux, macOS), `$env:XREAD_TRACE="1"` (PowerShell) or `set XREAD_TRACE=1` (cmd):

| Variable | Default | What it does |
|---|---|---|
| `XREAD_CACHE` | `~/.cache/xread` | folder for converted documents, page images and `reads.log`. You can empty it at any time |
| `XREAD_CACHE_DAYS` | `30` | days after which a document's copy that was not read again is deleted, checked once a day |
| `XREAD_RENDERER` | `auto` | what draws slides: `office`, `libreoffice` or `none`; `auto` takes PowerPoint when it is there, else LibreOffice |
| `XREAD_SOFFICE` | found by itself | path of LibreOffice's program `soffice`, when it is in an unusual place |
| `XREAD_TIMEOUT` | `180` | seconds one read may take |
| `XREAD_RENDER_TIMEOUT` | `60` | seconds one run of PowerPoint or LibreOffice may take |
| `XREAD_PAGE_FORMAT` | `webp` | `png` or `jpeg` when your model server cannot decode WebP (llama.cpp does so only with ffmpeg) |
| `XREAD_CONTACT_SHEETS` | `auto` | `off`: no overview pictures. A long scan comes without the page thumbnails that help to find a page, and a read of 4 or more pages brings a small picture of each |
| `XREAD_ENGINE_IDLE` | `600` | seconds without a read after which the engine process stops; `0`: a new process for each read |
| `XREAD_WORKERS` | `4` | processes that draw pages |
| `XREAD_TRACE` | off | `1`: each step of each read in `trace.log` in the cache folder |
| `XREAD_PY` | set by the installer | pi only: another Python to run the engine with |

### When something does not work

| What you see | What to do |
|---|---|
| "This step failed" with a line about a connection, SSL, a certificate or a proxy | the download did not come through: check the network and run the same line again |
| "… is not on the PATH" | install the harness first, or open a new terminal so that its program is found |
| "Failed to spawn: `adapters/install.py`" or "can't open file" | go into the folder of this repository first (`cd`), then run the line |
| "uv: command not found", or PowerShell does not know `uv` | install uv as under [Install](#install); if you just did, open a new terminal |
| "xread needs Python 3.10 or newer", "ensurepip is not available" or "No module named pip" | install uv, or on Debian and Ubuntu `python3-venv`; then run the line again |
| "The check failed: xread did not read …" | the text after it is the engine's own message; `errors.log` in the cache folder holds the details |
| "Could not remove all of …" (Windows) | a session still uses xread: end it and run the line again |
| The harness does not call xread | start a new session; then look whether the plugin is listed: `pi list`, `claude plugin list`, `codex plugin list`, `grok plugin list` |
| A presentation comes without pictures | install LibreOffice (or PowerPoint on Windows); the installer's line "Slides: …" says what it found |

### Tested on

| System | What was tried |
|---|---|
| Windows 11 | all four harnesses: install, a question that xread answers, update, remove; xread's own tests |
| Ubuntu 24.04 (Intel/AMD) | the same, on a fresh system, with uv and with Python alone; slides with LibreOffice |
| macOS | not tried yet. The installer and the engine take the same path as on Linux, and every package that xread needs has ready-made builds for Apple and Intel Macs |

Tried on 2026-12-24 with pi 1.11.0, Claude Code 2.1.358, Codex 0.180.0 and Grok Build 1.0.116.

## How it compares

Each harness did the same work alone and with xread (December 2026, with a version shortly before 1.0). The questions, tasks and rules were fixed before the runs.

**Short questions: xread is faster in every harness, with no difference shown in right answers.** 60 questions about scans, PDFs, presentations and spreadsheets, each with five files in the folder. Average change per question with xread:

| Harness | Right answers of 60, alone / with xread | Time | Input tokens | Cost |
|---|---|---|---|---|
| Claude Code | 60 / 60 | -32 % | -25 % | -23 % |
| Codex | 60 / 59 | -30 % | -24 % | -20 % |
| pi | 60 / 59 | -34 % | -15 % (not significant) | -16 % |
| Grok Build | 59 / 59 | -31 % | -19 % (not significant) | -19 % |

Scans gain most (-43 % input tokens, -54 % time). Spreadsheets are faster (-27 % time) and use the same number of tokens.

**Long tasks: no saving shown.** On 16 tasks of several minutes, such as writing a report from a folder of documents (one run each), xread used 20 % more input tokens on average (95 % interval -6 to +53 %) in about the same time, and the work held about as many of the facts asked for (307 against 295 of 320). It depends on the harness and the model: Claude Code -5 %, Grok Build -13 %, Codex +23 %, pi +103 %. Version 1.0 puts fewer pictures into long reads than the versions tested there. In pi it used 22 % fewer input tokens than pi alone with one model and 84 % more with another, on the same 4 tasks. If cost matters on long work, compare on a task of your own.

## Work on xread

The engine runs without a harness or an installation:

```bash
uv run --no-project --with-requirements engine/requirements.txt engine/xread.py read samples/digest-62-pages.pdf --pages=p40
```

The first lines of `engine/xread.py` list its options and describe the result. A checkout with the tests (on Linux and macOS write `.venv/bin/python`):

```bash
uv venv .venv --python 3.14
uv pip install -r requirements-dev.txt --python .venv
.venv/Scripts/python.exe -m pytest tests -q -p no:cacheprovider
```

Tests of pi's extension also need Node.js and a checkout of [pi](https://github.com/earendil-works/pi): set `PI_SOURCE` to its folder. Tests of slide pictures need PowerPoint or LibreOffice. Without them those tests are skipped.

| Path | What it is |
|---|---|
| `engine/` | reads a document and builds the result (`xread.py`); the words that every harness shows the model (`tool_text.json`) |
| `adapters/` | the installer (`install.py`), and the MCP server and plugin for Claude Code, Codex and Grok Build (`xread_adapter.py`) |
| `pi-extension/` | the extension for pi |
| `samples/`, `tests/` | small documents to try, and the tests |

## License

[MIT](LICENSE)
