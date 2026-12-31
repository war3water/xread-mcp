"""xread's engine.

What it does: turns one document file into the text block (and the ordered list of page images) that a harness's adapter
(pi-extension/xread.ts, adapters/xread_adapter.py) returns for one `read` call. The engine never calls a model; everything below
is deterministic code.

Routing (sniff): the file's content decides its family: PDF; spreadsheet and presentation files in every OOXML variant;
old Excel files (.xls .xlt) read from their own records with xlrd, Excel binary workbooks (.xlsb) and OpenDocument
spreadsheets (.ods) from their own parts; other older formats (.ppt .odp, Apple Numbers and Keynote with LibreOffice)
converted to the modern file first; EPUB; HTML, MHT; Jupyter notebooks; TIFF (to PDF). A Word file is left to the harness with one line
(leave_to_harness). Anything else gets a one-line error (Unreadable).
Reading rule: 1 to 3 pages or slides come back each as its own text AND its page image (taken from Claude Code's PDF path); 4 or more as
the text of each and one overview picture of all, scanned pages with a small picture each. picture= asks for another form (pick_pages).
PDF/slides of at most 10 pages: returned whole. Longer: an outline first; the model then asks for pages ("p3-p5", at most 20 per call).
Sheets/HTML/EPUB/notebooks: whole text (cut at MAX_BYTES).

Result format (exactly what the model receives as the text part of the tool result; built by render()):
  <xread file="a.pdf" format="pdf" pages="32" read="p3-p4" images="2" cache="...">     envelope; attributes are engine facts
  <page n="3" of="32" image="1" image-file="pages/p003.webp">                          unit tag; image="1" = first image block attached
  ...the page's own text, verbatim...                                                     inside unit tags: only document content
  <embedded-image file="media/p003-1.png" size="812x430" covers="15% of the page"/>      a picture stored inside the file, by reference
  </page>
  <page n="4" of="32" text-layer="none" image="2" image-file="pages/p004.webp">          no text layer: an attribute, body empty
  </page>
  <page n="5" of="32" text-layer="ocr" image="3" image-file="pages/p005.webp">           text mostly drawn invisible over a picture:
  ...the scanner's OCR text...                                                            a scan's OCR layer, passed through as is
  </page>
  <hidden-text reason="same colour as the background">...</hidden-text>                  inside a page: text the page does not show
  </xread>
Everything the engine itself says is a tag or an attribute; text inside unit tags is always the document's own content.
Document text that imitates xread's tags is neutralized (`<` -> `&lt;`), and invisible characters are removed from it;
the unit tag says how many (removed="..."). unit_text() does both.

CLI:
  python xread.py info
  python xread.py read <file> [--pages=p3-p5|s2|Sales] [--picture=page|small|overview|none]
                       [--text=full|index|file|none] [--region=x0,y0,x1,y1] [--no-images]   # prints the text block, then the image files
  python xread.py readjson <file> [--pages=...] [--no-images]           # the same as one JSON line, for the adapters
  python xread.py serve                                                 # the same, kept for a session (MCP server, pi): a JSON line in, a JSON line out
<file> may be a folder: its one document is read; of several, their list; --pages=find:<words> searches each (read_folder).
--pages="find 20:<words>" returns 20 whole lines around each match.
Config (env): XREAD_CACHE, XREAD_CACHE_DAYS (30), XREAD_RENDERER=auto|office|libreoffice|none, XREAD_SOFFICE, XREAD_RENDER_TIMEOUT (60),
              XREAD_MAX_SIDE (1600), XREAD_WHOLE_MAX_PAGES (10), XREAD_MAX_PAGES_PER_READ (20), XREAD_MAX_BYTES (51200),
              XREAD_PAGE_FORMAT=webp|png|jpeg (webp), XREAD_CONTACT_SHEETS=auto|off (auto), XREAD_WORKERS (serve: processes that draw pages, at most 4)
"""
import bisect, contextlib, hashlib, html, io, json, math, os, re, shutil, struct, subprocess, sys, threading, time, zipfile
from pathlib import Path

VERSION = "1.0.0"  # part of the cache key: goes up with every change of what a read returns or a cache entry holds
CACHE = Path(os.environ.get("XREAD_CACHE", Path.home() / ".cache" / "xread"))
KEEP_DAYS = max(1, int(os.environ.get("XREAD_CACHE_DAYS", "30")))  # what was not used for so many days is deleted (clean_cache)
RENDERER = os.environ.get("XREAD_RENDERER", "auto")
SOFFICE = os.environ.get("XREAD_SOFFICE", "")
TIMEOUT = int(os.environ.get("XREAD_RENDER_TIMEOUT", "60"))  # per Office/LibreOffice run; the extension's own limit (XREAD_TIMEOUT, 180 s) is longer
MAX_SIDE = int(os.environ.get("XREAD_MAX_SIDE", "1600"))
PAGE_FORMAT = os.environ.get("XREAD_PAGE_FORMAT", "webp").strip().lower()
CONTACT_SHEETS = os.environ.get("XREAD_CONTACT_SHEETS", "auto").strip().lower() != "off"  # auto: sheets of page thumbnails, for documents whose pages have no text and as the one picture of 4 or more pages
WHOLE_MAX = int(os.environ.get("XREAD_WHOLE_MAX_PAGES", "10"))
# a document of more than WHOLE_MAX pages or slides whose text is at most this comes as its whole text, without page
# images, in place of the outline; the same size from which a workbook gets an outline (SHEET_OUTLINE_BYTES)
WHOLE_TEXT_BYTES = int(os.environ.get("XREAD_WHOLE_TEXT_BYTES", str(12 * 1024)))
PAGES_PER_READ = int(os.environ.get("XREAD_MAX_PAGES_PER_READ", "20"))
# a harness that cuts a tool result by size (Claude Code's MCP results: 1 unit per text character, 6,400 per image, 100,000
# in all) sets XREAD_RESULT_UNITS: a read then returns only the pages that fit and names the rest; 0 = off
RESULT_UNITS = int(os.environ.get("XREAD_RESULT_UNITS", "0"))
IMAGE_UNITS, UNITS_RESERVE = 6400, 2000  # an image's units; room kept for the envelope and the notes
MAX_BYTES = int(os.environ.get("XREAD_MAX_BYTES", str(50 * 1024)))
# pages="find:<words>": at most FIND_MAX_UNITS pages or sheets listed, a line cut to FIND_LINE_CHARS characters
# around the match, FIND_MAX_BYTES in all; the rest is named in a note
FIND_MAX_UNITS, FIND_LINE_CHARS, FIND_MAX_BYTES = 30, 240, 12 * 1024
FIND_SLIDE_CHARS = 4000  # a hit in a presentation is the slide's whole text, cut here
FIND = re.compile(r"\s*find(?:\s+(\d{1,3})\s*)?:\s*(.*)$", re.I | re.S)  # "find:<words>", the short search, or "find 20:<words>", that many whole lines around each match
FIND_CONTEXT, FIND_GROUPS, FIND_CELL_CHARS = 2, 6, 120  # lines around a matching line, as grep -C 2; groups shown per page; characters of a sheet cell
# a workbook with more cell text than SHEET_OUTLINE_BYTES first returns an outline: each sheet's size and first rows
SHEET_OUTLINE_BYTES, SHEET_OUTLINE_ROWS, SHEET_OUTLINE_SHEETS, SHEET_OUTLINE_CELL = 12 * 1024, 10, 20, 80
# a sheet with more cell text than SHEET_WINDOW_BYTES is read in row windows of about that size; pages="<sheet>!a:b" reads
# rows a to b within the read's text limit
SHEET_WINDOW_BYTES = 12 * 1024
MAX_SHEET_XML_MB = float(os.environ.get("XREAD_MAX_SHEET_XML_MB", "200"))  # worksheet XML of one workbook, uncompressed
MIN_EMBEDDED_PX = 32  # embedded pictures smaller than this on either side (bullets, rules, icons) are not referenced
TRACE = os.environ.get("XREAD_TRACE") == "1"

def trace(msg):
    """XREAD_TRACE=1: one line per stage, to stderr and to <cache>/trace.log (under pi the engine's stderr is not shown)."""
    if not TRACE: return
    line = f"[xread {time.strftime('%H:%M:%S')}] {msg}"
    sys.stderr.write(line + "\n")
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        with open(CACHE / "trace.log", "a", encoding="utf-8") as f: f.write(line + "\n")
    except OSError: pass

# ----------------------------------------------------------------------------- helpers
OPEN_PDFS = []  # weak references to the PDFs opened since the last close_pdfs()

def open_pdf(path):
    """A PDF, opened with pdfium. answer() closes it: a document whose pages were used is freed only by the second round of
    Python's garbage collection, and until then Windows lets nobody move or delete the file."""
    import pypdfium2, weakref
    doc = pypdfium2.PdfDocument(path); OPEN_PDFS.append(weakref.ref(doc)); return doc

def close_pdfs():
    while OPEN_PDFS:
        if (doc := OPEN_PDFS.pop()()) is not None: doc.close()

def every_page(path):
    """(index, page) for each page of a PDF, for a pass over all of them. pdfium keeps what each page used until the document is
    closed (0.3 MB a page in a scan of 1,273 pages), so the document is opened anew every 100 pages: a page is good for its turn only."""
    doc = open_pdf(path)
    for i in range(len(doc)):
        if i and i % 100 == 0: doc.close(); doc = open_pdf(path)
        yield i, doc[i]

def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""): h.update(chunk)
    return h.hexdigest()

def settings():
    """The settings that shape cached files. Everything else that does (picture cap, minimum picture size) changes only
    with VERSION."""
    return {"max_side": MAX_SIDE, "renderer": RENDERER, "page_format": PAGE_FORMAT}

def cache_key(sha256):
    """The cache folder's name: the first 16 hex characters of a SHA-256 over the file's SHA-256, the engine version and
    settings(). A new engine or other settings get a folder of their own and never reuse files made under the old ones; old folders are left as they are. 16 characters (64 bits) keep every path the model sees short."""
    return hashlib.sha256(json.dumps([sha256, VERSION, settings()], sort_keys=True).encode()).hexdigest()[:16]

def attr(v):
    return INVISIBLE.sub("", str(v)).replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace("\n", " ")

# Document text must not read as xread's own markup.
TAG_NAMES = ("xread", "page", "slide", "sheet", "section", "cell", "document", "embedded-image", "chart", "speaker-notes",
             "outline", "text-file", "next", "output", "output-image", "hidden-text", "note", "region", "not-covered", "hit")
# removed from document text: Unicode tag characters, direction overrides and isolates, zero-width space, word joiner.
# Kept: the joiners U+200C/U+200D and variation selectors, which scripts and emoji need.
INVISIBLE = re.compile("[\u200b\u2060\u202a-\u202e\u2066-\u2069\U000e0000-\U000e007f]")
_GAP = "[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufe00-\ufe0f\ufeff\U000e0000-\U000e007f]*"  # characters that may hide inside a tag name
LOOKALIKE = re.compile(r"<(?=" + _GAP + r"\s*/?\s*" + _GAP + "(?:" + "|".join(_GAP.join(map(re.escape, n)) for n in TAG_NAMES) + ")"
                       + _GAP + r"(?:[\s/>]|$))", re.I)


class Element(str):
    """A piece of unit text that the engine wrote, such as <embedded-image/>. Every other piece is the document's own."""


def unit_text(parts):
    """A unit's text from its pieces, one line each; a piece that is a list is one line made of pieces (text and
    elements inline, as a label inside a paragraph or a table cell). In the document's pieces, look-alikes of xread's
    tags get `&lt;` for `<`; then invisible characters are removed from all of it. Returns (text, characters removed)."""
    piece = lambda p: p if isinstance(p, Element) else LOOKALIKE.sub("&lt;", p)
    text = "\n".join("".join(piece(x) for x in p) if isinstance(p, list) else piece(p) for p in parts if p)
    clean = INVISIBLE.sub("", text)
    return clean, len(text) - len(clean)

# The elements the engine writes into a unit's text. A look-alike in the document's own text was neutralized by unit_text,
# so each of these in a stored text is the engine's.
ENGINE_ELEMENT = re.compile(r"</?(?:embedded-image|chart|speaker-notes|hidden-text|output-image)\b[^>]*>")
NOT_SHOWN = re.compile(r"<(speaker-notes|hidden-text)\b[^>]*>.*?</\1>", re.S)

def searchable(text):
    """A unit's own text, without the elements the engine wrote into it: what a search can find. A slide that holds only
    a picture has none: its <embedded-image/> element is not text."""
    return ENGINE_ELEMENT.sub("", text).strip()

def shown_text(text):
    """The text a page or slide shows: its own text without speaker notes and without text labelled as hidden."""
    return searchable(NOT_SHOWN.sub("", text))

def own_matches(rx, text):
    """The matches of a search in a unit's own text: none inside an element the engine wrote."""
    spans = [m.span() for m in ENGINE_ELEMENT.finditer(text)]
    return [m for m in rx.finditer(text) if not any(a < m.end() and m.start() < b for a, b in spans)]

def gfm(rows, width=None):
    """A Markdown table as unit pieces, one per line. A cell may be a list of pieces (text and Element, as from
    slide_text); its row is then a list of pieces too. With the width given, rows may be a generator: a sheet of
    4.5 million cells is then never held as cells and as lines at once."""
    esc = lambda s: s if isinstance(s, Element) else s.replace("|", "\\|").replace("\n", " ")
    if width is None: rows = list(rows); width = max(map(len, rows), default=0)
    def line(r):
        r = [[esc(x) for x in c] if isinstance(c, list) else esc("" if c is None else str(c)) for c in r] + [""] * (width - len(r))
        if not any(isinstance(c, list) for c in r): return "| " + " | ".join(r) + " |"
        out = ["| "]
        for k, c in enumerate(r): out += (c if isinstance(c, list) else [c]) + [" | " if k < len(r) - 1 else " |"]
        return out
    lines = [line(r) for r in rows]
    return lines[:1] + ["|" + "---|" * width] + lines[1:] if lines else []

# Every cache file is written under a temporary name in its folder and then moved into place, so no reader ever meets a
# half-written file and a process killed mid-write leaves only a .part file behind.
def part_path(dst):
    """Where a file is written before it is moved into place: same folder, same extension (Office picks the format by it)."""
    dst = Path(dst); return dst.with_name(f"{dst.stem}.part{os.getpid()}{dst.suffix}")

def put(tmp, dst):
    """Move a finished temporary file into place. Windows refuses while another process has dst open: retry for 2 s."""
    for _ in range(40):
        try: os.replace(tmp, dst); return Path(dst)
        except PermissionError: time.sleep(0.05)
    os.replace(tmp, dst); return Path(dst)

def put_new(tmp, dst):
    """Move a finished image into place unless another process already has. An image is the same whoever makes it, and
    replacing one fails a reader that opens it meanwhile on Windows (8 parallel first reads of one page: PermissionError)."""
    try: os.link(tmp, dst)  # fails if dst exists: no file is ever replaced under a reader
    except FileExistsError: pass
    except OSError: return put(tmp, dst)  # no hard links on this volume
    os.unlink(tmp); return Path(dst)

def write_text(dst, text):
    tmp = part_path(dst); tmp.write_text(text, encoding="utf-8"); return put(tmp, dst)

def write_new(dst, data):
    """Bytes of a finished image into place, the way images go (put_new)."""
    dst = Path(dst); dst.parent.mkdir(parents=True, exist_ok=True); tmp = part_path(dst); tmp.write_bytes(data); return put_new(tmp, dst)

def encode(img, **opts):
    """The bytes of img saved with Pillow's options (format=...)."""
    buf = io.BytesIO(); img.save(buf, **opts); return buf.getvalue()

def fit(img, max_side):
    """img as RGB, shrunk to at most max_side pixels on its long side."""
    img = img.convert("RGB"); w, h = img.size; s = min(1.0, max_side / max(w, h))
    return img.resize((int(w * s), int(h * s))) if s < 1 else img

def save_png(img, path, max_side):
    return write_new(path, encode(fit(img, max_side), format="PNG", compress_level=1))  # optimize=True took 1.5 to 3 s for a scanned page's picture; the pixels are the same

PAGE_QUALITY = 85  # page images are WebP at this quality: in a legibility check a model read 118 of
                   # 120 small-print items, with PNG 120, at 51 kB a page against 598 kB; pictures stay PNG, zooms stay exact (save_zoom)
WEBP_LOSSY = {"format": "WEBP", "quality": PAGE_QUALITY, "method": 2}  # method: compression effort, not quality; Pillow's default, 4, takes about twice as long
# XREAD_PAGE_FORMAT -> (file suffix, Pillow save options). png and jpeg at PAGE_QUALITY passed the legibility check too (120 and
# 119 of 120); they are for model servers that cannot decode WebP (llama.cpp decodes it only with ffmpeg).
PAGE_FORMATS = {"webp": (".webp", WEBP_LOSSY), "png": (".png", {"format": "PNG", "optimize": True}),
                "jpeg": (".jpg", {"format": "JPEG", "quality": PAGE_QUALITY})}

def page_suffix():
    """The page images' file suffix for XREAD_PAGE_FORMAT; an unknown format is one line for the model."""
    if PAGE_FORMAT not in PAGE_FORMATS:
        raise Unreadable(f'XREAD_PAGE_FORMAT is "{PAGE_FORMAT}", which xread does not know (it takes webp, png or jpeg), so no page '
                         f'image can be made; tell the user to correct the setting.')
    return PAGE_FORMATS[PAGE_FORMAT][0]

# Item 7c, after Claude Code's WebP step (2.1.310, "all" mode; 02-peers.md): an image goes as lossless WebP, pixel-exact, when
# that is at most half of Claude Code's 512,000-byte budget per image, else as the smaller of lossless and lossy. Unlike
# Claude Code: quality 85 (the tested one, not 90), no JPEG comparison, no decoding back (the tests check exactness).
LOSSLESS_MAX = 256000

def page_image_bytes(img, scan=False):
    """A page image's bytes in XREAD_PAGE_FORMAT. A scan (no text layer, or an OCR layer) goes straight to lossy: its
    lossless image is far over LOSSLESS_MAX (699 kB and 1,153 kB on the measured scans), so trying it only costs time."""
    if PAGE_FORMAT != "webp": return encode(img, **PAGE_FORMATS[PAGE_FORMAT][1])
    if scan: return encode(img, **WEBP_LOSSY)
    exact = encode(img, format="WEBP", lossless=True)
    return exact if len(exact) <= LOSSLESS_MAX else min(exact, encode(img, **WEBP_LOSSY), key=len)

def save_page_image(img, path, scan=False):
    return write_new(path, page_image_bytes(fit(img, MAX_SIDE), scan))

def zoom_file(stem):
    """A zoom already made for this area (zooms are never lossy, so either kind serves), or None."""
    for suffix in (".webp", ".png") if PAGE_FORMAT == "webp" else (".png",):
        if (f := stem.with_name(stem.name + suffix)).exists(): return f
    return None

def save_zoom(img, stem, max_side=MAX_SIDE):
    """A zoomed area, always pixel-exact: lossless WebP when that is smaller than PNG and page images are WebP, else PNG."""
    img = fit(img, max_side); png = encode(img, format="PNG", optimize=True)
    exact = encode(img, format="WEBP", lossless=True) if PAGE_FORMAT == "webp" else None
    data, suffix = (exact, ".webp") if exact is not None and len(exact) < len(png) else (png, ".png")
    return write_new(stem.with_name(stem.name + suffix), data)

class EntryLock:
    """One lock per cache entry, held while the entry is made, so parallel first reads convert a file once and the others
    wait for its result. The operating system releases the lock if its process dies."""
    def __init__(self, folder): self.path = Path(folder) / ".lock"
    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT); deadline = time.time() + 2 * TIMEOUT + 30  # two Office runs at most; less than the extension's limit
        while True:
            try:
                if sys.platform == "win32": import msvcrt; msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
                else: import fcntl; fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.time() > deadline: os.close(self.fd); raise TimeoutError("another xread process is still converting this file")
                time.sleep(0.05)
    def __exit__(self, *exc):
        try:
            if sys.platform == "win32": import msvcrt; os.lseek(self.fd, 0, 0); msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
            else: import fcntl; fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally: os.close(self.fd)

def find_soffice():
    for c in ([SOFFICE] if SOFFICE else []) + ["soffice", r"C:\Program Files\LibreOffice\program\soffice.exe", "/usr/bin/soffice", "/usr/lib/libreoffice/program/soffice", "/Applications/LibreOffice.app/Contents/MacOS/soffice"]:
        if c and (shutil.which(c) or os.path.exists(c)): return shutil.which(c) or c
    return None

def detect_renderer():
    if RENDERER == "none": return None
    if RENDERER in ("auto", "office") and sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\POWERPNT.EXE"): pass
            with contextlib.redirect_stdout(io.StringIO()):
                import win32com.client  # noqa  (may print a gen_py cache rebuild message; keep stdout clean for readjson)
            return "office"
        except Exception:
            if RENDERER == "office": return None
    if RENDERER in ("auto", "libreoffice") and find_soffice(): return "libreoffice:" + find_soffice()
    return None

# Office here is PowerPoint: "pdf" exports a presentation's pages for page images, "pptx" converts older or other formats
# (.ppt .odp) to the modern file that the presentation pipeline reads. No Excel is started for any file; LibreOffice also converts Apple Numbers to "xlsx".
# Office started by DispatchEx is not a child of this script (COM starts it), so killing the script's process tree misses
# it: the script records the PID of the Office process it started, for office_convert to kill after a timeout or an error.
# Office processes: after Quit, PowerPoint does not exit, and it is one process for every client, so a conversion may be handed a PowerPoint that was already running.
# Rules: (1) the instance a conversion started is known exactly, as the one new process of the application, with its start
# time, so that a PID used again is not taken for it; (2) a PowerPoint that was already running is never told to quit and never stopped; (3) OFFICE_GRACE seconds after
# the conversion, a process of its own, started detached so the read does not wait, stops the instance if it is still
# running, shows no window (a window means a person is using it) and no other conversion is using it
# (a conversion says so with a marker file named after its PID and start time).
OFFICE_GRACE = float(os.environ.get("XREAD_OFFICE_GRACE", "5"))
# Every program xread starts on Windows gets a console without a window (CREATE_NO_WINDOW). A program started without
# any console (DETACHED_PROCESS) that starts a console program makes Windows open a terminal window for it, and a virtual
# environment's python.exe is such a program: it starts the real interpreter.
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

_WIN_PROC = r"""
import ctypes, json, os, subprocess, sys, tempfile, time
from ctypes import wintypes
_k, _u = ctypes.windll.kernel32, ctypes.windll.user32
_k.OpenProcess.restype = wintypes.HANDLE; _k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
_k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
_k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]; _k.CloseHandle.argtypes = [wintypes.HANDLE]
_u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_u.IsWindowVisible.argtypes = [wintypes.HWND]
OFFICE_MARKS = os.path.join(tempfile.gettempdir(), "xread-office")  # one empty file per conversion that is using PowerPoint

def proc_started(pid):
    "The start time of a running process (a FILETIME as an integer), 0 when it is not running. A PID with another start time is another process."
    h = _k.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h: return 0
    try:
        code = wintypes.DWORD(); t = [wintypes.FILETIME() for _ in range(4)]
        if not _k.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259: return 0  # 259: still running
        if not _k.GetProcessTimes(h, *[ctypes.byref(x) for x in t]): return 0
        return (t[0].dwHighDateTime << 32) | t[0].dwLowDateTime
    finally: _k.CloseHandle(h)

def window_pid(hwnd):
    "The process that owns a window."
    pid = wintypes.DWORD(); _u.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid)); return pid.value

def shows_a_window(pid):
    "True when the process has a visible top-level window: a person is using it."
    seen = []
    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if _u.IsWindowVisible(hwnd) and window_pid(hwnd) == int(pid): seen.append(hwnd); return False
        return True
    _u.EnumWindows(each, 0); return bool(seen)

def stop_process(pid, started):
    "Stop the process with this PID if it is still the one that started at `started`."
    if not started or proc_started(pid) != started: return False
    h = _k.OpenProcess(0x0001, False, int(pid))  # PROCESS_TERMINATE
    if not h: return False
    try: return bool(_k.TerminateProcess(h, 1))
    finally: _k.CloseHandle(h)

def conversions_running():
    "The conversions that say they are using PowerPoint now (their marker files, <PID>-<start time>)."
    # A marker whose process has ended is removed. The start time tells that process from a later one with the same PID:
    # by the PID alone, the marker of a conversion that was killed would count as a running one, and PowerPoint would stay.
    live = []
    try: names = os.listdir(OFFICE_MARKS)
    except OSError: return live
    for name in names:
        pid, _, started = name.partition("-")
        if not pid.isdigit(): continue
        if started.isdigit() and proc_started(pid) == int(started): live.append(int(pid))
        else:
            try: os.remove(os.path.join(OFFICE_MARKS, name))
            except OSError: pass
    return live
"""

_COM_SCRIPT = _WIN_PROC + r"""
import win32com.client as w
src, out, target, pid_file = sys.argv[1:5]
runs = [tuple(map(int, r.split("-"))) for r in sys.argv[5].split(",") if r]  # slides exported alone, "3-5,9-9"; none: the whole deck
def pids():
    rows = subprocess.run(["tasklist", "/FI", "IMAGENAME eq POWERPNT.EXE", "/FO", "CSV", "/NH"], capture_output=True, text=True, creationflags=0x08000000).stdout.splitlines()  # no window
    return {int(r.split('","')[1]) for r in rows if r.startswith('"')}
def record(mine, exact):
    # for the engine: the instance this conversion started, {pid: start time}; exact: known to be this conversion's alone
    open(pid_file, "w").write(json.dumps({"pids": {str(x): proc_started(x) for x in mine}, "exact": exact}))
mark = os.path.join(OFFICE_MARKS, f"{os.getpid()}-{proc_started(os.getpid())}")
os.makedirs(OFFICE_MARKS, exist_ok=True); open(mark, "w").close()  # one PowerPoint process serves every client: say that this conversion is using it
before = pids()
app = w.DispatchEx("PowerPoint.Application")
new = pids() - before  # empty when PowerPoint was already running: that instance is not this conversion's
mine = set(new); record(mine, len(new) == 1)
try:
    p = app.Presentations.Open(src, ReadOnly=True, Untitled=False, WithWindow=False)
    try:
        for a, b in runs:  # a file per run; intent 2 (print) draws a slide as SaveAs does, intent 1 (screen) does not
            r = p.PrintOptions.Ranges; r.ClearAll(); p.ExportAsFixedFormat(f"{out}.{a}.pdf", 2, Intent=2, PrintRange=r.Add(a, b), RangeType=4)
    except Exception: runs = []  # for example no printer: the whole deck then
    if not runs: p.SaveAs(out, 32 if target == "pdf" else 24)
    p.Close()
finally:
    try:
        # PowerPoint is shared: it is told to quit only when this conversion started it and nothing else is open in it.
        if len(mine) == 1 and app.Presentations.Count == 0: app.Quit()  # also after an error
    finally:
        try: os.remove(mark)
        except OSError: pass
sys.stdout.flush(); sys.stderr.flush(); os._exit(0)  # the work is done: releasing COM objects at exit has held this process past the timeout
"""

_REAP_SCRIPT = _WIN_PROC + r"""
import threading
info, grace = json.loads(sys.argv[1]), float(sys.argv[2])
if len(sys.argv) > 3: OFFICE_MARKS = sys.argv[3]  # the engine's folder of markers: this process may have another TEMP
threading.Timer(grace + 120, lambda: os._exit(0)).start()  # this process never stays longer than that
time.sleep(grace)
for pid, started in info["pids"].items():
    while proc_started(pid) == started and started:
        if shows_a_window(pid): break  # a person is using it now: theirs
        if conversions_running(): time.sleep(2); continue  # another conversion is using it
        stop_process(pid, started); break
os._exit(0)
"""

if sys.platform == "win32": exec(_WIN_PROC)  # the same functions for the engine: proc_started, stop_process, ...

def office_started(pid_file):
    """What the conversion script recorded about the Office instance it started: {"pids": {pid: start time}, "exact"}."""
    try: info = json.loads(Path(pid_file).read_text())
    except (OSError, ValueError): return None
    return info if info.get("pids") else None

def stop_office_now(info):
    """After a timeout or an error: stop the instance the conversion started (same PID and same start time only)."""
    for pid, started in (info or {}).get("pids", {}).items():
        if started and proc_started(pid) == started: kill_tree(int(pid))

def start_outside(args):
    """Start a program that is neither a child of this process nor in a job object of the harness: Windows' management
    service creates it (Win32_Process.Create), in this session, with a console of its own that is hidden. True when
    it started. Not a child of this process: Codex and Grok Build end their
    tool's processes within seconds of the answer; in a job that no process may leave, the helper could only be started
    inside the job, ended with it, and the Office program it was to stop stayed running."""
    if sys.platform != "win32": return False
    try:
        import base64
        with contextlib.redirect_stdout(io.StringIO()):
            import win32com.client  # pywin32, which the Office conversion needs too (may print a cache rebuild message; stdout stays clean for readjson)
        wmi = win32com.client.GetObject("winmgmts:")
        startup = wmi.Get("Win32_ProcessStartup").SpawnInstance_(); startup.ShowWindow = 0
        cls = wmi.Get("Win32_Process"); call = cls.Methods_("Create").InParameters.SpawnInstance_()
        script = base64.b64encode(args[2].encode()).decode()  # one argument without quotes or line breaks
        call.CommandLine = subprocess.list2cmdline([args[0], "-c", "import base64,sys;exec(base64.b64decode(sys.argv.pop(1)))", script] + args[3:])
        call.ProcessStartupInformation = startup
        return cls.ExecMethod_("Create", call).ReturnValue == 0
    except Exception: return False

def stop_office_later(info):
    """After a conversion: a process of its own stops the instance in OFFICE_GRACE seconds if it is still running (_REAP_SCRIPT).
    Not when the instance is not known exactly: a process that may be someone else's is left alone."""
    if not info or not info.get("exact") or OFFICE_GRACE < 0: return
    args = [sys.executable, "-c", _REAP_SCRIPT, json.dumps(info), str(OFFICE_GRACE)]
    if sys.platform == "win32" and start_outside(args + [OFFICE_MARKS]): return  # outside the harness's job and process tree
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    for flags in (0x09000200, 0x08000200):  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP, first with CREATE_BREAKAWAY_FROM_JOB:
        try: subprocess.Popen(args, creationflags=flags, **kw); return  # outside the harness's job, which may end with the tool call
        except OSError: continue

def kill_tree(pid):
    """Kill a process and every process it started, as pi's bash tool does (killProcessTree, pi's utils/shell.ts)."""
    if sys.platform == "win32":
        subprocess.run([os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe"), "/F", "/T", "/PID", str(pid)], capture_output=True, creationflags=NO_WINDOW)
    else:
        try: os.killpg(pid, 9)
        except OSError:
            try: os.kill(pid, 9)
            except OSError: pass

def run_tree(args, timeout):
    """Run a converter; on timeout kill its whole process tree and raise TimeoutExpired. subprocess.run kills only the
    direct child, and then waits for output pipes that the child's own children (soffice.bin, a script's programs) hold."""
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=sys.platform != "win32", creationflags=NO_WINDOW)
    try: out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(p.pid); p.communicate(); raise
    if p.returncode: raise subprocess.CalledProcessError(p.returncode, args, out, err)

def office_convert(src, out_file, target, renderer=None, slides=()):
    """Run the renderer once: target "pdf" (a presentation's page images), "pptx" or, with LibreOffice alone, "xlsx" (conversion).
    Returns the output path or None.
    slides, for PowerPoint's PDF: runs [(first, last)] of slides to export alone; the output is then a list of files, one per run,
    or the path of the whole deck when PowerPoint would not export them alone."""
    if Path(out_file).exists(): return str(out_file)
    r = renderer or detect_renderer()
    if not r: return None
    tmp = part_path(out_file); pid_file = tmp.with_suffix(".pid")  # Office writes to tmp; the file is moved into place when complete
    try:
        if r == "office":
            run_tree([sys.executable, "-c", _COM_SCRIPT, str(src), str(tmp), target, str(pid_file), ",".join(f"{a}-{b}" for a, b in slides)], TIMEOUT)
            stop_office_later(office_started(pid_file))  # PowerPoint stays running after Quit
            if slides and not tmp.exists(): return [f"{tmp}.{a}.pdf" for a, _ in slides]  # office_to_pdf removes them
            for f in tmp.parent.glob(tmp.name + ".*.pdf"): f.unlink()
        else:
            exe = r.split(":", 1)[1]; outdir = tmp.with_suffix("")  # LibreOffice names its output after the source: a folder of its own
            run_tree([exe, "--headless", "--convert-to", target, "--outdir", str(outdir), str(src)], TIMEOUT)
            (outdir / (Path(src).stem + "." + target)).replace(tmp); shutil.rmtree(outdir, ignore_errors=True)
        return str(put(tmp, out_file)) if tmp.exists() else None
    except Exception as e:
        if isinstance(e, subprocess.TimeoutExpired) and target == "pdf" and complete_pdf(tmp):  # finished, then hung on exit
            sys.stderr.write(f"[xread] pdf via {r.split(':')[0]}: finished, then stopped after {TIMEOUT} s; kept\n")
            stop_office_now(office_started(pid_file))
            return str(put(tmp, out_file))
        for f in (tmp, *tmp.parent.glob(tmp.name + ".*.pdf")): f.unlink(missing_ok=True)
        stop_office_now(office_started(pid_file))  # the Office process this run started: hung (timeout) or failed; do not leave it running
        sys.stderr.write(f"[xread] {target} via {r.split(':')[0]} failed: {type(e).__name__}\n")
        if isinstance(e, subprocess.TimeoutExpired) and target != "pdf":  # no text without the conversion
            raise Unreadable(f"{Path(src).name}: converting it to .{target} took longer than {TIMEOUT} s and was stopped; ask the user to save it as .{target} or PDF, then read that.")
        return None  # a PDF export only adds page images: the result keeps its text
    finally:
        pid_file.unlink(missing_ok=True)

def complete_pdf(path):
    """True when a PDF file ends with its %%EOF marker (in the last 1 KB), as a finished export does."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2); n = f.tell(); f.seek(max(0, n - 1024)); return n > 0 and b"%%EOF" in f.read()
    except OSError: return False

def office_to_pdf(src, out_pdf, slides=(), total=0):
    """Export a PowerPoint file to PDF once; the PDF is the source of page images. Returns the PDF path or None. slides: the numbers
    of those to export alone; the PDF, slides.pdf beside out_pdf, then has the deck's total of pages, the others blank, so
    that a slide's page has the number it has in the whole export."""
    if not slides: return office_convert(src, out_pdf, "pdf")
    runs = runs_of(sorted(set(slides))); files = office_convert(src, out_pdf, "pdf", slides=runs)
    if not isinstance(files, list): return files
    import pypdfium2
    dst = Path(out_pdf).with_name("slides.pdf"); doc = pypdfium2.PdfDocument.new(); parts = [pypdfium2.PdfDocument(f) for f in files]
    try:
        w, h = parts[0][0].get_size(); n = 1
        for (a, b), part in zip(runs, parts):
            for _ in range(n, a): doc.new_page(w, h)
            doc.import_pages(part); n = b + 1
        for _ in range(n, total + 1): doc.new_page(w, h)
        doc.save(str(part_path(dst))); whole = len(doc) == total
    finally:
        for d in (*parts, doc): d.close()
        for f in files: Path(f).unlink(missing_ok=True)
    if whole: return str(put(part_path(dst), dst))
    part_path(dst).unlink(missing_ok=True); return office_convert(src, out_pdf, "pdf")  # not one page per slide: the whole deck tells which is which

# ----------------------------------------------------------------------------- routing: file family from content
class Unreadable(Exception):
    """A file xread cannot read; the message is one line for the model (what it is, and what to do instead). failed: whose
    failure it is, when the step in which it was raised does not tell (answer)."""
    def __init__(self, message, failed=None): super().__init__(message); self.failed = failed

class HandedBack(Unreadable):
    """A kind of file xread leaves to the harness's own means; the message says how the model reads it itself."""

# Word files are left to the harness: sniff names them (family WORD), so that leave_to_harness can answer with one line; no
# pipeline reads them.
WORD, SHEET, SLIDES = "docx", "xlsx", "pptx"  # families, named after their modern file type; SHEET and SLIDES have pipelines
OLE2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"   # legacy Office container (.doc .xls .ppt), also Outlook .msg
OOXML_EXT = {".docx", ".docm", ".dotx", ".dotm", ".xlsx", ".xlsm", ".xltx", ".xltm", ".pptx", ".pptm", ".potx", ".potm", ".ppsx", ".ppsm"}  # in an OLE2 container: encrypted
STANDARD_CT = {  # OOXML variants whose libraries refuse the declared main type -> the standard type with the same XML inside
    "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml": "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
    "application/vnd.openxmlformats-officedocument.presentationml.slideshow.main+xml": "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
    "application/vnd.ms-powerpoint.template.macroEnabled.main+xml": "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
    "application/vnd.ms-powerpoint.slideshow.macroEnabled.main+xml": "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
}

def sniff(path):
    """(pipeline, detail) from the file's first bytes; the extension only splits formats that share a container.
    Pipelines: pdf, xlsx, pptx (own parsers); convert (to xlsx/pptx first); html, mht, epub, ipynb, tiff, text; image (pi's
    own read shows it); unreadable. A Word file is named as docx, or convert with family docx: leave_to_harness answers it."""
    p = Path(path); ext = p.suffix.lower()
    with open(p, "rb") as f: head = f.read(8192)
    if not head: raise Unreadable(f"{p.name} is empty (0 bytes); check that the path is right and that the file has finished saving.")
    if b"%PDF-" in head[:1024]: return "pdf", None
    if head.startswith(b"PK"):
        try: z = zipfile.ZipFile(p); names = set(z.namelist())
        except zipfile.BadZipFile: raise Unreadable(f"{p.name} looks like a ZIP-based file (Office or EPUB) but is damaged; ask the user for an undamaged copy.")
        if "[Content_Types].xml" in names:
            if "word/document.xml" in names: return WORD, None
            if "xl/workbook.xml" in names: return SHEET, None
            if "xl/workbook.bin" in names: return "convert", SHEET  # .xlsb
            if "ppt/presentation.xml" in names: return SLIDES, None
        mt = z.read("mimetype").decode("ascii", "ignore").strip() if "mimetype" in names else ""
        if not mt and "META-INF/manifest.xml" in names and "content.xml" in names:  # an OpenDocument file by a program that leaves that entry out (Google Sheets)
            root = re.search(r'<manifest:file-entry\b[^>]*full-path="/"[^>]*>', z.read("META-INF/manifest.xml").decode("utf8", "ignore")); kind = re.search(r'media-type="([^"]+)"', root.group(0)) if root else None
            mt = kind.group(1) if kind else ""
        if mt == "application/epub+zip": return "epub", None
        iwork = {".pages": WORD, ".numbers": SHEET, ".key": SLIDES}.get(ext)
        if iwork and any(n.startswith("Index/") for n in names):  # Apple iWork: only LibreOffice can convert it
            if find_soffice(): return "convert-lo", iwork
            raise Unreadable(f"{p.name} is an Apple iWork file; LibreOffice is needed to convert it. Export it to PDF or Office format from Pages, Numbers or Keynote, then read that.")
        for kind, fam in (("text", WORD), ("spreadsheet", SHEET), ("presentation", SLIDES)):
            if mt.startswith(f"application/vnd.oasis.opendocument.{kind}"): return "convert", fam  # .odt .ods .odp
        if "META-INF/manifest.xml" in names and b"encryption-data" in z.read("META-INF/manifest.xml"): raise Unreadable(f"{p.name} is password-protected; ask the user for a copy without a password.")
        raise Unreadable(f"{p.name} is a ZIP archive ({len(names)} entries), not a document; extract it and read the files inside.")
    if head.startswith(OLE2):
        fam = {".doc": WORD, ".dot": WORD, ".xls": SHEET, ".xlt": SHEET, ".ppt": SLIDES, ".pps": SLIDES, ".pot": SLIDES}.get(ext)
        if fam: return "convert", fam
        if ext in OOXML_EXT or ext == ".xlsb": raise Unreadable(f"{p.name} is a password-protected Office file; ask the user for a copy without a password.")
        if ext == ".msg": raise Unreadable(f"{p.name} is an Outlook message (.msg); save it as .eml or PDF from Outlook, then read that.")
        raise Unreadable(f"{p.name} is a legacy Office container of unknown type; open and save it as .docx, .xlsx or .pptx.")
    if head.startswith(b"{\\rtf"): return "convert", WORD
    if head[:4] in (b"II*\x00", b"MM\x00*"): return "tiff", None
    if head[:8] == b"\x89PNG\r\n\x1a\n" or head[:3] == b"\xff\xd8\xff" or head[:6] in (b"GIF87a", b"GIF89a") or head[:2] == b"BM" or (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
        return "image", None
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"msf1", b"avif"):
        raise Unreadable(f"{p.name} is a HEIC/AVIF photo; no decoder is installed. Convert it to PNG or JPEG first.")
    text = None
    for enc in (("utf-16",) if head[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8",)):
        try: text = head.decode(enc)
        except UnicodeDecodeError:
            try: text = head[:-3].decode(enc)  # a multi-byte character cut at the 8 KB boundary
            except UnicodeDecodeError: text = None
    if text is None and not re.search(rb"[\x00-\x08\x0e-\x1a\x1c-\x1f]", head): text = head.decode("latin-1")  # text in another encoding: decoded() reads it
    if text is None or "\x00" in text:
        raise Unreadable(f"{p.name} is a binary file xread does not read (not a document, image or text); if it should be a document, ask the user to export it to PDF.")
    low = text.lstrip()[:4096].lower()
    if ext in (".mht", ".mhtml") or (low.startswith("mime-version") and "multipart/related" in low): return "mht", None
    if ext in (".html", ".htm", ".xhtml") or low.startswith(("<!doctype html", "<html")): return "html", None
    if ext == ".ipynb": return "ipynb", None
    return "text", None

def damage_line(e, name, pipe):
    """The one line for an exception that means the file itself is damaged or password-protected, else None (then it is
    an error in xread)."""
    first = (str(e).splitlines() or [""])[0]
    if type(e).__name__ == "PdfiumError":
        if "password" in first.lower(): return f"{name} is password-protected; ask the user for a copy without a password."
        detail = re.search(r"\((PDFium: [^)]*)\)", first)
        return f"{name} is a damaged PDF ({detail.group(1) if detail else first}); ask the user for an undamaged copy, or to open it in a PDF viewer and save it again."
    if isinstance(e, zipfile.BadZipFile) or (isinstance(e, KeyError) and "no item named" in first) or \
            type(e).__name__ in ("XMLSyntaxError", "PackageNotFoundError", "InvalidFileException", "ParseError"):
        kind = {SHEET: "Excel ", SLIDES: "PowerPoint ", "epub": "EPUB "}.get(pipe, "")
        return f"{name} is a damaged {kind}file ({type(e).__name__}); ask the user for an undamaged copy, or to open it and save it again."
    return None

def error_line(name, e):
    """One line for the model when xread itself fails: no traceback, no local paths, and what to do instead."""
    if isinstance(e, FileNotFoundError): return f"{name} was not found: there is no file at that path. Check the file name and folder."
    first = re.sub(r"[A-Za-z]:[\\/][^'\"\s]*|\\\\[^'\"\s]+|(?<![\w.])/(?:[^/'\"\s]+/)+[^/'\"\s]*", "<path>", (str(e).splitlines() or [""])[0])[:200]
    return (f"{name} could not be read because of an error in xread ({type(e).__name__}" + (f": {first}" if first else "")
            + "). Do not retry; read the file another way or tell the user.")

def log_error(name):
    """Append the current exception's traceback to <cache>/errors.log, for whoever debugs it (the model gets one line)."""
    import traceback
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        with open(CACHE / "errors.log", "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] engine {VERSION}: {name}\n{traceback.format_exc()}\n")
    except OSError: pass

def as_standard_ooxml(path, out):
    """python-pptx refuses template, show and macro variants by their declared type; the XML inside is the same.
    Returns the file itself, or a copy in the cache whose [Content_Types].xml declares the standard type."""
    z = zipfile.ZipFile(path); ct = z.read("[Content_Types].xml").decode("utf-8")
    hit = [v for v in STANDARD_CT if v in ct]
    if not hit: return Path(path)
    dst = Path(out) / "standard.pptx"
    if not dst.exists():
        with zipfile.ZipFile(part_path(dst), "w", zipfile.ZIP_DEFLATED) as w:
            for item in z.infolist():
                data = z.read(item.filename)
                if item.filename == "[Content_Types].xml":
                    for v in hit: data = data.replace(v.encode(), STANDARD_CT[v].encode())
                w.writestr(item, data)
        put(part_path(dst), dst)
    return dst

def media_png(z, part, out, write=True):
    """Write a picture stored in a ZIP document (e.g. xl/media/image1.png) to <cache>/media/<name>.png; return (relative path, WxH);
    (what it is, "") for a vector picture and for one that cannot be decoded; None for none, or one too small to matter.
    write=False: the answer without the file (a presentation: write_pictures makes it when a result names it)."""
    from PIL import Image
    if not part or part not in z.namelist(): return None
    name = attr(Path(part).name)
    try:
        data = z.read(part)
        if part.lower().endswith((".emf", ".wmf", ".svg", ".svm")) or data[:6] == b"VCLMTF": return (f"(vector picture {name}, not converted)", "")
        img = Image.open(io.BytesIO(data))
        if min(img.size) < MIN_EMBEDDED_PX: return None
        dst = Path(out) / "media" / (Path(part).stem + ".png")
        if write and not dst.exists(): save_png(img, dst, 2000)
        return (dst.relative_to(out).as_posix(), f"{img.size[0]}x{img.size[1]}")
    except Exception:
        return (f"(picture {name}, not readable)", "")

def write_pictures(meta, r):
    """The stored pictures that this result of a presentation names, written as PNG: all of them when the result points to the full text in the cache folder. The line of one that cannot be decoded says so."""
    parts = {f: p for u in meta["units"] for f, p in (u.get("pictures") or {}).items()}; cache = Path(meta["cache"])
    every = 'cut="yes; the full text is in the cache folder"' in r["text"] or "<text-file " in r["text"]
    need = [f for f in parts if (every or f'<embedded-image file="{f}"' in r["text"]) and not (cache / f).exists()]
    if not need: return
    with zipfile.ZipFile(meta["deck"]) as z, helpers() as pool:
        for f, m in zip(need, pool.map(lambda f: media_png(z, parts[f], cache), need)):
            if not m[1]: r["text"] = re.sub(rf'<embedded-image file="{re.escape(f)}"[^>]*/>', lambda _: str(embedded_el(m)), r["text"])

def embedded_el(m, anchor=None):
    return Element(f'<embedded-image file="{m[0]}"' + (f' size="{m[1]}"' if m[1] else "") + (f' anchor="{anchor}"' if anchor else "") + "/>")

def rels(z, part):
    """Relationship id -> target part path (normalized) for an OOXML part."""
    p = Path(part); rp = (p.parent / "_rels" / (p.name + ".rels")).as_posix()
    if rp not in z.namelist(): return {}
    out = {}
    for el in re.findall(r"<Relationship\b[^>]*>", z.read(rp).decode("utf8", "ignore")):
        rid = re.search(r'\bId="([^"]+)"', el); target = re.search(r'\bTarget="([^"]+)"', el)
        if not rid or not target or 'TargetMode="External"' in el: continue
        t = target.group(1)
        full = t.lstrip("/") if t.startswith("/") else (p.parent / t).as_posix()
        out[rid.group(1)] = os.path.normpath(full).replace("\\", "/")
    return out

NS = r"(?:\w+:)?"  # XML element prefix may be absent (openpyxl writes default namespaces) or c:/xdr:/a: (Office)

def X(name):
    return rf"<{NS}{name}\b[^>]*>"

def chart_element(z, part, anchor=None):
    """<chart> element as unit pieces: series names and values read from the chart XML (cached values when stored, else
    the cell range). The names and values are the document's own text."""
    x = z.read(part).decode("utf8", "ignore"); lines = []
    title = re.search(X("title") + rf".*?<{NS}t>([^<]*)</{NS}t>", x, re.S)
    for ser in re.findall(X("ser") + rf"(.*?)</{NS}ser>", x, re.S):
        name = re.search(X("tx") + rf".*?<{NS}v>([^<]*)</{NS}v>", ser, re.S) or re.search(X("tx") + rf".*?<{NS}f>([^<]*)</{NS}f>", ser, re.S)
        cat = re.search(X("cat") + rf"(.*?)</{NS}cat>", ser, re.S); val = re.search(X("val") + rf"(.*?)</{NS}val>", ser, re.S)
        cv = re.findall(rf"<{NS}v>([^<]*)</{NS}v>", cat.group(1)) if cat else []
        vv = re.findall(rf"<{NS}v>([^<]*)</{NS}v>", val.group(1)) if val else []
        vref = re.search(rf"<{NS}f>([^<]*)</{NS}f>", val.group(1)) if val else None
        if vv: data = ", ".join(f"{c}={v}" for c, v in zip(cv, vv)) if cv else ", ".join(vv)
        else: data = f"values in {vref.group(1)}" if vref else "no values stored"
        lines.append(f'series "{name.group(1) if name else ""}": {data}')
    a = (f' title="{attr(title.group(1))}"' if title else "") + (f' anchor="{anchor}"' if anchor else "")
    return [Element(f'<chart part="{Path(part).name}"{a}>'), "\n".join(lines), Element("</chart>")]

# ----------------------------------------------------------------------------- normalizers
# A unit is {"id", "kind": page|slide|sheet|section|cell|document, "n", "title", "text", ...}; "text" is document content only.
def shown_box(page, l, b, r, t):
    """A box in PDF page space as fractions [x0, y0, x1, y1] of the page as displayed (after /Rotate, origin top-left).
    The page image and every crop of it use this one frame."""
    import ctypes
    import pypdfium2.raw as raw
    W = H = 100000; xs, ys = [], []  # fractions do not depend on the device size pdfium maps the displayed page onto
    for x, y in ((l, b), (l, t), (r, b), (r, t)):  # pdfium maps each corner through the page's rotation and crop box
        dx, dy = ctypes.c_int(), ctypes.c_int()
        raw.FPDF_PageToDevice(page.raw, 0, 0, W, H, 0, x, y, dx, dy); xs.append(dx.value / W); ys.append(dy.value / H)
    return [round(min(max(v, 0.0), 1.0), 5) for v in (min(xs), min(ys), max(xs), max(ys))]

def placed(page, kinds):
    """(raw object handle, kind, (left, bottom, right, top) in PDF page space, scale) for each page object of the given
    kinds (raw.FPDF_PAGEOBJ_*), also those inside form XObjects (two levels deep), whose bounds pdfium gives in the form's
    own space; scale = how much the enclosing forms enlarge the object (1 on the page itself). Uses pdfium's raw API: a
    scanned page holds hundreds of text objects, and a Python wrapper for each one tripled the conversion time of a
    261-page scan."""
    import ctypes
    import pypdfium2.raw as raw
    l, b, r, t = (ctypes.c_float() for _ in range(4))

    def walk(count, get, forms):  # forms: FS_MATRIX of each form that holds these objects, outermost first
        for i in range(count):
            h = get(i); kind = raw.FPDFPageObj_GetType(h)
            if kind == raw.FPDF_PAGEOBJ_FORM and len(forms) < 2:
                m = raw.FS_MATRIX(); raw.FPDFPageObj_GetMatrix(h, m)
                yield from walk(raw.FPDFFormObj_CountObjects(h), lambda j, h=h: raw.FPDFFormObj_GetObject(h, j), forms + [m])
            if kind not in kinds or not raw.FPDFPageObj_GetBounds(h, l, b, r, t): continue  # no bounds: draws nothing
            box = (l.value, b.value, r.value, t.value); scale = 1.0
            if forms:
                pts = [(box[0], box[1]), (box[0], box[3]), (box[2], box[1]), (box[2], box[3])]
                for m in reversed(forms):
                    pts = [(m.a * x + m.c * y + m.e, m.b * x + m.d * y + m.f) for x, y in pts]; scale *= abs(m.a * m.d - m.b * m.c) ** 0.5
                xs, ys = [x for x, _ in pts], [y for _, y in pts]; box = (min(xs), min(ys), max(xs), max(ys))
            yield h, kind, box, scale
    yield from walk(raw.FPDFPage_CountObjects(page.raw), lambda i: raw.FPDFPage_GetObject(page.raw, i), [])

INVISIBLE_MODES = (3, 7)  # PDF text render modes that draw nothing (7 also clips)

HIDDEN_MIN_PT = 2.0  # text whose font is smaller than this on the page (points) is hidden print

def same_colour(page, objs):
    """The text objects among objs (handle, box in page space) whose drawing changes no pixel of the page: the page is
    rendered with them and without them (render mode set to invisible for a moment), and no colour channel within an
    object's box differs by 32 of 255 or more. White text on white is caught; white text on a dark band is not."""
    import pypdfium2.raw as raw
    from PIL import ImageChops
    if not objs: return []
    modes = [raw.FPDFTextObj_GetTextRenderMode(h) for h, _ in objs]
    with_text = page.render(scale=1).to_pil()
    for h, _ in objs: raw.FPDFTextObj_SetTextRenderMode(h, 3)
    without = page.render(scale=1).to_pil()
    for (h, _), m in zip(objs, modes): raw.FPDFTextObj_SetTextRenderMode(h, m)
    W, H = with_text.size; out = []
    for h, box in objs:
        x0, y0, x1, y1 = shown_box(page, *box)
        px = (int(x0 * W), int(y0 * H), max(int(x0 * W) + 1, int(x1 * W + 0.999)), max(int(y0 * H) + 1, int(y1 * H + 0.999)))
        if max(hi for _, hi in ImageChops.difference(with_text.crop(px), without.crop(px)).getextrema()) < 32: out.append(h)
    return out

def page_text(page, texts, pictures, check=True):
    """A PDF page's text as unit pieces, its text layer, and whether pale text is left unchecked (check=False: see check_pages). texts: (handle, box in page space, scale of the enclosing
    forms) of the page's text objects; pictures: (handle, box in page space).
    Text layer "ocr": most of the page's text is drawn invisible over a picture, as a scanner's OCR layer is
    (passed through and labelled). "Most" is by the area of the text objects' boxes, so a few
    lines of body text outweigh many small OCR'd words in a figure.
    Text that a reader of the page cannot see is wrapped in <hidden-text reason="...">, the first reason that applies:
      outside the page                   the text object, or a character of one that crosses the edge, lies wholly
                                         outside the crop box
      drawn invisible (over a picture)   render mode 3 or 7, other than the OCR layer of an OCR page
      under 2 pt                         font size x the text's own matrix x the enclosing forms (any rotation)
      same colour as the background      white, pale or transparent text whose drawing changes no pixel (same_colour)
    Characters are read one by one only on pages that hold hidden text or text crossing the page's edge."""
    import ctypes
    import pypdfium2.raw as raw
    tp = page.get_textpage(); addr = lambda h: ctypes.cast(h, ctypes.c_void_p).value
    area = lambda l, b, r, t: max(r - l, 0) * max(t - b, 0)
    cl, cb, cr, ct = page.get_cropbox()
    meets = lambda l, b, r, t: r >= cl and l <= cr and t >= cb and b <= ct
    within = lambda l, b, r, t: l >= cl and r <= cr and b >= cb and t <= ct
    objs = [(addr(h), h, box, scale, raw.FPDFTextObj_GetTextRenderMode(h) in INVISIBLE_MODES) for h, box, scale in texts]
    on_picture = {a for a, _, (l, b, r, t), _, inv in objs
                  if inv and any(pl <= (l + r) / 2 <= pr and pb <= (b + t) / 2 <= pt for _, (pl, pb, pr, pt) in pictures)}
    total = sum(area(*box) for _, _, box, _, _ in objs)
    layer = "ocr" if total and 2 * sum(area(*box) for a, _, box, _, _ in objs if a in on_picture) > total else None
    reasons, pale, crossing = {}, [], set()  # reasons: text object -> why it is hidden
    for a, h, box, scale, inv in objs:
        if not meets(*box): reasons[a] = "outside the page"; continue
        if layer and a in on_picture: continue  # the page's OCR layer: labelled as a whole by text-layer="ocr"
        if not within(*box): crossing.add(a)
        if inv: reasons[a] = "drawn invisible over a picture" if a in on_picture else "drawn invisible"; continue
        size, m = ctypes.c_float(), raw.FS_MATRIX()
        if raw.FPDFTextObj_GetFontSize(h, size) and raw.FPDFPageObj_GetMatrix(h, m) and size.value * abs(m.a * m.d - m.b * m.c) ** 0.5 * scale < HIDDEN_MIN_PT:
            reasons[a] = "under 2 pt"; continue
        r_, g_, b_, a_ = (ctypes.c_uint() for _ in range(4))
        if raw.FPDFPageObj_GetFillColor(h, r_, g_, b_, a_) and (a_.value <= 25 or min(r_.value, g_.value, b_.value) >= 200): pale.append((h, box))
    for h in same_colour(page, pale) if check else (): reasons[addr(h)] = "same colour as the background"
    left = bool(pale) and not check
    if not reasons and not crossing:
        return [tp.get_text_range().replace("\r\n", "\n").strip()], layer, left

    # one reason (or None) per character; pdfium's generated spaces and line breaks join a run only inside it
    n = tp.count_chars(); why = [None] * n; generated = [False] * n; rect = raw.FS_RECTF()
    for i in range(n):
        if raw.FPDFText_IsGenerated(tp.raw, i) == 1: generated[i] = True; continue
        obj = addr(raw.FPDFText_GetTextObject(tp.raw, i))
        if obj in reasons: why[i] = reasons[obj]
        elif obj in crossing and raw.FPDFText_GetLooseCharBox(tp.raw, i, rect) and not meets(rect.left, rect.bottom, rect.right, rect.top):
            why[i] = "outside the page"
    before, after, last = [None] * n, [None] * n, None
    for i in range(n):
        before[i] = last
        if not generated[i]: last = why[i]
    last = None
    for i in range(n - 1, -1, -1):
        after[i] = last
        if not generated[i]: last = why[i]
    for i in range(n):
        if generated[i]: why[i] = before[i] if before[i] == after[i] else None
    parts, start = [], 0
    for i in range(1, n + 1):
        if i < n and why[i] == why[start]: continue
        s = tp.get_text_range(start, i - start).replace("\r\n", "\n").strip()
        if s and why[start]: parts += [Element(f'<hidden-text reason="{why[start]}">'), s, Element("</hidden-text>")]
        elif s: parts.append(s)
        start = i
    return parts, layer, left

def pdf_page_text(page, objs, check=True):
    """page_text of the page objects that placed() found."""
    import pypdfium2.raw as raw
    return page_text(page, [(h, box, s) for h, kind, box, s in objs if kind == raw.FPDF_PAGEOBJ_TEXT],
                     [(h, box) for h, kind, box, _ in objs if kind == raw.FPDF_PAGEOBJ_IMAGE], check)

def check_pages(meta, ids):
    """Before a result returns the text of these pages: the check for text in the colour of its background (same_colour), on
    the pages that hold pale text and were not checked yet ("pale": true). It draws a page twice, so it is not part of the
    first read of the whole file: there it was 33.7 of 35.1 s on a 76 MB PDF, for an outline.
    Brings meta and the entry up to date; each page is checked once."""
    due = lambda units: [u for u in units if u.get("pale") and u["id"] in ids]
    if not due(meta["units"]): return
    import pypdfium2.raw as raw
    out = Path(meta["cache"])
    with EntryLock(out):
        entry = json.loads((out / "meta.json").read_text(encoding="utf-8")); todo = due(entry["units"])  # another process may have checked some
        if todo:
            texts = unit_texts(meta); doc = open_pdf(meta["page_pdf"])
            for u in todo:
                page = doc[u["n"] - 1]
                texts[u["id"]], _ = unit_text(pdf_page_text(page, list(placed(page, (raw.FPDF_PAGEOBJ_IMAGE, raw.FPDF_PAGEOBJ_TEXT))))[0])
                u["chars"] = len(texts[u["id"]]); del u["pale"]
            write_units(out, entry["units"], texts, {u["id"] for u in todo})
            entry["chars"] = sum(u["chars"] for u in entry["units"])
            write_text(out / "meta.json", json.dumps(entry, ensure_ascii=False, indent=1))
            trace(f"checked for text in the colour of its background: {id_ranges(todo)}")
    meta |= {"units": entry["units"], "chars": entry["chars"]}

def normalize_pdf(path, out):
    import ctypes
    import pypdfium2.raw as raw
    units = []
    for i, page in every_page(str(path)):
        objs = list(placed(page, (raw.FPDF_PAGEOBJ_IMAGE, raw.FPDF_PAGEOBJ_TEXT)))  # one pass over the page
        pictures = [(h, box) for h, kind, box, _ in objs if kind == raw.FPDF_PAGEOBJ_IMAGE]
        parts, layer, pale = pdf_page_text(page, objs, check=False)
        W, H = page.get_size(); imgs = []  # pdfium reports the size as displayed, after /Rotate
        for k, (h, (l, b, r, tp)) in enumerate(pictures, 1):
            try:
                pw, ph = ctypes.c_uint(), ctypes.c_uint()
                if raw.FPDFImageObj_GetImagePixelSize(h, pw, ph): w_px, h_px = pw.value, ph.value
                else: w_px, h_px = int(r - l), int(tp - b)
                if min(w_px, h_px) < MIN_EMBEDDED_PX: continue
                box = shown_box(page, l, b, r, tp); bw, bh = (box[2] - box[0]) * W, (box[3] - box[1]) * H
                if (bw - bh) * (w_px - h_px) < 0: w_px, h_px = h_px, w_px  # drawn turned by 90 degrees: state the size as shown
                imgs.append({"k": k, "size": f"{w_px}x{h_px}", "covers": f"{round(100 * (r - l) * (tp - b) / (W * H))}%", "box": box})
            except Exception: continue
        units.append({"id": f"p{i+1}", "kind": "page", "n": i + 1, "title": "", "parts": parts, "pdf_images": imgs}
                     | ({"text_layer": layer} if layer else {}) | ({"pale": True} if pale else {}))  # pale: see check_pages
    return units, {"page_pdf": str(path)}

def pdf_embedded(meta, unit):
    """Save a PDF page's pictures on first use and return their <embedded-image/> elements. Each picture is rendered from
    its area of the page at its own resolution (at most 2000 px), so its own flip and the page's /Rotate come out as the
    page shows them; copying the stored pixels ignored both."""
    out = Path(meta["cache"]); els = []
    if not unit.get("pdf_images"): return els
    doc = open_pdf(meta.get("page_pdf") or meta["source"]); page = doc[unit["n"] - 1]  # page_pdf: the PDF the pages came from (TIFF -> PDF)
    w, h = page.get_size()  # as displayed, after /Rotate
    for im in unit["pdf_images"]:
        rel = f"media/p{unit['n']:03d}-{im['k']}.png"; dst = out / rel
        if not dst.exists():
            x0, y0, x1, y1 = im["box"]
            scale = min(max(int(v) for v in im["size"].split("x")), 2000) / max((x1 - x0) * w, (y1 - y0) * h, 1e-6)
            try: save_png(page.render(scale=scale, crop=(x0 * w, (1 - y1) * h, (1 - x1) * w, y0 * h)).to_pil(), dst, 2000)  # crop: left, bottom, right, top
            except Exception: rel = f"(picture {im['k']}, not readable; see the page image)"
        els.append(f'<embedded-image file="{rel}" size="{im["size"]}" covers="{im["covers"]} of the page"/>')
    return els

def link(text, target):
    """A hyperlink as the text of a unit: [text](target), as pandoc and MarkItDown print it."""
    same = lambda a: a.strip().rstrip("/").lower()
    if not target or not text.strip() or same(text) == same(target): return text  # an address written out is not doubled
    lead, tail = text[:len(text) - len(text.lstrip())], text[len(text.rstrip()):]
    return f"{lead}[{text.strip()}]({target.strip().replace(' ', '%20').replace(')', '%29')}){tail}"

def labelled(marked):
    """One line as a list of pieces from runs marked (text, reason or None): each stretch of runs with a reason is wrapped
    in <hidden-text reason="...">, where it sits."""
    pieces, i = [], 0
    while i < len(marked):
        j = i
        while j < len(marked) and marked[j][1] == marked[i][1]: j += 1
        s = "".join(t for t, _ in marked[i:j])
        if marked[i][1]: pieces += [Element(f'<hidden-text reason="{marked[i][1]}">'), s, Element("</hidden-text>")]
        else: pieces.append(s)
        i = j
    if not isinstance(pieces[0], Element): pieces[0] = pieces[0].lstrip()  # str methods on an Element return a plain str
    if not isinstance(pieces[-1], Element): pieces[-1] = pieces[-1].rstrip()
    return [x for x in pieces if x]

def slide_text(sh, width, height, pale):
    """A text shape's text as unit pieces. The whole shape is labelled when PowerPoint hides it (Selection Pane) or it lies
    wholly outside the slide; a run, when it is under 2 pt or its text is among `pale`: what the slide's page in Office's
    PDF export draws the same colour as what lies under it (export_pale_text). Unlabelled shapes read as before."""
    from pptx.oxml.ns import qn
    from pptx.util import Pt
    text = sh.text_frame.text.strip()
    cnv = sh._element.find(".//" + qn("p:cNvPr"))
    box = (sh.left, sh.top, sh.width, sh.height)
    why = ("hidden in PowerPoint" if cnv is not None and cnv.get("hidden") in ("1", "true") else
           "outside the slide" if None not in box and (box[0] + box[2] <= 0 or box[0] >= width or box[1] + box[3] <= 0 or box[1] >= height) else None)
    if why: return [Element(f'<hidden-text reason="{why}">'), text, Element("</hidden-text>")]
    norm = lambda s: " ".join(s.split())
    def target(r):  # the address a run links to, outside the file
        try:
            h = r._r.rPr.hlinkClick if r._r.rPr is not None else None
            rel = sh.part.rels[h.rId] if h is not None and h.rId else None
            return rel.target_ref if rel is not None and rel.is_external else None
        except Exception: return None
    lines, links = [], False
    for para in sh.text_frame.paragraphs:
        marked = [(r.text, "under 2 pt" if r.font.size is not None and r.font.size < Pt(2) else
                   "same colour as the background" if len(norm(r.text)) >= 4 and any(norm(r.text) in p for p in pale) else None, target(r))
                  for r in para.runs]
        linked = any(t and not w for _, w, t in marked); links = links or linked
        marked = [(link(x, t) if t and not w else x, w) for x, w, t in marked]
        lines.append(labelled(marked) if any(w for _, w in marked) else "".join(x for x, _ in marked) if linked else para.text)
    if not any(isinstance(ln, list) for ln in lines): return ["\n".join(lines).strip() if links else text]
    while lines and lines[0] == "": lines.pop(0)
    while lines and lines[-1] == "": lines.pop()
    return lines

def export_pale_text(pdf, pages):
    """{page number: [text the page draws the same colour as what lies under it]} for pages of a PDF export, by the PDF
    rules (page_text, same_colour), whitespace collapsed."""
    import pypdfium2.raw as raw
    doc = open_pdf(pdf); out = {}
    for n in pages:
        page = doc[n - 1]; objs = list(placed(page, (raw.FPDF_PAGEOBJ_IMAGE, raw.FPDF_PAGEOBJ_TEXT)))
        parts = pdf_page_text(page, objs)[0]
        out[n] = [" ".join(parts[i + 1].split()) for i in range(len(parts) - 1)
                  if isinstance(parts[i], Element) and 'reason="same colour as the background"' in parts[i]]
    return out

def normalize_pptx(path, out, only=None, pale=None):
    """The slides' text. Its export to PDF comes when a result needs it (add_export): no page images yet, and text in the
    colour of its background is not labelled, because that label is read from the export's pages. add_export asks for the slides
    that have such text once more: only {slide numbers}, pale {slide number: its texts}."""
    from pptx import Presentation
    prs = Presentation(str(path)); z = zipfile.ZipFile(path); slides = [(i, s) for i, s in enumerate(prs.slides, 1) if not only or i in only]
    units = [{"id": f"s{i}", "kind": "slide", "n": i} | ({"hidden": True} if s._element.get("show") in ("0", "false") else {})  # hidden: not in a slide show
             for i, s in slides]
    for u, (_, s) in zip(units, slides):
        head = s.shapes.title; head = head if head is not None and head.has_text_frame else None  # a picture can fill the title's place
        title = head.text.strip() if head is not None else ""; parts = [f"# {title}"] if title else []; pictures = {}
        srels = rels(z, s.part.partname.lstrip("/"))
        for sh in s.shapes:
            if head is not None and sh == head: continue
            if sh.has_text_frame and sh.text_frame.text.strip(): parts += slide_text(sh, prs.slide_width, prs.slide_height, (pale or {}).get(u["n"], []))
            if getattr(sh, "has_table", False) and sh.has_table: parts += gfm([[c.text for c in r.cells] for r in sh.table.rows])
            if getattr(sh, "has_chart", False) and sh.has_chart: parts += chart_element(z, sh.chart.part.partname.lstrip("/"))
            if sh.shape_type == 13:
                rid = re.search(r'r:embed="([^"]+)"', sh._element.xml)
                part = srels.get(rid.group(1)) if rid else None; m = media_png(z, part, out, write=False)
                if m: parts.append(embedded_el(m))
                if m and m[1]: pictures[m[0]] = part
        if s.has_notes_slide and s.notes_slide.notes_text_frame.text.strip():
            parts += [Element("<speaker-notes>"), s.notes_slide.notes_text_frame.text.strip(), Element("</speaker-notes>")]
        u |= {"title": title, "parts": parts} | ({"pictures": pictures} if pictures else {})
    return units, {"page_pdf": None, "deck": str(path)}

def slide_pages(units, pdf):
    """Set each slide's page in the PDF export ("page"; None = no page shows it). PowerPoint and LibreOffice leave hidden
    slides out of the export, so page n is not always slide n; when the page count fits neither reading, no slide gets a
    page image rather than a wrong one."""
    pages = len(open_pdf(pdf)); shown = [u for u in units if not u.get("hidden")]
    for u in units: u["page"] = u["n"] if pages == len(units) else None
    if pages != len(units) and pages == len(shown):
        for k, u in enumerate(shown, 1): u["page"] = k

def xlsx_drawings(z, out):
    """sheet part -> list of <embedded-image/> and <chart> elements with their anchor cell (from the drawing XML)."""
    from openpyxl.utils import get_column_letter
    res = {}
    for sheet_part in rels(z, "xl/workbook.xml").values():
        if not sheet_part.startswith("xl/worksheets/"): continue
        els = []
        for drawing in rels(z, sheet_part).values():
            if "/drawings/" not in drawing or drawing not in z.namelist(): continue
            drels = rels(z, drawing); x = z.read(drawing).decode("utf8", "ignore")
            for kind, body in re.findall(rf"<{NS}(twoCellAnchor|oneCellAnchor|absoluteAnchor)\b(.*?)</{NS}\1>", x, re.S):
                fc = re.search(rf"<{NS}from>\s*<{NS}col>(\d+)</{NS}col>.*?<{NS}row>(\d+)</{NS}row>", body, re.S)
                cell = f"{get_column_letter(int(fc.group(1)) + 1)}{int(fc.group(2)) + 1}" if fc else None
                pic = re.search(rf'<{NS}blip\b[^>]*?\b(?:\w+:)?embed="([^"]+)"', body)
                ch = re.search(rf'<{NS}chart\b[^>]*?\b(?:\w+:)?id="([^"]+)"', body)
                if pic:
                    m = media_png(z, drels.get(pic.group(1)), out)
                    if m: els.append(embedded_el(m, cell))
                if ch and drels.get(ch.group(1)) in z.namelist(): els += chart_element(z, drels[ch.group(1)], cell)
        res[sheet_part] = els
    return res

def runs_of(nums):
    """Sorted numbers as runs of neighbours: [3, 5, 6] -> [[3, 3], [5, 6]]."""
    runs = []
    for n in nums:
        if runs and n == runs[-1][1] + 1: runs[-1][1] = n
        else: runs.append([n, n])
    return runs

def spans(nums, name):
    """Sorted numbers as text: [3, 5, 6] -> "3,5-6" (columns by letter: "C,E-F")."""
    return ",".join(name(a) if a == b else f"{name(a)}-{name(b)}" for a, b in runs_of(nums))

def xlsx_sheets(path):
    """The worksheets of an .xlsx, one after another, each read once and row by row with openpyxl's own cell parser: (title, state,
    {row: {column: value}}, {(row, column): "=..."}, merges, hidden rows, hidden columns), as sheet_unit takes them. Not with
    openpyxl's load_workbook, which makes an object for every cell and also reads the charts, comments and pivot tables, once for the
    values and once for the formulas: 64 s and 4 GB for one sheet of 4.5 million cells."""
    from openpyxl.reader.excel import ExcelReader
    from openpyxl.packaging.relationship import RelationshipList, get_dependents, get_rels_path
    from openpyxl.styles.stylesheet import apply_stylesheet
    from openpyxl.utils import range_boundaries
    from openpyxl.worksheet._reader import FORMULA_TAG, WorkSheetParser
    from itertools import product
    on = lambda d, key: d.get(key, "0") not in ("", "0", "f", "false")
    with open(path, "rb") as f:  # a handle, not the path: openpyxl refuses a workbook whose name does not end in .xlsx or .xlsm
        book = ExcelReader(f, data_only=True); book.read_manifest(); book.read_strings(); book.read_workbook(); apply_stylesheet(book.archive, book.wb)
        for sheet, rel in book.parser.find_sheets():
            if rel.target not in book.valid_files or "chartsheet" in rel.Type: continue
            by_row, formulas = {}, {}
            class Parser(WorkSheetParser):
                def parse_cell(self, element):
                    cell = super().parse_cell(element); r, c, v = cell["row"], cell["column"], cell["value"]
                    text = v if element.find(FORMULA_TAG) is None else self.parse_formula(element)
                    if isinstance(text, str) and text.startswith("="): formulas[(r, c)] = text
                    if v not in (None, ""): by_row.setdefault(r, {})[c] = v  # every cell that holds something, and nothing else
            with book.archive.open(rel.target) as xml:
                p = Parser(xml, book.shared_strings, True, book.wb.epoch, book.wb._date_formats, book.wb._timedelta_formats)
                for _ in p.parse(): pass
            merges, corner, links = [], {}, {}
            for m in p.merged_cells.mergeCell if p.merged_cells else []:
                c0, r0, c1, r1 = range_boundaries(m.ref); merges.append((r0, r1, c0))
                for rc in product(range(r0, r1 + 1), range(c0, c1 + 1)):  # only the first cell of a merged range holds a value in Excel
                    if rc != (r0, c0): corner[rc] = (r0, c0); by_row.get(rc[0], {}).pop(rc[1], None); formulas.pop(rc, None)
            where = get_rels_path(rel.target); rels_ = get_dependents(book.archive, where) if where in book.valid_files else RelationshipList()
            for h in p.hyperlinks.hyperlink:  # a cell's link: its address, or "#Sheet!A1" for a place in the workbook
                target = rels_.get(h.id).Target if h.id else h.target; to = (target or "") + (f"#{h.location}" if h.location else "")
                c0, r0, c1, r1 = range_boundaries(h.ref); r0, r1 = r0 or 1, r1 or max(by_row, default=1)
                for r, c in product(range(r0, r1 + 1), range(c0, c1 + 1)):
                    if (r, c) in corner:
                        if (r0, c0) != (r1, c1): continue
                        r, c = corner[r, c]
                    links[r, c] = to, links[r, c][1] if (r, c) in links else target or h.location  # of several links the last counts
            for (r, c), (to, address) in links.items():
                v = by_row.get(r, {}).get(c, address)  # an empty cell shows its link's address
                if v: by_row.setdefault(r, {})[c] = link(str(v), to) if to and str(v).strip() != to else v
            yield (book.wb.create_sheet(sheet.name).title, sheet.state, {r: cs for r, cs in by_row.items() if cs}, formulas, merges,
                   sorted(int(r) for r, d in p.row_dimensions.items() if on(d, "hidden")),  # hidden in Excel: named, cells kept
                   sorted({c for d in p.column_dimensions.values() if on(d, "hidden") for c in range(int(d["min"]), int(d.get("max") or d["min"]) + 1)}))

def normalize_xlsx(path, out):
    # A ceiling that is said, not a silent cut: converting takes about 0.15 s and 2 MB of memory per MB of sheet XML
    # (MSA_M2025_dl.xlsx, 184 MB), so a workbook past the ceiling is handed to the harness's own means.
    with zipfile.ZipFile(path) as zf: mb = sum(i.file_size for i in zf.infolist() if i.filename.startswith("xl/worksheets/")) / 1e6
    if mb > MAX_SHEET_XML_MB:
        raise Unreadable(f"{Path(path).name}: its sheets hold {mb:,.0f} MB of cell data, more than xread converts ({MAX_SHEET_XML_MB:,.0f} MB). "
                         "Read it with a script that streams the rows, for example Python with openpyxl in read-only mode or pandas.")
    z = zipfile.ZipFile(path); drawings = xlsx_drawings(z, out); wb_rels = rels(z, "xl/workbook.xml")
    part_by_name = {}
    for el in re.findall(r"<sheet\b[^>]*>", z.read("xl/workbook.xml").decode("utf8", "ignore")):
        n = re.search(r'\bname="([^"]+)"', el); rid = re.search(r'\br:id="([^"]+)"', el)
        if n and rid: part_by_name[n.group(1).replace("&amp;", "&")] = wb_rels.get(rid.group(1), "")
    units = [sheet_unit(k, title, by_row, merges, formulas, hid_rows, hid_cols, state, drawings.get(part_by_name.get(title, ""), []))
             for k, (title, state, by_row, formulas, merges, hid_rows, hid_cols) in enumerate(xlsx_sheets(path), 1)]
    return units, {"page_pdf": None}

def sheet_unit(k, title, by_row, merges, formulas, hid_rows, hid_cols, state, drawn):
    """One sheet as a unit, from what its reader found; the .xlsx reader and the .xls reader share it, so both kinds of
    workbook come back in one form. by_row: {row: {column: value}}, 1-based; merges: [(first row, last row, first column)];
    formulas: {(row, column): "=..."}; hid_rows, hid_cols: sorted numbers; state: visible, hidden or veryHidden;
    drawn: the sheet's pictures and charts as elements."""
    from openpyxl.utils import get_column_letter
    mark = lambda label, hidden: f"{label} (hidden)" if hidden else label
    merged = 0
    for r0, r1, c0 in merges:  # a merged cell's value stands in its first row only: repeated down the rows it covers
        v = by_row.get(r0, {}).get(c0)
        if v in (None, "") or r1 == r0: continue
        for r in range(r0 + 1, r1 + 1): by_row.setdefault(r, {}).setdefault(c0, f"{v} [merged]"); merged += 1
    for (r, c), f in formulas.items():  # the formula stands with its own cell, not with the repeats
        v = by_row.get(r, {}).get(c); by_row.setdefault(r, {})[c] = f"{'' if v is None else v} [{f}]".strip()
    cols = max((c for cs in by_row.values() for c in cs), default=0)
    def rows():
        yield ["row"] + [mark(get_column_letter(c), c in hid_cols) for c in range(1, cols + 1)]
        for r in sorted(by_row): yield [mark(str(r), r in hid_rows)] + [by_row[r].get(c, "") for c in range(1, cols + 1)]
    attrs = {"range": f"A1:{get_column_letter(cols)}{max(by_row)}" if by_row else "empty",
             "layout": "first column = row number; header row = column letters; [=...] = the cell's formula"}
    if merged: attrs["layout"] += "; [merged] = the value of a merged cell, repeated on the rows it covers"
    if state != "visible": attrs["state"] = state
    if hid_rows: attrs["hidden-rows"] = spans(hid_rows, str)
    if hid_cols: attrs["hidden-cols"] = spans(hid_cols, get_column_letter)
    if hid_rows or hid_cols: attrs["layout"] += "; (hidden) = row or column hidden in Excel"
    return {"id": title, "kind": "sheet", "n": k, "title": title, "parts": gfm(rows(), cols + 1) + drawn, "attrs": attrs}

def xls_records(bk, pos):
    """(record code, data, depth) of an .xls from the record at pos to the end of its run: a sheet's records from the
    sheet's first one, the workbook's own from bk.base. A chart on a sheet is a run of records inside the sheet's: depth
    says how deep the walk is in such runs (1 = the sheet itself)."""
    mem, depth = bk.mem, 0
    while pos + 4 <= len(mem):
        code, size = struct.unpack_from("<HH", mem, pos); data = mem[pos + 4:pos + 4 + size]; pos += 4 + size
        if code in (0x0809, 0x0409, 0x0209, 0x0009): depth += 1  # BOF
        yield code, data, depth
        if code == 0x000A:  # EOF
            depth -= 1
            if depth <= 0: return

def xls_scan(bk, number):
    """What xlrd does not hand out for sheet `number` of an .xls, taken from the sheet's records: (formula cells, shared
    formulas, charts, drawing data). A formula cell is (row, column, tokens, length, where its shared formula stands or None)."""
    cells, shared, last, charts, drawing, in_drawing = [], {}, None, 0, b"", False
    for code, data, depth in xls_records(bk, bk._sh_abs_posn[number]):
        if depth > 1:
            if code == 0x0809 and depth == 2 and data[2:4] == b"\x20\x00": charts += 1
            continue
        in_drawing = code == 0x00EC or (code == 0x003C and in_drawing)  # MSODRAWING and its CONTINUE records
        if in_drawing: drawing += data
        elif code == 0x0006 and len(data) >= 22:  # FORMULA: row, column, format, result, flags, 4 unused bytes, length, tokens
            r, c = struct.unpack_from("<HH", data); n = struct.unpack_from("<H", data, 20)[0]; tok = data[22:22 + n]
            last = struct.unpack_from("<HH", tok, 1) if n == 5 and tok[:1] == b"\x01" else None  # tExp: the tokens are in a SHRFMLA or ARRAY record
            cells.append((r, c, tok, n, last))
        elif code == 0x04BC and last is not None and len(data) >= 10:  # SHRFMLA: stands after the first cell that uses it
            n = struct.unpack_from("<H", data, 8)[0]; shared[last] = (data[10:10 + n], n)
    return cells, shared, charts, drawing

def xls_formulas(bk, cells, shared):
    """{(row, column): "=formula"}, 1-based, for a sheet's formula cells (xls_scan). xlrd reads a formula's result and
    not its text; the text is written out here by xlrd's own decompiler, and for a formula that several cells share from
    the shared record, placed at each cell. Its text is brought to Excel's where it differs in form only: a whole number
    (10.0 -> 10), one cell of another sheet (Data!B1:B1 -> Data!B1), a sheet's name in quotes (P&L!B1 -> 'P&L'!B1), a function newer than the format
    (CALL_ADDIN(_xlfn.CONCAT,...) -> _xlfn.CONCAT(...)), a function of an add-in (CALL_ADDIN("EOMONTH",...) -> EOMONTH(...)). A formula the decompiler cannot write out whole is left out, and
    the cell keeps its value."""
    from xlrd.formula import decompile_formula, FMLA_TYPE_CELL, FMLA_TYPE_SHARED
    # xlrd puts a sheet's name in quotes only when it holds a space or a quote; Excel also when it holds any other sign (P&L)
    # or reads as a cell (A1): those names, longest first, so that a name inside another is not taken for it
    odd = sorted((n for n in bk.sheet_names() if " " not in n and "'" not in n and (not re.fullmatch(r"[^\W\d][\w.]*", n) or re.fullmatch(r"[A-Za-z]{1,3}\d+", n))), key=len, reverse=True)
    def tidy(part):
        for n in odd: part = re.sub(r"(?<![\w.'])" + re.escape(n) + "!", lambda m: f"'{n}'!", part)
        part = re.sub(r"(?<![\w.])(\d+)\.0(?![\w.])", r"\1", part)
        part = re.sub(r"!(\$?[A-Z]{1,3}\$?\d+):\1(?!\d)", r"!\1", part)
        return re.sub(r"CALL_ADDIN\(([\w.]+)(,|\))", lambda m: m[1] + "(" + (")" if m[2] == ")" else ""), part)
    out = {}
    for r, c, tok, n, ref in cells:
        try:
            if ref is None: text = decompile_formula(bk, tok, n, FMLA_TYPE_CELL, browx=r, bcolx=c)
            elif ref in shared: text = decompile_formula(bk, shared[ref][0], shared[ref][1], FMLA_TYPE_SHARED, browx=r, bcolx=c)
            else: text = None  # an array formula ({=...}): the .xlsx reader does not write those out either
        except Exception: text = None
        if not text: continue
        text = re.sub(r'CALL_ADDIN\("([A-Za-z][\w.]*)"(,|\))', lambda m: m[1] + "(" + (")" if m[2] == ")" else ""), text)  # a function of an add-in, by its name
        parts = re.split(r"""("(?:[^"]|"")*"|'(?:[^']|'')*')""", text)  # texts and quoted sheet names stay as they are
        if any("?" in p for p in parts if p[:1] not in ('"', "'")): continue  # an operand the decompiler could not name, such as a deleted cell
        out[(r + 1, c + 1)] = "=" + "".join(p if p[:1] in ('"', "'") else tidy(p) for p in parts)
    return out

def escher(data):
    """(type, instance, content) of the drawing records in data, in order; a container's records follow it."""
    pos = 0
    while pos + 8 <= len(data):
        head, kind, size = struct.unpack_from("<HHI", data, pos); pos += 8
        if head & 0xF == 0xF: yield kind, head >> 4, b""; continue
        yield kind, head >> 4, data[pos:pos + size]; pos += size

def xls_blips(bk, out):
    """The pictures an .xls stores, in the order of the workbook's picture list, each written to <cache>/media as PNG:
    [(relative path, "WxH"), (what it is, "") or None], as media_png for an .xlsx."""
    from PIL import Image, BmpImagePlugin
    data, taking, res = b"", False, []
    for code, rec, _ in xls_records(bk, bk.base):
        taking = code == 0x00EB or (code == 0x003C and taking)  # MSODRAWINGGROUP and its CONTINUE records
        if taking: data += rec
    for kind, _, body in escher(data):
        if kind != 0xF007: continue  # one stored picture: 36 bytes and a name, then the picture's own record
        m = None
        try:
            blip = body[36 + body[33]:]; btype = struct.unpack_from("<H", blip, 2)[0]; raw = blip[8:]
            if btype in (0xF01A, 0xF01B, 0xF01C): m = (f"(vector picture {len(res) + 1}, not converted)", "")
            else:
                if btype == 0xF01F: img = BmpImagePlugin.DibImageFile(io.BytesIO(raw[17:]))
                else: img = Image.open(io.BytesIO(raw[max(raw.find(b"\x89PNG", 0, 64), raw.find(b"\xff\xd8\xff", 0, 64)):]))
                if min(img.size) >= MIN_EMBEDDED_PX:
                    dst = Path(out) / "media" / f"xls_image{len(res) + 1}.png"
                    if not dst.exists(): save_png(img, dst, 2000)
                    m = (dst.relative_to(out).as_posix(), f"{img.size[0]}x{img.size[1]}")
        except Exception: m = (f"(picture {len(res) + 1}, not readable)", "")
        res.append(m)
    return res

def xls_pictures(drawing, blips):
    """(<embedded-image/> elements for the pictures on a sheet, each with its anchor cell; the numbers of the pictures the
    sheet shows), from the sheet's drawing data: a shape that shows picture k of the workbook's list (its property
    0x4104) and the cell its corner stands in."""
    from openpyxl.utils import get_column_letter
    els, used, shape = [], set(), None
    def close():
        if shape and shape.get("pic"):
            used.add(shape["pic"])
            if 0 < shape["pic"] <= len(blips) and blips[shape["pic"] - 1]: els.append(embedded_el(blips[shape["pic"] - 1], shape.get("cell")))
    for kind, inst, body in escher(drawing):
        if kind == 0xF004: close(); shape = {}  # a shape begins
        elif shape is None: continue
        elif kind == 0xF00B:  # its properties, 6 bytes each
            for k in range(min(inst, len(body) // 6)):
                pid, val = struct.unpack_from("<HI", body, 6 * k)
                if pid == 0x4104: shape["pic"] = val
        elif kind == 0xF010 and len(body) >= 18:  # its anchor: flags, then column, offset, row, offset of the first corner
            c, _, r = struct.unpack_from("<HHH", body, 2); shape["cell"] = f"{get_column_letter(c + 1)}{r + 1}"
    close()
    return els, used

XLS_WHERE = "an Excel 97-2003 workbook, a binary file of records and not a ZIP"

def normalize_xls(path, out):
    """An .xls or .xlt (Excel 97-2003 and older) read from its own records with xlrd, without Excel. Returns what the .xlsx reader returns for the converted file: values,
    formulas, merged cells, hidden rows and columns, links, pictures, the sheet's state. Charts are not read from the
    records, and neither are pictures that no drawing record places: they are named in <not-covered>."""
    import xlrd
    bk = xlrd.open_workbook(str(path), formatting_info=True, ragged_rows=True, on_demand=True, logfile=io.StringIO())  # on_demand: the records stay in memory
    try:
        scans = [xls_scan(bk, k) for k in range(bk.nsheets)]; charts = sum(s[2] for s in scans)
        try:
            blips = xls_blips(bk, out); found = [xls_pictures(s[3], blips) for s in scans]; drawn = [els for els, _ in found]
            loose = sum(1 for k, m in enumerate(blips, 1) if m and not any(k in used for _, used in found))
        except Exception as e:
            trace(f"pictures of {path.name} not read: {type(e).__name__}"); drawn, loose = [[] for _ in scans], None  # None: there are some, not counted
        # A newer Excel that saves a modern workbook as .xls keeps the pictures the old format cannot place (icons, pictures
        # in a group) in data only it reads back; the picture store still holds a copy of each, which no shape shows: `loose`.
        def value(cell):
            kind, v = cell.ctype, cell.value
            if kind == xlrd.XL_CELL_NUMBER: return int(v) if math.isfinite(v) and v == int(v) and abs(v) < 1e15 else v
            if kind == xlrd.XL_CELL_DATE:
                try: d = xlrd.xldate_as_datetime(v, bk.datemode)
                except Exception: return v
                return d.time() if 0 <= v < 1 else d
            if kind == xlrd.XL_CELL_BOOLEAN: return bool(v)
            if kind == xlrd.XL_CELL_ERROR: return xlrd.error_text_from_code.get(v, "#N/A")
            return v if kind == xlrd.XL_CELL_TEXT else None
        units, notes = [], 0
        for k, sh in enumerate(bk.sheets(), 1):
            by_row = {}
            for r in range(sh.nrows):
                for c, cell in enumerate(sh.row(r)):
                    v = value(cell)
                    if v not in (None, ""): by_row.setdefault(r + 1, {})[c + 1] = v
            for h in sh.hyperlink_list:  # a cell's link: its address, or "#Sheet!A1" for a place in the workbook
                to = h.url_or_path or ""; to = (to.decode("utf-8", "replace") if isinstance(to, bytes) else to) + (f"#{h.textmark}" if h.textmark else "")
                for r in range(h.frowx + 1, h.lrowx + 2):
                    for c in range(h.fcolx + 1, h.lcolx + 2):
                        v = by_row.get(r, {}).get(c)
                        if to and v not in (None, "") and str(v).strip() != to: by_row[r][c] = link(str(v), to)
            hid_rows = sorted(r + 1 for r, info in sh.rowinfo_map.items() if info.hidden)
            hid_cols = sorted(c + 1 for c, info in sh.colinfo_map.items() if info.hidden and c < 256)
            merges = [(r0 + 1, r1, c0 + 1) for r0, r1, c0, c1 in sh.merged_cells]
            notes += len(sh.cell_note_map)
            units.append(sheet_unit(k, sh.name, by_row, merges, xls_formulas(bk, *scans[sh.number][:2]), hid_rows, hid_cols,
                                    ("visible", "hidden", "veryHidden")[sh.visibility], drawn[sh.number]))
    finally: bk.release_resources()
    some = lambda n, one: f"{one}s" if n is None else f"{n} {one}{'' if n == 1 else 's'}"
    return units, {"page_pdf": None, "not_read": [(some(n, what), XLS_WHERE) for n, what in ((charts, "chart"), (loose, "picture"), (notes, "cell comment")) if n != 0]}

# ----------------------------------------------------------------------------- .xlsb and .ods read as they are
# Both readers hand sheet_unit what the .xlsx reader hands it, so every kind of workbook comes back in one form.

XLSB_WHERE = "an Excel binary workbook: a ZIP whose sheets and comments are binary records, not XML"
XLSB_ERR = {0x00: "#NULL!", 0x07: "#DIV/0!", 0x0F: "#VALUE!", 0x17: "#REF!", 0x1D: "#NAME?", 0x24: "#NUM!", 0x2A: "#N/A", 0x2B: "#GETTING_DATA"}
XLSB_BIN = {0x03: "+", 0x04: "-", 0x05: "*", 0x06: "/", 0x07: "^", 0x08: "&", 0x09: "<", 0x0A: "<=", 0x0B: "=", 0x0C: ">=", 0x0D: ">", 0x0E: "<>", 0x0F: " ", 0x10: ",", 0x11: ":"}
# The functions after xlrd's table (it ends at 379), by their numbers in the function table of [MS-XLSB] 2.5.97.10 (Ftab),
# from 380 on; name:count where the number of arguments is fixed, because a token of the fixed kind does not say it. Checked
# against the specification and against formulas that Excel wrote (468, CONVERT, has no row in the specification).
XLSB_FUNCS = {k: (w.split(":")[0], int(w.split(":")[1]) if ":" in w else None) for k, w in enumerate((
    "CUBEVALUE CUBEMEMBER CUBEMEMBERPROPERTY:3 CUBERANKEDMEMBER HEX2BIN HEX2DEC:1 HEX2OCT DEC2BIN DEC2HEX DEC2OCT OCT2BIN OCT2HEX "
    "OCT2DEC:1 BIN2DEC:1 BIN2OCT BIN2HEX IMSUB:2 IMDIV:2 IMPOWER:2 IMABS:1 IMSQRT:1 IMLN:1 IMLOG2:1 IMLOG10:1 IMSIN:1 IMCOS:1 IMEXP:1 "
    "IMARGUMENT:1 IMCONJUGATE:1 IMAGINARY:1 IMREAL:1 COMPLEX IMSUM IMPRODUCT SERIESSUM:4 FACTDOUBLE:1 SQRTPI:1 QUOTIENT:2 DELTA "
    "GESTEP ISEVEN:1 ISODD:1 MROUND:2 ERF ERFC:1 BESSELJ:2 BESSELK:2 BESSELY:2 BESSELI:2 XIRR XNPV:3 PRICEMAT YIELDMAT INTRATE "
    "RECEIVED DISC PRICEDISC YIELDDISC TBILLEQ:3 TBILLPRICE:3 TBILLYIELD:3 PRICE YIELD DOLLARDE:2 DOLLARFR:2 NOMINAL:2 EFFECT:2 "
    "CUMPRINC:6 CUMIPMT:6 EDATE:2 EOMONTH:2 YEARFRAC COUPDAYBS COUPDAYS COUPDAYSNC COUPNCD COUPNUM COUPPCD DURATION MDURATION "
    "ODDLPRICE ODDLYIELD ODDFPRICE ODDFYIELD RANDBETWEEN:2 WEEKNUM AMORDEGRC AMORLINC CONVERT:3 ACCRINT ACCRINTM WORKDAY NETWORKDAYS "
    "GCD MULTINOMIAL LCM FVSCHEDULE:2 CUBEKPIMEMBER CUBESET CUBESETCOUNT:1 IFERROR:2 COUNTIFS SUMIFS AVERAGEIF AVERAGEIFS").split(), 380)}
XLSB_ROWS = {0x01: "[#All]", 0x02: "[#Headers]", 0x04: "[#Data]", 0x06: "[#Headers],[#Data]", 0x08: "[#Totals]", 0x0C: "[#Data],[#Totals]", 0x10: "[#This Row]"}

class NoFormula(Exception):
    """A formula the reader does not write out; the cell keeps its value."""

def xlsb_records(data, end=None):
    """(record number, payload) for the records of one binary part of an .xlsb (MS-XLSB 2.1.4). end: the number of the
    record that closes the part (a sheet 130, the workbook 132, the shared strings 160, the styles 279); a part without
    it was cut short, which is an error: the cells read so far would pass for the whole sheet."""
    pos, n, rid = 0, len(data), None
    while pos < n:
        b = data[pos]; pos += 1; rid = b & 0x7F
        if b & 0x80: rid |= (data[pos] & 0x7F) << 7; pos += 1
        size = 0
        for i in range(4):
            b = data[pos]; pos += 1; size |= (b & 0x7F) << (7 * i)
            if not b & 0x80: break
        if pos + size > n: raise EOFError("a record runs past the end of its part")
        yield rid, data[pos:pos + size]; pos += size
    if end is not None and rid != end: raise EOFError("the part ends before its last record")

def xlsb_str(d, pos):
    """The string at pos (a count of characters in 4 bytes, then UTF-16): (text, position after it); None for a string that is absent."""
    n = struct.unpack_from("<I", d, pos)[0]; pos += 4
    if n == 0xFFFFFFFF: return None, pos
    return d[pos:pos + 2 * n].decode("utf-16-le", "replace"), pos + 2 * n

def sheet_prefix(first, last=None):
    """A sheet's name as a formula writes it before a reference: Data!, 'P&L'!, 'Jan:Mar'!."""
    simple = lambda s: re.fullmatch(r"[^\W\d][\w.]*", s) and not re.fullmatch(r"[A-Za-z]{1,3}\d{1,7}|[Rr]\d*[Cc]\d*", s)
    name = first if last in (None, first) else f"{first}:{last}"
    return (name if simple(first) and simple(last or first) else "'" + name.replace("'", "''") + "'") + "!"

def xlsb_formula(rgce, row, col, book):
    """The text of one formula of an .xlsb from its tokens (MS-XLSB 2.5.97), for the cell at row, col (0-based): a shared
    formula's references are offsets from the cell. Raises NoFormula for what is not written out."""
    import xlrd.formula
    stack, pos, n = [], 0, len(rgce); lead = {"tok": "", "open": "", "close": ""}
    def take(k="tok"): s = lead[k]; lead[k] = ""; return s
    def u16(): nonlocal pos; v = struct.unpack_from("<H", rgce, pos)[0]; pos += 2; return v
    def u32(): nonlocal pos; v = struct.unpack_from("<I", rgce, pos)[0]; pos += 4; return v
    def cell(r, c, offsets):
        colrel, rowrel = bool(c & 0x4000), bool(c & 0x8000); c &= 0x3FFF
        if offsets and rowrel: r = (row + r) & 0xFFFFF
        if offsets and colrel: c = (col + c) & 0x3FFF
        return r, c, ("" if colrel else "$") + col_letter(c + 1), ("" if rowrel else "$") + str(r + 1)
    def ref(offsets=False): r = u32(); c = u16(); _, _, cs, rs = cell(r, c, offsets); return cs + rs
    def area(offsets=False):
        r0 = u32(); r1 = u32(); c0 = u16(); c1 = u16(); R0, C0, cs0, rs0 = cell(r0, c0, offsets); R1, C1, cs1, rs1 = cell(r1, c1, offsets)
        if R0 == 0 and R1 == 0xFFFFF: return f"{cs0}:{cs1}"   # whole columns
        if C0 == 0 and C1 == 0x3FFF: return f"{rs0}:{rs1}"   # whole rows
        return f"{cs0}{rs0}:{cs1}{rs1}"
    def number(v):
        if math.isfinite(v) and v == int(v) and abs(v) < 1e15: return str(int(v))
        return repr(v).upper() if "e" in repr(v) else repr(v)
    def call(name, count):
        if count > len(stack): raise NoFormula("too few operands")
        args = stack[len(stack) - count:]; del stack[len(stack) - count:]
        stack.append(take() + name + "(" + ",".join(args) + take("close") + ")")
    while pos < n:
        t = rgce[pos]; pos += 1
        if t >= 0x20: t = (t & 0x1F) | 0x20  # the three classes of an operand token are one token here
        if t in XLSB_BIN:
            if len(stack) < 2: raise NoFormula("too few operands")
            b = stack.pop(); a = stack.pop(); stack.append(a + take() + XLSB_BIN[t] + b)
        elif t in (0x12, 0x13): stack.append(take() + "+-"[t - 0x12] + stack.pop())
        elif t == 0x14: stack.append(stack.pop() + take() + "%")
        elif t == 0x15: a = stack.pop(); stack.append(take() + take("open") + "(" + a + take("close") + ")")
        elif t == 0x16: stack.append(take())  # an argument left empty
        elif t == 0x17: k = u16(); s = rgce[pos:pos + 2 * k].decode("utf-16-le", "replace"); pos += 2 * k; stack.append(take() + '"' + s.replace('"', '""') + '"')
        elif t == 0x18 and rgce[pos:pos + 1] == b"\x19":  # a reference into a table: Table5[[#This Row],[Missions]]
            pos += 3; flags = u16(); table = book["tables"].get(u32()); c0 = u16(); c1 = u16(); cols, rows = flags & 3, XLSB_ROWS.get((flags >> 2) & 0x1F)
            if table is None or c0 >= len(table[1]) or c1 >= len(table[1]) or ((flags >> 2) & 0x1F and rows is None): raise NoFormula("a reference into a table the reader cannot name")
            items = ([rows] if rows else []) + ([f"[{table[1][c0]}]"] if cols == 1 else [f"[{table[1][c0]}]:[{table[1][c1]}]"] if cols == 2 else [])
            stack.append(take() + table[0] + ("" if not items else items[0] if len(items) == 1 and "," not in items[0] and ":" not in items[0] else "[" + ",".join(items) + "]"))
        elif t == 0x19:
            kind = rgce[pos]; pos += 1
            if kind == 0x04: k = u16(); pos += 2 * (k + 1)  # CHOOSE: its table of jumps
            elif kind in (0x40, 0x41):
                what, count = rgce[pos], rgce[pos + 1]; pos += 2
                lead["open" if what in (2, 3) else "close" if what in (4, 5) else "tok"] += ("\n" if what in (1, 3, 5) else " ") * count
            elif kind == 0x10: pos += 2; call("SUM", 1)
            else: pos += 2  # volatile, IF, jump, IFERROR: no text of their own
        elif t == 0x1C: stack.append(take() + XLSB_ERR.get(rgce[pos], "#N/A")); pos += 1
        elif t == 0x1D: stack.append(take() + ("TRUE" if rgce[pos] else "FALSE")); pos += 1
        elif t == 0x1E: stack.append(take() + str(u16()))
        elif t == 0x1F: stack.append(take() + number(struct.unpack_from("<d", rgce, pos)[0])); pos += 8
        elif t == 0x21:
            k = u16(); f = xlrd.formula.func_defs.get(k); name, count = (f[0], f[1]) if f else XLSB_FUNCS.get(k, (None, None))
            if name is None or count is None: raise NoFormula(f"function {k}")
            call(name, count)
        elif t == 0x22:
            count = rgce[pos] & 0x7F; pos += 1; k = u16()
            if k & 0x8000: raise NoFormula("a command")
            if k == 255:  # a function known by its name: the name is the first operand
                if count < 1 or count > len(stack): raise NoFormula("too few operands")
                name = stack.pop(len(stack) - count).strip(); call(name, count - 1)
            else:
                f = xlrd.formula.func_defs.get(k); name = f[0] if f else XLSB_FUNCS.get(k, (None,))[0]
                if name is None: raise NoFormula(f"function {k}")
                call(name, count)
        elif t == 0x23: stack.append(take() + book["name"](u32()))
        elif t == 0x24: stack.append(take() + ref())
        elif t == 0x25: stack.append(take() + area())
        elif t in (0x26, 0x27, 0x28): pos += 6  # a remembered area: the tokens that give it follow or stand in the extra data
        elif t == 0x29: pos += 2
        elif t == 0x2A: pos += 6; stack.append(take() + "#REF!")
        elif t == 0x2B: pos += 12; stack.append(take() + "#REF!")
        elif t == 0x2C: stack.append(take() + ref(True))
        elif t == 0x2D: stack.append(take() + area(True))
        elif t == 0x39: x = u16(); stack.append(take() + book["namex"](x, u32()))
        elif t == 0x3A: x = u16(); stack.append(take() + book["sheet"](x) + ref())
        elif t == 0x3B: x = u16(); stack.append(take() + book["sheet"](x) + area())
        elif t == 0x3C: x = u16(); pos += 6; stack.append(take() + book["sheet"](x) + "#REF!")
        elif t == 0x3D: x = u16(); pos += 12; stack.append(take() + book["sheet"](x) + "#REF!")
        else: raise NoFormula({0x01: "the formula of another cell", 0x02: "a data table", 0x18: "a token of the extended kind", 0x20: "a list of constants"}.get(t, f"token {t:#x}"))
    if len(stack) != 1: raise NoFormula("operands left over")
    return "=" + stack[0]

def xlsb_book(z):
    """What a formula needs of the workbook part: the sheets, the names, and the tables that say which sheet or which
    other workbook a reference points into. Also each sheet's state and part, and the date system."""
    wb = "xl/workbook.bin"; rp = "xl/_rels/workbook.bin.rels"; targets = {}
    for el in re.findall(r"<Relationship\b[^>]*>", z.read(rp).decode("utf8", "ignore")) if rp in z.namelist() else []:
        rid = re.search(r'\bId="([^"]+)"', el); t = re.search(r'\bTarget="([^"]+)"', el)
        if rid and t: targets[rid.group(1)] = t.group(1).lstrip("/") if t.group(1).startswith("/") else "xl/" + t.group(1)
    sheets, names, sups, xtis, mac = [], [], [], [], False
    for rid, d in xlsb_records(z.read(wb), 132):
        if rid == 153: mac = bool(struct.unpack_from("<I", d, 0)[0] & 1)  # the workbook counts days from 1904
        elif rid == 156:
            state = struct.unpack_from("<I", d, 0)[0]; rel, p = xlsb_str(d, 8); name, _ = xlsb_str(d, p)
            sheets.append((name, ("visible", "hidden", "veryHidden")[min(state, 2)], targets.get(rel or "", "")))
        elif rid == 39: names.append(xlsb_str(d, 9)[0] or "")
        elif rid in (355, 356, 357, 358, 667): sups.append((rid, d))
        elif rid == 362: xtis = [struct.unpack_from("<Iii", d, 4 + 12 * i) for i in range(struct.unpack_from("<I", d, 0)[0])]
    grid = [s for s in sheets if "/worksheets/" in s[2]]; others = {}
    def other(sup):
        """The sheets of another workbook that this one refers to, and its number among such workbooks (1 for the first)."""
        if sup not in others:
            part = targets.get(xlsb_str(sups[sup][1], 0)[0] or "", ""); tabs = None
            for rid, d in xlsb_records(z.read(part)) if part in z.namelist() else []:
                if rid == 359:
                    tabs, p = [], 4
                    for _ in range(struct.unpack_from("<I", d, 0)[0]): s, p = xlsb_str(d, p); tabs.append(s or "")
            others[sup] = (1 + sum(1 for s in sups[:sup] if s[0] == 355), tabs)
        return others[sup]
    tables = {}
    for part in z.namelist():
        if not re.fullmatch(r"xl/tables/table\d+\.bin", part): continue
        number, name, cols = None, None, []
        for rid, d in xlsb_records(z.read(part)):
            if rid == 343: number = struct.unpack_from("<I", d, 20)[0]; name, p = xlsb_str(d, 64); name = xlsb_str(d, p)[0] or name
            elif rid == 347: field, p = xlsb_str(d, 24); cols.append(xlsb_str(d, p)[0] or field or "")
        if number is not None: tables[number] = (name, cols)
    def sheet(x):
        if x >= len(xtis) or xtis[x][0] >= len(sups): raise NoFormula("a reference the workbook does not name")
        sup, first, last = xtis[x]
        if sups[sup][0] == 355:
            k, tabs = other(sup)
            if not tabs or not 0 <= first < len(tabs) or not 0 <= last < len(tabs): raise NoFormula("a reference to another workbook whose sheets the file does not name")
            body = f"[{k}]{tabs[first]}" + (f":{tabs[last]}" if last != first else "")
            return (body if re.fullmatch(r"\[\d+\][^\W\d][\w.]*", body) else "'" + body.replace("'", "''") + "'") + "!"
        if sups[sup][0] not in (357, 358): raise NoFormula("a reference to another workbook")
        if first == -2: return ""
        if first < 0 or last < 0 or first >= len(sheets) or last >= len(sheets): return "#REF!"
        return sheet_prefix(sheets[first][0], sheets[last][0])
    def name(k):
        if not 1 <= k <= len(names): raise NoFormula("a name the workbook does not hold")
        return names[k - 1]
    def namex(x, k):
        if x >= len(xtis) or xtis[x][0] >= len(sups) or sups[xtis[x][0]][0] not in (357, 358): raise NoFormula("a name of another workbook or of an add-in")
        first = xtis[x][1]
        return (sheet_prefix(sheets[first][0]) if 0 <= first < len(sheets) else "") + name(k)
    return {"sheets": grid, "mac": mac, "sheet": sheet, "name": name, "namex": namex, "tables": tables}

def xlsb_dates(z):
    """The cell formats that show a number as a date or as a duration, found as openpyxl finds them for an .xlsx."""
    from openpyxl.styles.numbers import BUILTIN_FORMATS, is_date_format, is_timedelta_format
    custom, xfs, inside = {}, [], False
    if "xl/styles.bin" in z.namelist():
        for rid, d in xlsb_records(z.read("xl/styles.bin"), 279):
            if rid == 44: custom[struct.unpack_from("<H", d, 0)[0]] = xlsb_str(d, 2)[0] or ""
            elif rid in (617, 618): inside = rid == 617
            elif rid == 47 and inside: xfs.append(struct.unpack_from("<H", d, 2)[0])
    codes = [custom.get(k, BUILTIN_FORMATS.get(k, "General")) for k in xfs]
    return {i for i, c in enumerate(codes) if is_date_format(c)}, {i for i, c in enumerate(codes) if is_timedelta_format(c)}

def normalize_xlsb(path, out):
    """An .xlsb (Excel binary workbook) read from its own parts, without Excel. The sheets, the shared strings and the
    styles are binary records; the drawings, charts and pictures are the XML and media parts an .xlsx has, and are read
    by the same code. A formula the reader cannot write out leaves the cell its value."""
    from openpyxl.utils.datetime import from_excel, WINDOWS_EPOCH, MAC_EPOCH
    z = zipfile.ZipFile(path); names = set(z.namelist()); book = xlsb_book(z); dates, spans_ = xlsb_dates(z); epoch = MAC_EPOCH if book["mac"] else WINDOWS_EPOCH
    mb = sum(i.file_size for i in z.infolist() if i.filename.startswith("xl/worksheets/")) / 1e6
    if mb * 4 > MAX_SHEET_XML_MB: raise Unreadable(f"{Path(path).name}: its sheets hold {mb:,.0f} MB of binary cell data, more than xread converts. Read it with a script that streams the rows.")
    sst = []
    if "xl/sharedStrings.bin" in names:
        for rid, d in xlsb_records(z.read("xl/sharedStrings.bin"), 160):
            if rid == 19: sst.append(xlsb_str(d, 1)[0] or "")
    units, left_out = [], 0
    for k, (title, state, part) in enumerate(book["sheets"], 1):
        by_row, tokens, shared, arrays, merges, hid_rows, hid_cols, links, row = {}, {}, [], [], [], [], [], [], -1
        for rid, d in xlsb_records(z.read(part), 130):
            if rid == 0:
                row = struct.unpack_from("<I", d, 0)[0]
                if d[11] & 0x10: hid_rows.append(row + 1)
            elif 2 <= rid <= 11 or rid == 62:
                col, style = struct.unpack_from("<II", d, 0); p = 8
                if rid == 2:
                    raw = struct.unpack_from("<i", d, 8)[0]; p = 12
                    v = float(raw >> 2) if raw & 2 else struct.unpack("<d", b"\0\0\0\0" + struct.pack("<I", raw & 0xFFFFFFFC))[0]
                    if raw & 1: v /= 100
                elif rid in (3, 11): v = XLSB_ERR.get(d[8], "#N/A"); p = 9
                elif rid in (4, 10): v = bool(d[8]); p = 9
                elif rid in (5, 9): v = struct.unpack_from("<d", d, 8)[0]; p = 16
                elif rid in (6, 8): v, p = xlsb_str(d, 8)
                elif rid == 62: v, p = xlsb_str(d, 9)
                else: i = struct.unpack_from("<I", d, 8)[0]; v = sst[i]; p = 12
                if isinstance(v, float):
                    xf = style & 0xFFFFFF
                    if xf in dates:
                        try: v = from_excel(v, epoch, timedelta=xf in spans_)
                        except (OverflowError, ValueError): v = "#VALUE!"
                    elif math.isfinite(v) and v == int(v) and abs(v) < 1e15: v = int(v)
                if v not in (None, ""): by_row.setdefault(row + 1, {})[col + 1] = v
                if 8 <= rid <= 11:
                    size = struct.unpack_from("<I", d, p + 2)[0]; tokens[(row, col)] = d[p + 6:p + 6 + size], d[p + 6 + size + 4:]
            elif rid in (426, 427):
                r0, r1, c0, c1 = struct.unpack_from("<IIII", d, 0); p = 16 + (rid == 426); size = struct.unpack_from("<I", d, p)[0]
                (shared if rid == 427 else arrays).append((r0, r1, c0, c1, d[p + 4:p + 4 + size]))
            elif rid == 60:
                c0, c1 = struct.unpack_from("<II", d, 0)
                if struct.unpack_from("<H", d, 16)[0] & 1: hid_cols += range(c0 + 1, min(c1, 16383) + 2)
            elif rid == 176: r0, r1, c0, c1 = struct.unpack_from("<IIII", d, 0); merges.append((r0 + 1, r1 + 1, c0 + 1))
            elif rid == 494:
                r0, r1, c0, c1 = struct.unpack_from("<IIII", d, 0); rel, p = xlsb_str(d, 16); place, p = xlsb_str(d, p); links.append((r0, r1, c0, c1, rel, place))
        srp = (Path(part).parent / "_rels" / (Path(part).name + ".rels")).as_posix(); outside = {}
        for el in re.findall(r"<Relationship\b[^>]*>", z.read(srp).decode("utf8", "ignore")) if srp in names else []:
            rid_ = re.search(r'\bId="([^"]+)"', el); t = re.search(r'\bTarget="([^"]+)"', el)
            if rid_ and t and 'TargetMode="External"' in el: outside[rid_.group(1)] = t.group(1).replace("&amp;", "&")
        for r0, r1, c0, c1, rel, place in links:  # a cell's link: its address, or "#Sheet!A1" for a place in the workbook
            to = outside.get(rel or "", "") + (f"#{place}" if place else "")
            for r in range(r0 + 1, min(r1, r0 + 5000) + 2):
                for c in range(c0 + 1, min(c1, c0 + 500) + 2):
                    v = by_row.get(r, {}).get(c)
                    if to and v not in (None, "") and str(v).strip() != to: by_row[r][c] = link(str(v), to)
        formulas = {}
        for (r, c), (rgce, rgcb) in tokens.items():
            try:
                if rgce[:1] == b"\x01":  # the formula stands with another cell: a shared formula, or an array formula (not written, as for an .xlsx)
                    top = struct.unpack_from("<I", rgce, 1)[0]
                    if any(a[0] <= r <= a[1] and a[2] <= c <= a[3] for a in arrays): continue
                    own = [s for s in shared if s[0] <= r <= s[1] and s[2] <= c <= s[3]]
                    if not own: raise NoFormula("the shared formula is not in the sheet")
                    rgce = ([s for s in own if s[0] == top] or own)[-1][4]
                formulas[(r + 1, c + 1)] = xlsb_formula(rgce, r, c, book)
            except NoFormula as e: left_out += 1; trace(f"{title}!{col_letter(c + 1)}{r + 1}: formula not written out ({e})")
            except (IndexError, struct.error, KeyError) as e: left_out += 1; trace(f"{title}!{col_letter(c + 1)}{r + 1}: formula not written out ({type(e).__name__})")
        drawn = []
        for drawing in rels(z, part).values():  # as xlsx_drawings reads an .xlsx sheet's drawing
            if "/drawings/" not in drawing or drawing not in names or not drawing.endswith(".xml"): continue
            drels = rels(z, drawing); x = z.read(drawing).decode("utf8", "ignore")
            for kind, body in re.findall(rf"<{NS}(twoCellAnchor|oneCellAnchor|absoluteAnchor)\b(.*?)</{NS}\1>", x, re.S):
                fc = re.search(rf"<{NS}from>\s*<{NS}col>(\d+)</{NS}col>.*?<{NS}row>(\d+)</{NS}row>", body, re.S)
                at = f"{col_letter(int(fc.group(1)) + 1)}{int(fc.group(2)) + 1}" if fc else None
                pic = re.search(rf'<{NS}blip\b[^>]*?\b(?:\w+:)?embed="([^"]+)"', body); ch = re.search(rf'<{NS}chart\b[^>]*?\b(?:\w+:)?id="([^"]+)"', body)
                if pic:
                    m = media_png(z, drels.get(pic.group(1)), out)
                    if m: drawn.append(embedded_el(m, at))
                if ch and drels.get(ch.group(1)) in names: drawn += chart_element(z, drels[ch.group(1)], at)
        units.append(sheet_unit(k, title, by_row, merges, formulas, sorted(set(hid_rows)), sorted(set(hid_cols)), state, drawn))
    some = lambda n, one: f"{n} {one}{'' if n == 1 else 's'}"
    notes = sum(1 for n in names if re.fullmatch(r"xl/comments\d*\.bin", n) for rid, _ in xlsb_records(z.read(n)) if rid == 635)
    not_read = [(some(notes, "cell comment"), XLSB_WHERE)] if notes else []
    if "xl/vbaProject.bin" in names: not_read.append(("macros (VBA)", XLSB_WHERE))
    if left_out: trace(f"{Path(path).name}: {left_out} formulas not written out")
    if not units: raise Unreadable(f"{Path(path).name} holds no sheet with cells; ask the user which file they mean, or for a PDF of it.")
    return units, {"page_pdf": None, "not_read": not_read}

ODS_NS = {"t": "urn:oasis:names:tc:opendocument:xmlns:table:1.0", "o": "urn:oasis:names:tc:opendocument:xmlns:office:1.0", "x": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
          "d": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0", "l": "http://www.w3.org/1999/xlink", "s": "urn:oasis:names:tc:opendocument:xmlns:style:1.0"}
ODS_WHERE = "an OpenDocument spreadsheet: a ZIP of XML parts (content.xml holds the sheets, their comments and the charts' objects)"

ODS_ERROR = re.compile(r"#(?:REF!|N/A|NAME\?|VALUE!|DIV/0!|NUM!|NULL!)|Err:\d+")

ODS_FUNCS = {"FDIST": "F.DIST", "FINV": "F.INV", "CHISQDIST": "CHISQ.DIST", "CHISQINV": "CHISQ.INV", "FORMULA": "FORMULATEXT"}  # OpenFormula's name: Excel's; FDIST is another function in Excel
ODS_NAME = re.compile(r'''"(?:[^"]|"")*"|'(?:[^']|'')*'|\b(LEGACY\.|COM\.MICROSOFT\.)?([A-Z][A-Z0-9.]*)(?=\()''')

def ods_formula(f):
    """A formula of an .ods (OpenFormula: of:=SUM([.B2:.B4];[$Data.A1])) in the form Excel writes: =SUM(B2:B4,Data!A1)."""
    if f.startswith("msoxl:"): return f[6:]
    f = re.sub(r"^(?:of|oooc):", "", f)
    if not f.startswith("="): return None
    def one(part):
        m = re.fullmatch(r"(?:\$?('(?:[^']|'')*'|[^.'\[\]]*))?\.(.+)", part)
        if not m: raise NoFormula("a reference the reader cannot write")
        sheet = m.group(1) or ""
        if sheet.startswith("'"): sheet = sheet[1:-1].replace("''", "'")
        return sheet, m.group(2)
    def ref(inner):
        if "#REF!" in inner: return "#REF!"
        other = re.match(r"'((?:[^']|'')*)'#(.*)", inner, re.S)  # a cell of another file: 'file:///C:/x/plan.ods'#$Sheet1.A1 -> '[plan.ods]Sheet1'!A1
        if other: from urllib.parse import unquote; inner = other.group(2)
        parts = re.findall(r"(?:'(?:[^']|'')*'|[^:'])+", inner)
        (s0, a), (s1, b) = one(parts[0]), one(parts[-1]) if len(parts) > 1 else ("", None)
        if other: s0 = f"[{unquote(other.group(1)).replace(chr(39) * 2, chr(39)).rsplit('/', 1)[-1]}]{s0}"
        return (sheet_prefix(s0, s1 or None) if s0 else "") + a + (":" + b if b is not None else "")
    out, i, n, braces = [], 0, len(f), 0
    while i < n:
        ch = f[i]
        if ch == '"':
            j = i + 1
            while j < n and (f[j] != '"' or f[j + 1:j + 2] == '"'): j += 2 if f[j] == '"' else 1
            out.append(f[i:j + 1]); i = j + 1; continue
        if ch == "#" and (e := ODS_ERROR.match(f, i)): out.append(e.group()); i = e.end(); continue
        if ch == "[":
            j = f.index("]", i); out.append(ref(f[i + 1:j])); i = j + 1; continue
        braces += (ch == "{") - (ch == "}")
        out.append("," if ch in ";~" else ";" if ch == "|" and braces else " " if ch == "!" else ch); i += 1
    return ODS_NAME.sub(lambda m: m[0] if not m[2] else m[2] if m[1] == "LEGACY." else "_xlfn." + (ODS_FUNCS.get(m[2]) or m[2]) if m[1] or m[2] in ODS_FUNCS else m[2], "".join(out))

def normalize_ods(path, out):
    """An .ods (OpenDocument spreadsheet) read from its own XML, without Excel or LibreOffice: values, formulas, merged
    cells, hidden rows and columns, links, pictures and each sheet's state. A chart is an object of its own inside the
    file and is not read: it is named in <not-covered>."""
    import datetime
    import xml.etree.ElementTree as ET
    T, O, X, D, L, S = ("{" + ODS_NS[k] + "}" for k in "toxdls")
    z = zipfile.ZipFile(path); names = set(z.namelist())
    if "META-INF/manifest.xml" in names and b"encryption-data" in z.read("META-INF/manifest.xml"): raise Unreadable(f"{Path(path).name} is password-protected; ask the user for a copy without a password.")
    root = ET.fromstring(z.read("content.xml"))
    charts = [el for el in root.iter(D + "object") if (el.get(L + "href", "").strip("./") + "/content.xml") in names
              and b"<chart:chart" in z.read(el.get(L + "href", "").strip("./") + "/content.xml")]
    CALCEXT = "{urn:org:documentfoundation:names:experimental:calc:xmlns:calcext:1.0}"; null = root.find(f".//{T}null-date")
    null_date = datetime.datetime.fromisoformat(null.get(T + "date-value", "1899-12-30")[:10] if null is not None else "1899-12-30")
    hidden_tables = {st.get(S + "name") for st in root.iter(S + "style") if st.get(S + "family") == "table"
                     and any(p.get(T + "display") == "false" for p in st.iter(S + "table-properties"))}
    def para(p):
        """A paragraph's text. White space in the XML counts as one space and none at its two ends; what is meant to stay is an element (marked here \\0, \\1, \\2, which XML cannot hold)."""
        return re.sub(r"[ \t\r\n]+", " ", text_of(p)).strip(" ").translate({0: " ", 1: "\t", 2: "\n"})
    def linked(text, to):
        """A link's text with its address, or with "#Sheet!A1" for a place in the workbook."""
        if to.startswith("#"): to = re.sub(r"^#(.+?)\.(\$?[A-Z]+\$?\d+.*)$", r"#\1!\2", to)
        elif to.startswith("../"): to = to[3:]  # counted from inside the package: beside the file
        return link(text, to) if to and text.strip() and text.strip() != to else text
    def text_of(el):
        parts = [el.text or ""]
        for ch in el:
            parts.append("\0" * int(ch.get(X + "c", "1")) if ch.tag == X + "s" else "\1" if ch.tag == X + "tab" else "\2" if ch.tag == X + "line-break"
                         else "" if ch.tag == O + "annotation" else linked(text_of(ch), ch.get(L + "href", "")) if ch.tag == X + "a" else text_of(ch))
            parts.append(ch.tail or "")
        return "".join(parts)
    def value(c):
        kind = c.get(O + "value-type"); shown = "\n".join(para(p) for p in c.findall(X + "p")); anchor = c.find(X + "p/" + X + "a")
        if c.get(CALCEXT + "value-type") == "error" or (kind == "float" and ODS_ERROR.fullmatch(shown)): return shown
        try:
            if kind in ("float", "percentage", "currency"):
                v = float(c.get(O + "value")); return int(v) if math.isfinite(v) and v == int(v) and abs(v) < 1e15 else v
            if kind == "date":
                d = c.get(O + "date-value"); return datetime.datetime.fromisoformat(d if "T" in d else d + "T00:00:00")
            if kind == "time":
                m = re.fullmatch(r"-?PT(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?", c.get(O + "time-value")); h, mi, s = int(m.group(1) or 0), int(m.group(2) or 0), float(m.group(3) or 0)
                span = datetime.timedelta(milliseconds=round(1000 * (3600 * h + 60 * mi + s)))
                if span < datetime.timedelta(days=1): return (datetime.datetime.min + span).time()
                return span if re.match(rf"0*{h}\b", shown) else null_date + span  # shown with all its hours: a duration; else a date and time
            if kind == "boolean": return c.get(O + "boolean-value") not in ("false", "0")
        except (TypeError, ValueError, AttributeError, OverflowError): pass
        return shown if anchor is not None else c.get(O + "string-value") or shown  # string-value: the text itself, where the cell shows it in another form
    def rows_of(el, tag, groups):
        for ch in el:
            if ch.tag == T + tag: yield ch
            elif ch.tag in groups: yield from rows_of(ch, tag, groups)
    units, notes = [], 0
    for table in root.findall(f"{O}body/{O}spreadsheet/{T}table"):
        if table.find(T + "table-source") is not None: continue  # the copy of a sheet of another file, kept for references to it
        title = table.get(T + "name") or f"Sheet{len(units) + 1}"
        by_row, formulas, merges, hid_rows, hid_cols, drawn, c = {}, {}, [], [], [], [], 0
        for col in rows_of(table, "table-column", (T + "table-column-group", T + "table-header-columns", T + "table-columns")):
            rep = int(col.get(T + "number-columns-repeated", "1"))
            if col.get(T + "visibility") in ("collapse", "filter"): hid_cols += range(c + 1, min(c + rep, 16384) + 1)
            c += rep
        def picture(frame, at):
            img, obj = frame.find(D + "image"), frame.find(D + "object")
            if img is None or not img.get(L + "href") or (obj is not None and obj in charts): return
            part = img.get(L + "href").removeprefix("./"); m = media_png(z, part, out)
            if m: drawn.append(embedded_el(m, at))
        r = 0
        for row in rows_of(table, "table-row", (T + "table-row-group", T + "table-header-rows", T + "table-rows")):
            rep = int(row.get(T + "number-rows-repeated", "1")); cells, c = {}, 0; hidden = row.get(T + "visibility") in ("collapse", "filter")
            for cell in row:
                if cell.tag not in (T + "table-cell", T + "covered-table-cell"): continue
                crep = int(cell.get(T + "number-columns-repeated", "1")); v = value(cell) if cell.tag == T + "table-cell" and (len(cell) or cell.get(O + "value-type")) else None
                notes += len(cell.findall(O + "annotation"))
                for frame in cell.iter(D + "frame"): picture(frame, f"{col_letter(c + 1)}{r + 1}")
                if cell.tag == T + "table-cell" and (v not in (None, "") or cell.get(T + "formula")):
                    a = cell.find(X + "p/" + X + "a")
                    if a is not None and v not in (None, "") and not isinstance(v, str): v = linked(str(v), a.get(L + "href", ""))
                    f = None
                    if cell.get(T + "formula"):
                        try: f = ods_formula(cell.get(T + "formula"))
                        except (NoFormula, ValueError, IndexError) as e: trace(f"{title}!{col_letter(c + 1)}{r + 1}: formula not written out ({e})")
                    span = int(cell.get(T + "number-rows-spanned", "1"))
                    for cc in range(c, c + min(crep, 16384)):
                        cells[cc + 1] = (v, f)
                        if span > 1: merges.append((r + 1, r + span, cc + 1))
                c += crep
            if cells:
                for rr in range(r, r + rep):
                    for cc, (v, f) in cells.items():
                        if v not in (None, ""): by_row.setdefault(rr + 1, {})[cc] = v
                        if f: formulas[(rr + 1, cc)] = f
            if hidden: hid_rows += range(r + 1, min(r + rep, 1048576) + 1)
            r += rep
        for shapes in table.findall(T + "shapes"):
            for frame in shapes.iter(D + "frame"): picture(frame, None)
        state = "hidden" if table.get(T + "style-name") in hidden_tables else "visible"
        units.append(sheet_unit(len(units) + 1, title, by_row, merges, formulas, hid_rows, hid_cols, state, drawn))
    some = lambda n, one: f"{n} {one}{'' if n == 1 else 's'}"
    if not units: raise Unreadable(f"{Path(path).name} holds no sheet with cells; ask the user which file they mean, or for a PDF of it.")
    return units, {"page_pdf": None, "not_read": [(some(n, what), ODS_WHERE) for n, what in ((len(charts), "chart"), (notes, "cell comment")) if n]}

# Encodings a page names, as browsers read them: the names stand for the larger Windows sets, which older pages use.
PAGE_ENCODINGS = {"iso-8859-1": "cp1252", "latin1": "cp1252", "us-ascii": "cp1252", "ascii": "cp1252", "iso-8859-9": "cp1254", "gb2312": "gb18030", "gbk": "gb18030",
                  "shift_jis": "cp932", "shift-jis": "cp932", "x-sjis": "cp932", "euc-kr": "cp949", "ks_c_5601-1987": "cp949", "tis-620": "cp874"}
# For a guess: an encoding, the letters of its language, and where its table keeps the everyday ones (first byte from, to; second byte from).
GUESSES = [("cp932", "[\u3041-\u30ff\u4e00-\u9fff]", 0x88, 0x97, 0x40), ("euc_jp", "[\u3041-\u30ff\u4e00-\u9fff]", 0xb0, 0xcf, 0xa1), ("cp949", "[\uac00-\ud7a3]", 0, 0xff, 0),
           ("gb18030", "[\u4e00-\u9fff]", 0xb0, 0xd7, 0xa1), ("big5", "[\u4e00-\u9fff]", 0xa4, 0xc6, 0x40), ("cp1251", "[\u0430-\u044f\u0451]", 0, 0, 0), ("cp1253", "[\u03ac-\u03ce]", 0, 0, 0)]

def guess_encoding(raw):
    """The encoding of a text that is not UTF-8 and names none. Accented letters among plain ones: this computer's own code page
    where Windows has one for such letters, else windows-1252. Whole words of other letters: the encoding in which most of them are
    letters of its language."""
    own = "cp1252"
    if os.name == "nt":
        import ctypes
        if (page := ctypes.windll.kernel32.GetACP()) in range(1250, 1259): own = f"cp{page}"
    raw = raw[:65536]; words = [w for w in re.findall(rb"[A-Za-z\x80-\xff]+", raw) if max(w) > 0x7f]
    if sum(c > 0x7f for w in words for c in w) * 2 < sum(map(len, words)): return own
    best = (.6, own)
    for enc, letters, first, last, second in GUESSES:
        text = raw.decode(enc, errors="replace")
        if text.count("\ufffd") > 1 + len(text) // 1000 or (enc == "euc_jp" and not re.search("[\u3041-\u30ff]", text)): continue  # without kana it looks like Chinese
        score = len(re.findall(letters, text)) / max(1, len(re.findall(r"[^\W\d_a-zA-Z]|[\uff61-\uff9f\ue000-\uf8ff\ufffd]", text)))
        signs = [c.encode(enc) for c in re.findall("[\u4e00-\u9fff\uac00-\ud7a3]", text)]
        if signs: score *= sum(first <= b[0] <= last and b[1] >= second for b in signs) / len(signs)
        if score > best[0] + .001: best = (score, enc)
    return best[1]

def decoded(raw, named=None):
    """(text, what the envelope says of its encoding) for a text file's or a web page's bytes. UTF-8 when they are UTF-8, whatever
    the page names; else the encoding it names (named: the one its MHT part names), which needs no word; else, with a word: UTF-8 with a few broken bytes, or a guess."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"): return raw.decode("utf-16", errors="replace"), None
    text = raw.decode("utf-8", errors="replace"); lost = text.count("\ufffd")
    if not lost: return text, None
    if not named and (m := re.search(rb"<meta[^>]+charset\s*=\s*[\"']?\s*([\w-]+)|<\?xml[^>]+encoding\s*=\s*[\"']([\w-]+)", raw[:8192], re.I)): named = (m.group(1) or m.group(2)).decode("ascii", "ignore")
    named = (named or "").lower()
    if named and not named.startswith("utf"):
        try: return raw.decode(PAGE_ENCODINGS.get(named, named), errors="replace"), None
        except LookupError: named = ""
    if named or sum(c > "\x7f" for c in text) > 2 * lost: return text, f"utf-8 ({lost} byte{'s' if lost > 1 else ''} not readable)"
    guess = guess_encoding(raw); return raw.decode(guess, errors="replace"), f"{guess} (assumed)"

def html_to_md(html, fallback_title):
    from bs4 import BeautifulSoup
    from markdownify import markdownify
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "nav", "footer", "header", "noscript", "svg"]): t.decompose()
    for t in soup.select('[style*="display:none"]'): t.decompose()
    md = re.sub(r"\n{3,}", "\n\n", markdownify(str(soup.body or soup), heading_style="ATX")).strip()
    return (soup.title.get_text(strip=True) if soup.title and soup.title.get_text(strip=True) else fallback_title), md

def normalize_html(path, out):
    html, encoding = decoded(Path(path).read_bytes())
    title, md = html_to_md(html, Path(path).name)
    return [{"id": "doc", "kind": "document", "n": 1, "title": title, "parts": [md]}], {"page_pdf": None, "encoding": encoding}

def normalize_mht(path, out):
    """MHT/MHTML (a web page saved as one MIME file): the HTML part goes through the HTML pipeline."""
    import email
    msg = email.message_from_bytes(Path(path).read_bytes())
    part = next((p for p in msg.walk() if p.get_content_type() == "text/html"), None)
    if part is None: raise Unreadable(f"{Path(path).name} is a web archive without an HTML part; ask the user to save the page again as HTML or PDF.")
    html, encoding = decoded(part.get_payload(decode=True), part.get_content_charset())
    title, md = html_to_md(html, Path(path).name)
    return [{"id": "doc", "kind": "document", "n": 1, "title": title, "parts": [md]}], {"page_pdf": None, "encoding": encoding}

def normalize_epub(path, out):
    """EPUB: chapters in reading order (the spine), each through the HTML pipeline; one `section` unit per chapter."""
    import posixpath
    z = zipfile.ZipFile(path)
    opf = re.search(r'full-path="([^"]+)"', z.read("META-INF/container.xml").decode("utf-8", "ignore")).group(1)
    x = z.read(opf).decode("utf-8", "ignore"); base = posixpath.dirname(opf)
    items = {m.group(1): m.group(2) for m in re.finditer(r'<item\b[^>]*\bid="([^"]+)"[^>]*\bhref="([^"]+)"', x)}
    items |= {m.group(2): m.group(1) for m in re.finditer(r'<item\b[^>]*\bhref="([^"]+)"[^>]*\bid="([^"]+)"', x)}
    units = []
    for k, idref in enumerate(re.findall(r'<itemref\b[^>]*\bidref="([^"]+)"', x), 1):
        href = items.get(idref)
        if not href: continue
        title, md = html_to_md(z.read(posixpath.join(base, href)).decode("utf-8", "ignore"), href)
        units.append({"id": f"c{k}", "kind": "section", "n": k, "title": title, "parts": [md]})
    if not units: raise Unreadable(f"{Path(path).name} is an EPUB without readable chapters; ask the user for another copy or a PDF.")
    return units, {"page_pdf": None}

def normalize_ipynb(path, out):
    """Jupyter notebook: one `cell` unit per cell (Markdown text, or code plus its text outputs); image outputs are saved to
    media/ and attached to the result like page images."""
    import base64
    from PIL import Image
    nb = json.loads(Path(path).read_text(encoding="utf-8"))
    lang = ((nb.get("metadata") or {}).get("kernelspec") or {}).get("language") or "python"
    src = lambda v: "".join(v) if isinstance(v, list) else (v or "")
    units = []
    for k, c in enumerate(nb.get("cells", []), 1):
        kind = c.get("cell_type", "code"); parts, images = [], []
        if kind == "code":
            parts.append(f"```{lang}\n{src(c.get('source')).rstrip()}\n```")
            for o in c.get("outputs", []):
                data = o.get("data") or {}
                if o.get("output_type") == "stream": parts += [Element("<output>"), src(o.get("text")).rstrip(), Element("</output>")]
                elif o.get("output_type") == "error": parts += [Element(f"<output error=\"{attr(o.get('ename', ''))}\">"), attr(o.get("evalue", "")), Element("</output>")]
                for mime in ("image/png", "image/jpeg"):
                    if mime in data:
                        dst = Path(out) / "media" / f"cell{k:03d}-{len(images) + 1}.png"
                        if not dst.exists(): save_png(Image.open(io.BytesIO(base64.b64decode(src(data[mime])))), dst, 2000)
                        images.append(dst.relative_to(out).as_posix()); break
                else:
                    if "text/plain" in data and o.get("output_type") in ("execute_result", "display_data"):
                        parts += [Element("<output>"), src(data["text/plain"]).rstrip(), Element("</output>")]
        else:
            parts.append(src(c.get("source")).rstrip())
        units.append({"id": f"c{k}", "kind": "cell", "n": k, "title": kind, "parts": parts, "images": images})
    return units, {"page_pdf": None}

def tiff_to_pdf(path, out_pdf):
    """Multi-page TIFF (scanner and fax output): every frame becomes a PDF page, so the PDF pipeline gives page images."""
    from PIL import Image, ImageSequence
    if Path(out_pdf).exists(): return str(out_pdf)
    im = Image.open(path); frames = [f.convert("RGB") for f in ImageSequence.Iterator(im)]
    dpi = im.info.get("dpi", (200, 200))[0] or 200
    frames[0].save(part_path(out_pdf), "PDF", save_all=True, append_images=frames[1:], resolution=float(dpi))
    return str(put(part_path(out_pdf), out_pdf))

# ----------------------------------------------------------------------------- unit tags and the cache entry of a file
def unit_tag(u, total, image=None, image_file=None, empty=False, extra=None):
    k = u["kind"]; a = []
    if k in ("page", "slide"): a += [f'n="{u["n"]}"', f'of="{total}"'] + ([f'title="{attr(u["title"])}"'] if k == "slide" and u.get("title") else []) + (['hidden="yes"'] if u.get("hidden") else [])
    elif k == "section": a += [f'n="{u["n"]}"', f'of="{total}"', f'title="{attr(u["title"])}"']
    elif k == "cell": a += [f'n="{u["n"]}"', f'of="{total}"', f'type="{u["title"]}"']
    elif k == "sheet": a += [f'name="{attr(u["title"])}"'] + [f'{x}="{attr(y)}"' for x, y in (u.get("attrs") or {}).items()]
    else: a += [f'title="{attr(u["title"])}"']
    if u.get("removed"): a.append(f'removed="{u["removed"]} invisible characters"')
    if empty and k in ("page", "slide"): a.append('text-layer="none"')
    elif u.get("text_layer"): a.append(f'text-layer="{u["text_layer"]}"')
    a += extra or []
    if image: a += [f'image="{image}"', f'image-file="{image_file}"']
    return f"<{k} " + " ".join(a) + ">"

def unit_block(u, total, body, **kw):
    return unit_tag(u, total, empty=not body.strip(), **kw) + ("\n" + body if body.strip() else "") + f"\n</{u['kind']}>"

def stored_page_pdf(page_pdf, path, out):
    """meta.json's page_pdf: "source" when the pages come from the file itself, else a path inside the cache folder
    (rendered.pdf, converted.pdf). Never an absolute path: the first copy read may be moved or deleted."""
    if not page_pdf: return None
    return "source" if Path(page_pdf) == path else Path(page_pdf).relative_to(out).as_posix()

def for_request(meta, path, out):
    """A cache entry as one request sees it. The entry is shared by every copy of these bytes, so it is named after
    the file asked for and renders from it."""
    at = lambda f: str(path) if f == "source" else (str(out / f) if f else None)
    return meta | {"name": path.name, "source": str(path), "cache": str(out), "page_pdf": at(meta.get("page_pdf")), "deck": at(meta.get("deck"))}

def leave_to_harness(path):
    """Raise HandedBack for a kind of file xread does not read: Word files, in the new and the old
    formats, and Apple Pages files."""
    pipe, fam = sniff(path)
    if WORD not in (pipe, fam): return
    # The line names the boundary and not a way to read the file: that is the harness's own business.
    how = "a Word file. xread does not read Word files" if pipe != "convert-lo" else "an Apple Pages file. xread does not read Pages files"
    raise HandedBack(f"{path.name} is {how}.")

def convert(path, export=False):
    """The cache entry of a file, made on first use. A presentation is entered with its text only (meta "export":
    "pending"); export=True adds PowerPoint's export to PDF, which gives page images and the label for text in the
    colour of its background, and export=[slide numbers] adds it for these slides alone ("some").
    render() asks for it only when a result needs it, because it takes seconds."""
    path = Path(path).resolve(); leave_to_harness(path); sha256, size = file_sha256(path), path.stat().st_size
    out = CACHE / cache_key(sha256)
    enough = lambda m: m is not None and (not export or m.get("export") not in ("pending", "some") or
                                          (export is not True and set(export) <= set(m.get("exported") or ())))
    meta = stored_entry(out, path, sha256, size)
    if not enough(meta):
        with EntryLock(out):  # one process converts; the others wait here, then find its entry
            meta = stored_entry(out, path, sha256, size)
            if meta is None:
                meta = build(path, sha256, size, out)
                if meta["export"] and meta["converted"]: export = True  # an older format: Office has it open, the export comes in the same go
            if not enough(meta): meta = add_export(for_request(meta, path, out), path, out, export)
    return for_request(meta, path, out)

def stored_entry(out, path, sha256, size):
    """The entry's meta.json if the entry is complete and holds this file (checked against its SHA-256 and size, risk
    R4), else None."""
    try: meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError): return None
    if (meta.get("sha256"), meta.get("size")) != (sha256, size): return None
    with contextlib.suppress(OSError): os.utime(out / "meta.json")  # used now (clean_cache)
    trace(f"cache hit {out.name} for {path.name}"); return meta

def write_units(out, units, texts, changed=None):
    """The entry's text files, each whole and in place, so that a read running beside it finds every file: a file per unit (changed:
    only these ids), all of them in one, and units.json."""
    (out / "units").mkdir(exist_ok=True)
    for u in units:
        if changed is None or u["id"] in changed: write_text(out / "units" / (re.sub(r"[^A-Za-z0-9_.-]+", "_", u["id"]) + ".md"), unit_block(u, len(units), texts[u["id"]]))
    write_text(out / "doc.md", "\n".join(unit_block(u, len(units), texts[u["id"]]) for u in units))
    write_text(out / "units.json", json.dumps({u["id"]: texts[u["id"]] for u in units}, ensure_ascii=False))

def add_export(meta, path, out, export):
    """Under the entry's lock: a presentation that is entered with its text gets its export to PDF, of the slides in export alone
    or of the whole deck (True), and the texts that the export's pages show in the colour of their background their label. The deck
    is read again only for slides with such text. The whole deck also when some slides are hidden (which page is which then follows
    from the count of pages), after a first export of some slides, and with LibreOffice."""
    units = meta["units"]; alone = export if export is not True and meta["export"] == "pending" and detect_renderer() == "office" and not any(u.get("hidden") for u in units) else ()
    src = str(out / f"converted.{SLIDES}") if meta["converted"] else str(path)
    pdf = office_to_pdf(src, str(out / "rendered.pdf"), alone, len(units))
    some = bool(pdf) and Path(pdf).name == "slides.pdf"
    if some:
        for u in units: u["page"] = u["n"] if u["n"] in alone else None
    elif pdf: slide_pages(units, pdf)
    pale = {k: t for k, t in export_pale_text(pdf, [u["page"] for u in units if u.get("page")]).items() if t} if pdf else {}
    pale = {u["n"]: pale[u["page"]] for u in units if u.get("page") in pale}
    if pale:
        texts = unit_texts(meta)
        for v in normalize_pptx(meta["deck"], out, set(pale), pale)[0]:
            texts[v["id"]], _ = unit_text(v["parts"]); units[v["n"] - 1]["chars"] = len(texts[v["id"]])
        write_units(out, units, texts, {f"s{n}" for n in pale})
    meta |= {"units": units, "chars": sum(u["chars"] for u in units), "pages": len(open_pdf(pdf)) if pdf else 0, "page_pdf": stored_page_pdf(pdf, path, out),
             "deck": stored_page_pdf(meta["deck"], path, out), "export": "some" if some else "done", "exported": sorted(alone) if some else None, "renderer": detect_renderer() if pdf else None}
    write_text(out / "meta.json", json.dumps(meta, ensure_ascii=False, indent=1))
    trace(f"exported {'slides ' + ', '.join(map(str, sorted(alone))) if some else 'the whole deck'}: {pdf or 'failed'}; {len(pale)} slides with text in the colour of their background")
    return meta

def build(path, sha256, size, out):
    """Make the cache entry for one file, under the entry's lock: convert and normalize it, then write the unit files and,
    last, meta.json, whose presence marks the entry complete. A presentation gets its export later (add_export)."""
    if (out / "meta.json").exists():  # a damaged entry, or one holding another file: none of its files may be reused
        trace(f"cache entry {out.name} does not hold {path.name}; made again")
        for child in out.iterdir():
            if child.name != ".lock": shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(missing_ok=True)
    ext = path.suffix.lower(); pipe, fam = sniff(path)
    trace(f"cache miss {out.name} for {path.name}; sniff -> pipeline {pipe}" + (f", family {fam}" if fam else ""))
    try: pipe, units, extra, converted = run_pipeline(path, out, pipe, fam)
    except Unreadable: raise
    except Exception as e:
        line = damage_line(e, path.name, fam or pipe)
        if line: raise Unreadable(line, "page" if "load page" in str(e) else None) from e
        raise
    for u in units:  # the one place where a unit's pieces become its text
        u["text"], removed = unit_text(u.pop("parts"))
        if removed: u["removed"] = removed
    pages = 0
    if extra.get("page_pdf"):
        pages = len(open_pdf(extra["page_pdf"]))
    write_units(out, units, {u["id"]: u["text"] for u in units})
    meta = {"engine": VERSION, "settings": settings(), "source": str(path), "name": path.name, "sha256": sha256, "size": size,
            "format": ext.lstrip(".") or pipe, "converted": converted,
            "pages": pages, "page_pdf": stored_page_pdf(extra.get("page_pdf"), path, out), "not_read": extra.get("not_read") or [],
            "encoding": extra.get("encoding"),  # of a text or web page: what its envelope says when the file does not tell it
            "export": extra.get("export"),  # a presentation: "pending" (text only so far), "some" (the slides in "exported") or "done"
            "deck": stored_page_pdf(extra.get("deck"), path, out),  # a presentation: the file its text and pictures come from
            "renderer": (detect_renderer() if extra.get("page_pdf") and pipe != "pdf" and pipe != "tiff" else None),
            "units": [{k: v for k, v in u.items() if k != "text"} | {"chars": len(u["text"])} for u in units],
            "chars": sum(len(u["text"]) for u in units), "cache": str(out)}
    write_text(out / "meta.json", json.dumps(meta, ensure_ascii=False, indent=1))  # last: the entry is complete from here on
    trace(f"normalized {len(units)} units ({units[0]['kind'] if units else '-'}); converted={converted}; page images from {extra.get('page_pdf') or 'none'}")
    return meta

def not_read_parts(path, pipe):
    """What a file holds that xread does not return: [(what, where it is)], for the <not-covered> note.
    Only parts that neither the text nor the page images show: comments, macros, a PDF's attached files.
    Never fails a read: when the check fails, the note says that it did."""
    out = []
    try:
        if pipe in (SLIDES, SHEET):
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
                count = lambda parts, rx: sum(len(re.findall(rx, z.read(n).decode("utf-8", "replace"))) for n in parts)
                some = lambda n, one, many=None: f"{n} {one if n == 1 else (many or one + 's')}"
                if pipe == SHEET:
                    parts = [x for x in names if re.fullmatch(r"xl/(?:comments/)?comments?\d*\.xml", x)]  # Excel: xl/comments1.xml; openpyxl: xl/comments/comment1.xml
                    n = count(parts, r"<comment\b")
                    if n: out.append((some(n, "cell comment"), parts[0] if len(parts) == 1 else "xl/comments*.xml"))
                else:
                    parts = [x for x in names if x.startswith("ppt/comments/") and x.endswith(".xml")]
                    n = count(parts, r"<(?:\w+:)?cm\b")
                    if n: out.append((some(n, "comment"), "ppt/comments/"))
                vba = [x for x in names if x.endswith("vbaProject.bin")]
                if vba: out.append(("macros (VBA)", vba[0]))
        elif pipe == "pdf":
            import pypdfium2.raw as raw
            files = raw.FPDFDoc_GetAttachmentCount(open_pdf(str(path)).raw); notes = 0
            marks = (raw.FPDF_ANNOT_HIGHLIGHT, raw.FPDF_ANNOT_UNDERLINE, raw.FPDF_ANNOT_SQUIGGLY, raw.FPDF_ANNOT_STRIKEOUT, raw.FPDF_ANNOT_CARET)
            for _, page in every_page(str(path)):
                for k in range(raw.FPDFPage_GetAnnotCount(page.raw)):
                    a = raw.FPDFPage_GetAnnot(page.raw, k); kind = raw.FPDFAnnot_GetSubtype(a)
                    # a sticky note, or a mark with a note of its own: the page image shows at most an icon
                    if kind == raw.FPDF_ANNOT_TEXT or (kind in marks and raw.FPDFAnnot_GetStringValue(a, b"Contents", None, 0) > 2): notes += 1
                    raw.FPDFPage_CloseAnnot(a)
            if files: out.append((f"{files} attached file{'s' if files > 1 else ''}", "the PDF's embedded files"))
            if notes: out.append((f"{notes} comment{'s' if notes > 1 else ''}", "the pages' annotations"))
    except Exception as e:
        trace(f"not_read_parts failed: {type(e).__name__}")
        where = {SLIDES: "ppt/comments/", SHEET: "xl/comments*.xml"}.get(pipe, "the pages' annotations and the PDF's embedded files")
        out.append((f"comments, {'attached files' if pipe == 'pdf' else 'macros'} (xread's check for them failed; there may be none)", where))
    return out

def run_pipeline(path, out, pipe, fam):
    """Convert if needed, then run the family's pipeline: (pipeline, units, extra, how it was converted)."""
    converted = None
    if pipe == "convert" and fam == SHEET:  # .xls .xlt .xlsb .ods: read as they are, never converted
        if open(path, "rb").read(8) == OLE2: what, reader = "an Excel 97-2003 workbook", normalize_xls
        elif "xl/workbook.bin" in zipfile.ZipFile(path).namelist(): what, reader = "an Excel binary workbook", normalize_xlsb
        else: what, reader = "an OpenDocument spreadsheet", normalize_ods
        try: units, extra = reader(path, out)
        except Unreadable: raise
        except Exception as e:
            if type(e).__name__ == "XLRDError" and "encrypted" in str(e): raise Unreadable(f"{path.name} is password-protected; ask the user for a copy without a password.") from e
            log_error(path.name)
            raise Unreadable(f"{path.name} is {what} that xread could not read ({type(e).__name__}); do not retry. "
                             "Read it another way, or ask the user to save it as .xlsx or PDF, then read that.") from e
        return fam, units, extra, None
    if pipe in ("convert", "convert-lo"):  # older or other formats -> the modern file of the same family, then that family's pipeline
        conv = office_convert(path, out / f"converted.{fam}", fam, ("libreoffice:" + find_soffice()) if pipe == "convert-lo" else None)
        if not conv:
            how = "Microsoft Office or LibreOffice" if not detect_renderer() else f"{detect_renderer().split(':')[0]}, which failed on it"
            raise Unreadable(f"{path.name} needs conversion to .{fam} by {how}; ask the user to save it as .{fam} or PDF, then read that.")
        pipe, converted, src = fam, f"{fam} by {'libreoffice' if pipe == 'convert-lo' else detect_renderer().split(':')[0]}", Path(conv)
    else:
        src = path
    if pipe == "pdf": units, extra = normalize_pdf(src, out)
    elif pipe == SLIDES: units, extra = normalize_pptx(as_standard_ooxml(src, out), out)
    elif pipe == SHEET: units, extra = normalize_xlsx(src, out)
    elif pipe == "html": units, extra = normalize_html(src, out)
    elif pipe == "mht": units, extra = normalize_mht(src, out)
    elif pipe == "epub": units, extra = normalize_epub(src, out)
    elif pipe == "ipynb": units, extra = normalize_ipynb(src, out)
    elif pipe == "tiff":
        pdf = tiff_to_pdf(src, out / "converted.pdf"); units, extra = normalize_pdf(Path(pdf), out); converted = "pdf (one page per TIFF frame)"
    elif pipe == "text":
        text, encoding = decoded(src.read_bytes())
        units, extra = [{"id": "doc", "kind": "document", "n": 1, "title": path.name, "parts": [text]}], {"page_pdf": None, "encoding": encoding}
    else: raise Unreadable(f"{path.name} is an image; read it with the image reader, not the document reader.")
    extra = {**extra, "not_read": not_read_parts(src, pipe)} | ({"export": "pending"} if pipe == SLIDES else {})
    return pipe, units, extra, converted

def unit_texts(meta):
    return json.loads((Path(meta["cache"]) / "units.json").read_text(encoding="utf-8"))

# ----------------------------------------------------------------------------- page pictures, contact sheets, zoom
ENCODE_THREADS = 4  # encoding is most of a page image's cost; pdfium itself is not thread-safe

@contextlib.contextmanager
def helpers():
    """ENCODE_THREADS threads for work beside pdfium. Python's garbage collector runs in whichever thread allocates; in one of these
    it would close pdfium's pages while the main thread draws, which crashed 3 of 32 first reads of one PDF."""
    import gc
    from concurrent.futures import ThreadPoolExecutor
    on = gc.isenabled(); gc.disable()
    try:
        with ThreadPoolExecutor(ENCODE_THREADS) as pool: yield pool
    finally:
        if on: gc.enable()

# The engine kept by the MCP server (serve) also keeps WORKERS processes that draw pages: pdfium is not thread-safe, so pages are
# drawn side by side only in processes of their own. A one-off engine (readjson) has none: starting them costs more than they save.
WORKERS = int(os.environ.get("XREAD_WORKERS") or min(4, (os.cpu_count() or 2) // 2))
POOL = None

def worker_start():
    """In a worker, once: end when the engine is gone (it may be killed after a timeout), so that no worker stays behind."""
    import multiprocessing, threading
    engine = multiprocessing.parent_process()
    threading.Thread(target=lambda: (engine.join(), os._exit(0)), daemon=True).start()
    import pypdfium2, PIL.Image, PIL.WebPImagePlugin  # noqa: loaded before the first page

def draw_batch(job):
    """In a worker: pages [(number, file, scan, pixels on the long side)] drawn to their files; cells [(number, width, height)] returned as {number: (size, RGB bytes)}."""
    pdf, pages, cells = job; doc = open_pdf(pdf); drawn = {}
    try:
        for n, dst, scan, side in pages:
            page = doc[n - 1]; save_page_image(page.render(scale=side / max(page.get_width(), page.get_height())).to_pil(), Path(dst), scan)
        for n, cw, ch in cells:
            page = doc[n - 1]; im = page.render(scale=min(cw / page.get_width(), ch / page.get_height())).to_pil().convert("RGB"); drawn[n] = (im.size, im.tobytes())
    finally: doc.close()
    return drawn

def in_pool(pdf, pages=(), cells=()):
    """draw_batch shared out over the workers; {} when there are none, or when they died: the caller then draws what is missing itself."""
    global POOL
    from concurrent.futures.process import BrokenProcessPool
    drawn = {}
    if POOL and len(pages) + len(cells) > 1:
        jobs = [(str(pdf), pages[i::WORKERS], cells[i::WORKERS]) for i in range(WORKERS)]
        try:
            for r in POOL.map(draw_batch, [j for j in jobs if any(j[1:])]): drawn |= r
        except BrokenProcessPool: POOL = None
    return drawn

def render_pages(pdf_path, out_dir, numbers, scans, side):
    """Page images (XREAD_PAGE_FORMAT, save_page_image) for the given page numbers (cached), side pixels on their long side. pdfium draws the pages one after another;
    their encoding runs in ENCODE_THREADS threads, which writes the same files 3x faster for 20 pages."""
    suffix = page_suffix(); file_of = lambda p: Path(out_dir) / f"p{p:03d}{suffix}"
    in_pool(pdf_path, pages=[(p, str(file_of(p)), p in scans, side) for p in dict.fromkeys(numbers) if not file_of(p).exists()])
    doc = open_pdf(str(pdf_path)); paths = []
    with helpers() as pool:
        jobs = []
        for p in numbers:
            dst = file_of(p)
            if not dst.exists():
                if len([j for j in jobs if not j.done()]) >= 2 * ENCODE_THREADS:  # drawn pages waiting: at most 8 (~8 MB each)
                    next(j for j in jobs if not j.done()).result()
                page = doc[p - 1]
                jobs.append(pool.submit(save_page_image, page.render(scale=side / max(page.get_width(), page.get_height())).to_pil(), dst, p in scans))
            paths.append(dst)
        for j in jobs: j.result()  # an encoding error is raised here, as before
    doc.close(); return paths

# Contact sheets: an overview of the document, like a table of contents,
# to find the pages to read; the page is then read in full. Up to 20 pages per sheet, each label drawn inside the image; equal cells with
# gaps (MultipanelVQA, ACL 2024: neighbouring panels interfere). A sheet stays within MAX_SIDE on both sides (so within Codex's 2,500
# patches of 32 px) and under Claude Code's 512,000-byte budget. How many pages a sheet takes follows from the page's size: as
# many as keep the scale at which an A4 or letter page is found, 20 of these, 12 of A3, never under 4.
SHEET_CELLS, SHEET_CELLS_MIN = 20, 4
SHEET_DPI = 28            # an A4 page on a sheet of 20 has 28.6 DPI
SHEET_AUTO = 5            # automatic sheets: the first 5 (100 A4 pages); a note names the rest
SHEET_AUTO_SHARE = 0.9    # automatic when at least this share of the pages has no text
SHEET_MAX_BYTES = 500000
SHEET_GAP, SHEET_BAND = 12, 40  # pixels between cells; height of the label band above each thumbnail
SHEET_HEADER = 40  # the band across the top of a sheet that states its limit

def sheet_grid(width_pt, height_pt):
    """(columns, rows, cell width, cell height) of a full sheet of pages of this size, the sheet within MAX_SIDE: the most pages, SHEET_CELLS
    at most, that keep SHEET_DPI; for pages too large for that, 2 by 2. Among equal numbers the largest scale."""
    def at(cols, rows):
        s = min((MAX_SIDE - SHEET_GAP * (cols + 1)) / cols / width_pt, ((MAX_SIDE - SHEET_HEADER - SHEET_GAP * (rows + 1)) / rows - SHEET_BAND) / height_pt)
        return s, (cols, rows, max(1, int(width_pt * s)), max(1, int(height_pt * s)))
    fit = [(c * r, *at(c, r)) for c in range(1, SHEET_CELLS + 1) for r in range(1, SHEET_CELLS // c + 1) if c * r >= SHEET_CELLS_MIN and at(c, r)[0] * 72 >= SHEET_DPI]
    return max(fit)[2] if fit else at(2, 2)[1]

def sheet_size(page_pdf, cells):
    """The size in points of the pages on a document's sheets: the middle one by area, so that a cover of another size does not decide."""
    doc = open_pdf(str(page_pdf)); sizes = sorted((doc.get_page_size(n - 1) for _, n in cells if n), key=lambda s: s[0] * s[1])
    return sizes[len(sizes) // 2] if sizes else (612, 792)

def sheet_limit(width_pt, height_pt, cw, ch):
    """(scale of a thumbnail against a page image, smallest print in points still legible on it): the same 8-px rule as a
    shrunk page's note."""
    s = min(cw / width_pt, ch / height_pt)  # thumbnail pixels per point
    return s / (MAX_SIDE / max(width_pt, height_pt)), 8 / s

def sheet_image_bytes(img):
    """(bytes, suffix) of a contact sheet: lossy, since thumbnails are for finding pages; quality lowered until the sheet is
    under SHEET_MAX_BYTES. WebP unless XREAD_PAGE_FORMAT says the model server cannot decode it; then JPEG, which every
    server decodes (a PNG of photo thumbnails is over 1 MB)."""
    opts, suffix = (WEBP_LOSSY, ".webp") if PAGE_FORMAT == "webp" else ({"format": "JPEG"}, ".jpg")
    q = PAGE_QUALITY; data = encode(img, **opts | {"quality": q})
    while len(data) > SHEET_MAX_BYTES and q > 25: q -= 10; data = encode(img, **opts | {"quality": q})
    return data, suffix

def save_sheet(img, stem):
    data, suffix = sheet_image_bytes(img); return write_new(stem.with_name(stem.name + suffix), data)

def unbroken(cells):
    """Whether these pages follow each other: the first and the last then say which they are."""
    return int(cells[-1][0][1:]) - int(cells[0][0][1:]) == len(cells) - 1

def contact_sheets(page_pdf, cells, out_dir, sheets):
    """Contact sheets for the first cells [(label, page number in page_pdf or None for a page that has no image)], at most `sheets` of them;
    returns (their files, pages per sheet, sheet_limit of a page on them). pdfium draws the pages one after another, or the kept engine's
    workers do; the sheets are encoded in threads."""
    from PIL import Image, ImageDraw, ImageFont
    doc = open_pdf(str(page_pdf)); out = Path(out_dir); jobs, files = [], []
    pw, ph = sheet_size(page_pdf, cells); cols, full, cw, ch = sheet_grid(pw, ph); per = cols * full; scale, legible = sheet_limit(pw, ph, cw, ch); cells = cells[:per * sheets]
    stamp = f"OVERVIEW ONLY. Thumbnails at {scale:.2f}x of a page image: print under {legible:.0f} pt is not legible here. Read the page before answering."
    font = ImageFont.load_default(size=SHEET_BAND - 10); small = ImageFont.load_default(size=SHEET_HEADER - 16); room = cols * (cw + SHEET_GAP) - SHEET_GAP
    if small.getlength(stamp) > room: small = ImageFont.load_default(size=(SHEET_HEADER - 16) * room / small.getlength(stamp))  # a narrow sheet would cut the line off
    chunks = [cells[i:i + per] for i in range(0, len(cells), per)]; stem_of = lambda chunk: out / (f"{chunk[0][0]}-{chunk[-1][0]}" + ("" if unbroken(chunk) else "-" + hashlib.sha256(repr(chunk).encode()).hexdigest()[:8]))
    made = lambda chunk: next((f for f in (stem_of(chunk).with_name(stem_of(chunk).name + x) for x in (".webp", ".jpg")) if f.exists()), None)
    drawn = in_pool(page_pdf, cells=[(n, cw, ch) for chunk in chunks if not made(chunk) for _, n in chunk if n])
    with helpers() as pool:
        for chunk in chunks:
            stem = stem_of(chunk); done = made(chunk)
            if done: files.append(done); continue
            rows = -(-len(chunk) // cols)
            sheet = Image.new("RGB", (cols * (cw + SHEET_GAP) + SHEET_GAP, SHEET_HEADER + rows * (ch + SHEET_BAND + SHEET_GAP) + SHEET_GAP), "white")
            d = ImageDraw.Draw(sheet)
            d.rectangle((0, 0, sheet.width - 1, SHEET_HEADER - 1), fill=(40, 40, 40)); d.text((SHEET_GAP, 7), stamp, fill=(255, 255, 255), font=small)
            for k, (label, n) in enumerate(chunk):
                r, c = divmod(k, cols); x = SHEET_GAP + c * (cw + SHEET_GAP); y = SHEET_HEADER + SHEET_GAP + r * (ch + SHEET_BAND + SHEET_GAP)
                d.rectangle((x, y, x + cw - 1, y + SHEET_BAND - 1), fill=(255, 232, 120))  # label band: black on yellow
                d.text((x + 8, y + 3), label if n else f"{label} (no page image)", fill=(0, 0, 0), font=font)
                top = y + SHEET_BAND
                if n:
                    if n in drawn: t = Image.frombytes("RGB", *drawn[n])
                    else: page = doc[n - 1]; t = page.render(scale=min(cw / page.get_width(), ch / page.get_height())).to_pil().convert("RGB")
                    sheet.paste(t, (x + (cw - t.width) // 2, top + (ch - t.height) // 2))
                else:  # a hidden slide: PowerPoint's PDF export leaves it out (slide_pages); a crossed placeholder, as the pptx skill draws
                    d.rectangle((x, top, x + cw - 1, top + ch - 1), fill=(238, 238, 238))
                    d.line((x, top, x + cw - 1, top + ch - 1), fill=(190, 190, 190), width=4); d.line((x, top + ch - 1, x + cw - 1, top), fill=(190, 190, 190), width=4)
                d.rectangle((x - 1, y - 1, x + cw, top + ch), outline=(120, 120, 120))
            jobs.append(pool.submit(save_sheet, sheet, stem)); files.append(jobs[-1])
        files = [f.result() if hasattr(f, "result") else f for f in files]
    doc.close(); return files, per, (scale, legible)

def sheet_cells(meta, units, ids=None):
    """[(label, page number)] of a paged document's units, limited to ids."""
    return [(u["id"], u.get("page", u["n"])) for u in units if ids is None or u["id"] in ids]

def sheet_block(meta, cells, files, per, limit):
    """The text that goes with contact sheets of the first of these cells: one <overview> line per sheet, then a note on how to use them and their limit."""
    cache = Path(meta["cache"]); lines = []; cells, rest = cells[:per * len(files)], cells[per * len(files):]
    for i, f in enumerate(files):
        chunk = cells[i * per:(i + 1) * per]
        lines.append(f'<overview pages="{chunk[0][0]}-{chunk[-1][0]}" image="{i + 1}" image-file="{Path(f).relative_to(cache).as_posix()}"/>')
    k = cells[0][0][0] if cells else "p"
    note = (f"Contact sheets: an overview of the document, like a table of contents: {len(cells)} page thumbnails, {per} per image, "
            f"each labelled with its id. Use them to find the pages to read. The thumbnails are too small to read values or small print: "
            f"at {limit[0]:.2f}x of a page image, print under {limit[1]:.0f} pt is not legible on them. "
            f'Read a page with pages="{k}3" and answer only from the page itself.')
    if rest: note += f' Contact sheets of {rest[0][0]}-{rest[-1][0]}: pages="overview {rest[0][0]}-{rest[-1][0]}".'
    return "\n".join(lines + [f"<note>{note}</note>"])

def blind(meta):
    """Whether at least SHEET_AUTO_SHARE of a paged document's pages or slides have no text: the documents that get contact sheets."""
    units = meta["units"]; texts = unit_texts(meta)
    return bool(units) and units[0]["kind"] in ("page", "slide") and sum(not shown_text(texts[u["id"]]) for u in units) >= SHEET_AUTO_SHARE * len(units)

def sheets_off(name): return Unreadable(f'{name}: contact sheets are turned off (XREAD_CONTACT_SHEETS=off); read pages with pages="p1-p20" instead.')

def render_overview(meta, spec, images, most=None):
    """pages="overview" or "overview p13-p40", or picture="overview" for a long document: contact sheets of the pages asked for, without
    their text, at most `most` sheets (PAGES_PER_READ)."""
    name = meta["name"]; units = meta["units"]
    if not CONTACT_SHEETS: raise sheets_off(name)
    if not images: raise Unreadable(f"{name}: contact sheets are images, and this model has no image input.")
    if not meta.get("page_pdf"):
        raise Unreadable(f"{name}: this {meta['format']} file has no pages to show as contact sheets.")
    every = sheet_cells(meta, units)
    ids = set(parse_pages(spec, units)) if spec else None
    cells = [c for c in every if ids is None or c[0] in ids]
    if not cells: raise Unreadable(f'{name}: no such pages; pages="overview" shows them all, "overview p13-p24" a range.')
    files, per, limit = contact_sheets(meta["page_pdf"], cells, Path(meta["cache"]) / "overview", most or PAGES_PER_READ); last = cells[:per * len(files)][-1][0]
    trace(f"render overview: {cells[0][0]} to {last} in {len(files)} sheets of {per}")
    text = envelope(meta, read=f"overview {cells[0][0]}-{last}", images=len(files)) + "\n" + sheet_block(meta, cells, files, per, limit) + "\n</xread>"
    return {"mode": "overview", "text": text, "images": [str(f) for f in files]}

# Zoom: a page image smaller than its page says so, and region= shows an area again.
ZOOM_MAX_SCALE = 4.0  # pixels per point for a region of a page: 288 dpi
IMAGE_MAX = 2000      # pixels on a side for an area of an image file (pi's own cap for images)


def parse_region(name, value):
    """region="x0,y0,x1,y1": fractions 0-1 of the image the model saw (the page as displayed, after /Rotate), origin top-left."""
    try:
        box = tuple(float(v) for v in str(value).split(","))
        ok = len(box) == 4 and 0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1
    except ValueError: ok = False
    if not ok:
        raise Unreadable(f'{name}: region must be four fractions x0,y0,x1,y1 between 0 and 1 of the image you saw (origin top-left), '
                         f'with x0 < x1 and y0 < y1, as in region="0,0,0.5,0.25".')
    return box


def box_text(box):
    return ",".join(f"{v:g}" for v in box)


def region_of_page(pdf, n, box, out_dir):
    """The area box of page n drawn again from the PDF, at most MAX_SIDE px and ZOOM_MAX_SCALE px per point.
    Returns (file, (width, height), pixels per point)."""
    from PIL import Image
    page = open_pdf(str(pdf))[n - 1]; w, h = page.get_size(); x0, y0, x1, y1 = box  # size as displayed, after /Rotate
    scale = min(ZOOM_MAX_SCALE, MAX_SIDE / max((x1 - x0) * w, (y1 - y0) * h, 1e-6))
    stem = Path(out_dir) / f"p{n:03d}-{hashlib.sha256(box_text(box).encode()).hexdigest()[:10]}"
    dst = zoom_file(stem) or save_zoom(page.render(scale=scale, crop=(x0 * w, (1 - y1) * h, (1 - x1) * w, y0 * h)).to_pil(), stem)  # crop: left, bottom, right, top
    with Image.open(dst) as im: size = im.size
    return dst, size, scale


def render_region_of_image(path, region):
    """region= on an image file: that area at the file's own pixels, at most IMAGE_MAX px on a side."""
    from PIL import Image
    path = Path(path); box = parse_region(path.name, region)
    with Image.open(path) as im:
        W, H = im.size; crop = im.crop((round(box[0] * W), round(box[1] * H), round(box[2] * W), round(box[3] * H))); crop.load()
    scale = min(1.0, IMAGE_MAX / max(crop.size)); out = CACHE / "regions"
    stem = out / f"{file_sha256(path)[:16]}-{hashlib.sha256(box_text(box).encode()).hexdigest()[:10]}"
    dst = zoom_file(stem) or save_zoom(crop, stem, IMAGE_MAX)
    with Image.open(dst) as im: size = im.size
    text = (f'<xread file="{attr(path.name)}" format="{path.suffix.lstrip(".").lower()}" region="{box_text(box)}" images="1" cache="{attr(out)}">\n'
            f'<region covers="{box_text(box)}" image="1" image-file="{dst.name}" size="{size[0]}x{size[1]}" scale="{scale:.2f}"/>\n</xread>')
    return {"mode": "region", "text": text, "images": [str(dst)]}


def render_region(meta, spec, box):
    """region= on a document: one page or slide with a page image, drawn again from page_pdf (region_of_page)."""
    units = meta["units"]; k0 = units[0]["kind"] if units else "document"; cache = Path(meta["cache"]); name = meta["name"]
    if k0 in ("page", "slide"):
        sel = [u for u in units if u["id"] in parse_pages(spec, units)] if spec else (units if len(units) == 1 else [])
        if len(sel) != 1: raise Unreadable(f'{name}: region zooms into one page; ask for one page with pages="{units[0]["id"][0]}3" and region.')
        label, n = sel[0]["id"], sel[0].get("page", sel[0]["n"])
    else:
        raise Unreadable(f"{name}: region works on a page or slide that has a page image, or on an image file; this {meta['format']} file has none.")
    if not meta.get("page_pdf") or not n: raise Unreadable(f"{name}: {label} has no page image to zoom into.")
    dst, size, scale = region_of_page(meta["page_pdf"], n, box, cache / "regions")
    trace(f"render region {box_text(box)} of {label}: {size[0]}x{size[1]} px at {scale:.2f} px/pt")
    area = f'<region of="{label}" covers="{box_text(box)}" image="1" image-file="{dst.relative_to(cache).as_posix()}" size="{size[0]}x{size[1]}" scale="{scale:.2f}"/>\n'
    return {"mode": "region", "text": envelope(meta, read=label, region=box_text(box), images=1) + "\n" + area + "</xread>", "images": [str(dst)]}

# ----------------------------------------------------------------------------- pages=: which units a value names
def parse_pages(spec, units, report=None):
    """The unit ids a pages value names: "p3", "p3-p5", "s2,s7", a unit's id or title; a bare number or range is a page or
    a slide ("3-5"), as Claude Code's Read and Grok Build's read_file take their pages. report, a dict, receives
    "unknown" (parts not understood) and "missing" (ranges asked for that the document does not have)."""
    ids = [u["id"] for u in units]; have = set(ids); want = []; unknown, missing = [], []
    prefix = ids[0][0] if ids and re.match(r"^[ps]\d+$", ids[0]) else None
    for part in (spec or "").split(","):
        part = part.strip()
        if not part: continue
        named = [part] if part in have else [i for i, u in zip(ids, units) if u.get("title", "").lower() == part.lower()]
        m = re.match(r"^([ps])?\s*(\d+)(?:\s*-\s*[ps]?\s*(\d+))?$", part, re.I)
        if named: want += named
        elif m and (m.group(1) or prefix):
            pre = (m.group(1) or prefix).lower(); a, b = sorted((int(m.group(2)), int(m.group(3) or m.group(2))))
            got = [f"{pre}{k}" for k in range(a, min(b, a + len(ids)) + 1) if f"{pre}{k}" in have]
            want += got
            if len(got) < b - a + 1:  # the part of the range that does not exist
                first = next((k for k in range(a, b + 1) if f"{pre}{k}" not in have), a)
                missing.append(f"{pre}{first}" if first == b else f"{pre}{first}-{pre}{b}")
        else: unknown.append(part)
    if report is not None: report["unknown"], report["missing"] = unknown, missing
    return list(dict.fromkeys(want))

def span_of(units):
    """How a document's units are named, for a message: "3 pages (p1-p3)", "sheets: Data, Notes"."""
    k = units[0]["kind"] if units else "document"
    if k in ("page", "slide"): return f'{len(units)} {k}{"s" if len(units) != 1 else ""} ({units[0]["id"]}-{units[-1]["id"]})' if len(units) > 1 else f'1 {k} ({units[0]["id"]})'
    names = ", ".join(str(u.get("title") or u["id"]) for u in units[:12]) + (f", and {len(units) - 12} more" if len(units) > 12 else "")
    return f"{k}s: {names}"

def refuse_pages(meta, spec, units, report):
    """One line for a pages value that selects nothing: what the document has, and how to ask."""
    name = meta["name"]; k = units[0]["kind"] if units else "document"; shown = attr(spec)
    if k in ("page", "slide"):
        x = units[0]["id"][0]
        if report.get("missing") and not report.get("unknown"):
            return Unreadable(f'{name} has {span_of(units)}; pages="{shown}" is past the end. Read it with pages="{units[0]["id"]}-{units[min(len(units), PAGES_PER_READ) - 1]["id"]}" or find the pages with pages="find:<words>".')
        return Unreadable(f'{name}: pages="{shown}" is not understood. Read it with pages="{x}3-{x}5", "{x}2,{x}7" or "3-5", or find the pages with pages="find:<words>"; the document has {span_of(units)}.')
    if k == "sheet":
        first = units[0]["id"]
        return Unreadable(f'{name}: pages="{shown}" is not understood. Read it with a sheet name ("{first}"), rows ("{first}!100:200"), columns ("{first}!C:F") or a cell range ("{first}!C5:F20"), or find rows with pages="find:<words>"; {span_of(units)}.')
    return Unreadable(f'{name}: pages="{shown}" is not understood. Read it without pages, or find text with pages="find:<words>"; it has {span_of(units)}.')

def id_ranges(units):
    """The read= value: the ids of the units returned, in document order, consecutive runs joined (p2-p4,p7)."""
    runs = []
    for u in units:
        if runs and u["id"][0] == runs[-1][-1]["id"][0] and u["n"] == runs[-1][-1]["n"] + 1: runs[-1].append(u)
        else: runs.append([u])
    return ",".join(r[0]["id"] if len(r) == 1 else f'{r[0]["id"]}-{r[-1]["id"]}' for r in runs)

# ----------------------------------------------------------------------------- find: the search
def cut_line(line, around=None):
    """One line for a find result: spaces collapsed, cut to FIND_LINE_CHARS characters, around the match when it has one."""
    line = re.sub(r"\s+", " ", line).strip()
    if len(line) <= FIND_LINE_CHARS: return line
    i = max(0, line.lower().find(around.lower())) if around else 0
    start = max(0, min(i - (FIND_LINE_CHARS - len(around or "")) // 2, len(line) - FIND_LINE_CHARS)) if around else 0
    return ("…" if start else "") + line[start:start + FIND_LINE_CHARS] + ("…" if start + FIND_LINE_CHARS < len(line) else "")

def find_groups(text, matches, around=None):
    """The matching lines of one unit, each with FIND_CONTEXT lines of text (or around, whole lines then) before and after it, as `grep -C` and pdfgrep
    print them: groups that touch are joined, empty lines do not count. The answer often stands next to the match.
    Returns [(lines, matches in the group, text offset of the first match)]."""
    lines, pos = [], 0  # (start offset, end offset, text) of each line that is not empty
    for raw in text.split("\n"):
        if raw.strip(): lines.append((pos, pos + len(raw), raw))
        pos += len(raw) + 1
    if not lines: return []
    starts = [a for a, _, _ in lines]
    at = lambda off: max(0, bisect.bisect_right(starts, off) - 1)
    spans = []  # [first line, last line, matches, offset, {line index: matched text}] with context, joined where they touch
    for m in matches:
        i, j = at(m.start()), at(max(m.start(), m.end() - 1)); near = FIND_CONTEXT if around is None else around; lo, hi = max(0, i - near), min(len(lines) - 1, j + near)
        marks = {k: re.sub(r"\s+", " ", m.group(0)).strip() if i == j else None for k in range(i, j + 1)}
        if spans and lo <= spans[-1][1] + 1: spans[-1][1] = max(spans[-1][1], hi); spans[-1][2] += 1; spans[-1][4].update(marks)
        else: spans.append([lo, hi, 1, m.start(), marks])
    return [([cut_line(lines[k][2], marks.get(k)) if around is None else lines[k][2] for k in range(lo, hi + 1)], n, off) for lo, hi, n, off, marks in spans]

def fitting(groups, most):
    """The first groups that fit into most bytes, at least one."""
    out, used = [], 0
    for g in groups:
        used += sum(len(l.encode("utf-8")) + 1 for l in g[0]) + 3
        if out and used > most: break
        out.append(g)
    return out

def find_rows(text, matches):
    """The matching rows of one sheet: the header line with the column letters, then every row that holds a match,
    cells cut to FIND_CELL_CHARS characters (around the match in the cell that holds it). Returns (header, [(row line, row
    number)], [addresses of the cells that hold a match, as "BJ1"])."""
    lines, pos, rows, cells = text.split("\n"), 0, {}, []
    offs = []
    for raw in lines: offs.append(pos); pos += len(raw) + 1
    header = lines[0] if lines and lines[0].startswith("| row |") else ""
    for m in matches:
        k = max(0, bisect.bisect_right(offs, m.start()) - 1); line = lines[k]; rm = ROW_LINE.match(line)
        if not rm: continue
        col = len(re.findall(r"(?<!\\)\|", line[:m.start() - offs[k]])) - 1  # separators before the match: 1 after the row number
        for d, piece in enumerate(re.split(r"\s*(?<!\\)\|\s*", m.group(0))):  # a phrase over neighbouring cells: each cell's part
            rows.setdefault(k, {}).setdefault(col + d, re.sub(r"\s+", " ", piece).strip())
        if col >= 1 and f"{col_letter(col)}{rm.group(1)}" not in cells: cells.append(f"{col_letter(col)}{rm.group(1)}")
    out = []
    for k in sorted(rows):
        cs = row_cells(lines[k]); cut = []
        for c, v in enumerate(cs):
            if len(v) <= FIND_CELL_CHARS: cut.append(v); continue
            h = rows[k].get(c); i = max(0, v.lower().find(h.lower())) if h else 0
            a = max(0, min(i - (FIND_CELL_CHARS - len(h or "")) // 2, len(v) - FIND_CELL_CHARS)) if h else 0
            cut.append(("…" if a else "") + v[a:a + FIND_CELL_CHARS] + ("…" if a + FIND_CELL_CHARS < len(v) else ""))
        out.append(("| " + " | ".join(cut) + " |", int(ROW_LINE.match(lines[k]).group(1))))
    return header, out, cells

def render_find(meta, query, images=True, picture=None, around=None):
    """pages="find:<words>": grep for documents. The pages, slides or sheets whose own text holds any of the
    |-separated phrases (case and spacing ignored, a phrase may run over a line break), in document order: for a page
    the matching lines with the lines around them; for a slide its whole text; for a sheet the header and the matching rows; for a document
    without pages (a web page, a text file) the hits by the heading they stand under. No images and no paths. What is not shown is counted and named, and pages without text, which
    cannot be searched, are named. A document with no text at all cannot be searched: the result is then the document as
    a read without pages= returns it, after one line that says so."""
    units = meta["units"]; texts = unit_texts(meta); name = meta["name"]
    alts = [a.split() for a in query.split("|") if a.split()]
    if not alts: raise Unreadable(f'{name}: find needs words: pages="find:<words>", alternatives separated by |.')
    rx = re.compile("|".join(r"\s+".join(map(re.escape, a)) for a in alts), re.I)
    # in a sheet the words of a phrase may stand in neighbouring cells of one row: "2012 BMW X5" finds | 2012 | BMW | X5 xDrive35d |
    rx_row = re.compile("|".join(r"[ \t|]+".join(map(re.escape, a)) for a in alts), re.I)
    paged = bool(units) and units[0]["kind"] in ("page", "slide")
    blank = [u for u in units if not searchable(texts.get(u["id"], ""))]
    if len(blank) == len(units):
        # the document itself, not a note that sends the model to the outline: that would cost one more request on every scan
        r = render_result(meta, None, images, picture=picture); head, _, rest = r["text"].partition("\n")
        what = {"page": "its pages have no text layer", "slide": "its slides hold no text"}.get(units[0]["kind"] if units else "", "it holds no text")
        note = f"<note>{name} has no text to search for {query!r}: {what}. This result is the document as a read without pages= returns it.</note>"
        trace(f"render find {query!r}: no text to search, the result is the read without pages=")
        return r | {"text": head + "\n" + note + "\n" + rest}
    hits = [(u, ms) for u in units for ms in [own_matches(rx_row if u["kind"] == "sheet" else rx, texts.get(u["id"], ""))] if ms]
    blocks, size, shown, rest = [], 0, [], []
    most = FIND_MAX_BYTES if around is None else MAX_BYTES - 1000
    room = lambda b: not blocks or size + len(b.encode("utf-8")) <= most
    for u, ms in hits:
        text = texts[u["id"]]
        if around is None and len(shown) >= FIND_MAX_UNITS: rest.append(u); continue
        if u["kind"] == "sheet":
            header, rows, cells = find_rows(text, ms); kept, used = [], len(header) + 80
            for line, n in rows:
                if kept and size + used + len(line.encode("utf-8")) > FIND_MAX_BYTES: break
                kept.append(line); used += len(line.encode("utf-8")) + 1
            if not kept and blocks: rest.append(u); continue
            more = f' shown="{len(kept)}"' if len(kept) < len(rows) else ""
            where = f' cells="{",".join(cells[:20])}{",…" if len(cells) > 20 else ""}"' if cells else ""
            b = f'<hit unit="{attr(u["id"])}" rows="{len(rows)}"{more}{where}>\n' + "\n".join(([header, "|" + "---|" * len(row_cells(header))] if header else []) + kept) + "\n</hit>"
            if len(kept) < len(rows):
                b += (f'\n<note>Sheet "{u["id"]}": {len(rows) - len(kept)} more rows match, from row {rows[len(kept)][1]} on. Narrow the search with more words of the row '
                      f'(the words of a phrase may stand in neighbouring cells), or read rows with pages="{u["id"]}!{rows[len(kept)][1]}:{rows[-1][1]}".</note>')
            blocks.append(b); size += len(b.encode("utf-8")); shown.append(u); continue
        if u["kind"] == "document":  # no pages: the hits by the heading they stand under
            heads = [(h.start(), searchable(h.group(1))) for h in re.finditer(r"^#{1,6} (.+)$", text, re.M)]; by_head = {}
            for m in ms: by_head.setdefault(bisect.bisect_right([a for a, _ in heads], m.start()) - 1, []).append(m)
            parts = [(u["id"], f' heading="{attr(heads[k][1][:120])}"' if k >= 0 else "", by_head[k]) for k in sorted(by_head)]
        else:
            parts = [(u["id"], "", ms)]
        for uid, head, pms in parts:
            groups = find_groups(text, pms, around); kept = groups[:FIND_GROUPS] if around is None else fitting(groups, most)
            body = "\n--\n".join("\n".join(lines) for lines, _, _ in kept)
            more = f' shown="{sum(n for _, n, _ in kept)}"' if len(kept) < len(groups) else ""
            if u["kind"] == "slide":
                # A hit in a presentation is the slide's whole text, cut at FIND_SLIDE_CHARS: with only
                # the lines around the match, models read the slide again for the rest.
                whole = text.strip(); more = ' text="whole slide"'
                body = whole if len(whole) <= FIND_SLIDE_CHARS else whole[:FIND_SLIDE_CHARS] + "\n… (cut: read the slide for the rest)"
            b = f'<hit unit="{attr(uid)}"{head} matches="{len(pms)}"{more}>\n{body}\n</hit>'  # unit text as stored: tag look-alikes were neutralized at conversion
            if not room(b): rest.append(u); break
            blocks.append(b); size += len(b.encode("utf-8"))
        else: shown.append(u)
    due = {u["id"] for u in shown if u.get("pale")}
    if due: check_pages(meta, due); return render_find(meta, query, images, around=around)  # the pages it returns are checked, then the search again on their labelled text
    rest = [u for u in dict.fromkeys(u["id"] for u in rest) for u in [next(x for x in units if x["id"] == u)]]
    if not hits: blocks.append(f"<note>no match for {query!r} in the text of {name} ({span_of(units) if paged or units[0]['kind'] == 'sheet' else 'the whole text'} searched).</note>")
    if rest:
        ids = id_ranges(rest) if paged else ", ".join(u["id"] for u in rest)
        blocks.append(f'<note>Also in: {ids} ({len(rest)} more). Read them with pages="{ids if paged else rest[0]["id"]}", or narrow the search.</note>')
    if blank and paged:  # said, not silent: these pages cannot be searched
        blocks.append(f'<note>Not searched, no text layer: {id_ranges(blank)}. Read them to see their page images.</note>')
    trace(f"render find {query!r}: {len(hits)} units match, {len(shown)} shown")
    return {"mode": "find", "text": envelope(meta, mode="find", find=query, matches=len(hits)) + "\n" + "\n".join(blocks) + "\n</xread>", "images": []}

# ----------------------------------------------------------------------------- outlines, the envelope, windows of a sheet, what is not covered
def render_sheet_outline(meta, units, texts):
    """A workbook whose cell text is over SHEET_OUTLINE_BYTES: each sheet's tag (name, range, characters) and its
    first SHEET_OUTLINE_ROWS rows, then how to read a sheet or find rows."""
    total = sum(len(texts.get(u["id"], "")) for u in units); blocks = []
    for u in units[:SHEET_OUTLINE_SHEETS]:
        lines = texts.get(u["id"], "").splitlines()
        short = lambda c: c if len(c) <= SHEET_OUTLINE_CELL else c[:SHEET_OUTLINE_CELL] + "…"  # a preview: long cells cut
        head = "\n".join(l if k == 1 or not l.startswith("| ") else "| " + " | ".join(short(c) for c in row_cells(l)) + " |"
                         for k, l in enumerate(lines[:SHEET_OUTLINE_ROWS + 2]))  # the table's header and separator lines, then its first rows
        more = f"\n… {len(lines) - SHEET_OUTLINE_ROWS - 2} more rows" if len(lines) > SHEET_OUTLINE_ROWS + 2 else ""
        blocks.append(unit_tag(u, len(units), empty=not head.strip(), extra=[f'chars="{len(texts.get(u["id"], ""))}"']) + ("\n" + head if head else "") + more + "\n</sheet>")
    if len(units) > SHEET_OUTLINE_SHEETS: blocks.append(f"<note>{len(units) - SHEET_OUTLINE_SHEETS} more sheets: " + ", ".join(u["id"] for u in units[SHEET_OUTLINE_SHEETS:]) + ".</note>")
    first = units[0]["id"]
    blocks.append(f'<note>Outline: this workbook has {total:,} characters of cell text, more than one read should carry; shown are the first '
                  f'rows of each sheet, cells cut to {SHEET_OUTLINE_CELL} characters. Read a sheet with pages="{first}" (several: pages="{first},{units[-1]["id"]}"; '
                  f'a large sheet comes about {SHEET_WINDOW_BYTES // 1024} KB of rows at a time), rows with pages="{first}!100:200", columns or cells with '
                  f'pages="{first}!C:F" or "{first}!C5:F20"; find the rows that hold a value with pages="find:<words>".</note>')
    trace(f"render workbook outline: {len(units)} sheets, {total} characters")
    return {"mode": "outline", "text": envelope(meta, mode="outline") + "\n" + "\n".join(blocks) + "\n</xread>", "images": []}

def whole_text(meta, units, texts):
    """A long document with little text, as the whole text of every page or slide in its unit tags, without page
    images; None when the text is over WHOLE_TEXT_BYTES or the result would pass the read's text limit. It takes
    the outline's place (mode="outline"), which shows only the first 70 characters of a page."""
    if sum(len(texts.get(u["id"], "").encode("utf-8")) for u in units) > WHOLE_TEXT_BYTES: return None
    k = units[0]["kind"]
    note = (f"<note>This is the whole text of all {len(units)} {k}s, without their page images. To see a {k} (its pictures, charts "
            f'and layout), read it: pages="{units[min(2, len(units) - 1)]["id"]}".</note>')
    text = (envelope(meta, mode="outline", text="whole") + "\n" + "\n".join(unit_block(u, len(units), texts.get(u["id"], "")) for u in units)
            + "\n" + note + "\n</xread>")
    if len(text.encode("utf-8")) > MAX_BYTES: return None
    trace(f"render whole text in place of the outline: {len(units)} {k}s")
    return {"mode": "outline", "text": text, "images": []}

def outline(meta):
    """Deterministic, no model involved: one line per page/slide with its id, size and the first 70 characters of its own text."""
    units = meta["units"]; texts = unit_texts(meta); lines = []
    if len(units) > 60:
        for i in range(0, len(units), 10):
            chunk = units[i:i + 10]
            lines.append(f"{chunk[0]['id']}-{chunk[-1]['id']}: " + " ".join(str(u["chars"]) for u in chunk) + " chars")
        return "\n".join(lines)
    for u in units:
        peek = re.sub(r"\s+", " ", searchable(texts.get(u["id"], "")))[:70]
        lines.append(f"{u['id']:<4} {u['chars']:>6} chars | " + ("(hidden slide) " if u.get("hidden") else "") + (peek if peek else "(no text layer)"))
    return "\n".join(lines)

def envelope(meta, **kv):
    k0 = meta["units"][0]["kind"] if meta["units"] else "document"
    a = [f'file="{attr(meta["name"])}"', f'format="{meta["format"]}"']
    if k0 in ("page", "slide", "sheet", "section", "cell"): a.append(f'{k0}s="{len(meta["units"])}"')
    if meta.get("encoding"): a.append(f'encoding="{attr(meta["encoding"])}"')
    if meta.get("converted"): a.append(f'converted="{attr(meta["converted"])}"')
    a += [f'{k}="{attr(v)}"' for k, v in kv.items() if v not in (None, "")]
    a.append(f'cache="{attr(meta["cache"])}"')
    return "<xread " + " ".join(a) + ">"

ROW_LINE = re.compile(r"^\| (\d+)(?: \(hidden\))? \|")
A1_RANGE = re.compile(r"^\s*([A-Za-z]{1,3})?(\d+)?(?:\s*[:-]\s*([A-Za-z]{1,3})?(\d+)?)?\s*$")
LAST_ROW = 1048576  # Excel's last row

def col_number(letters):
    n = 0
    for ch in letters.upper(): n = n * 26 + ord(ch) - 64
    return n

def col_letter(n):
    out = ""
    while n > 0: n, r = divmod(n - 1, 26); out = chr(65 + r) + out
    return out

def sheet_range(text):
    """The range after "<sheet>!" in Excel's notation: rows "100:200" or "7", columns "C:F" or "C", cells
    "C5:F20" or "BJ3". Returns ((first row, last row) or None, (first column, last column) or None); None when the text
    is none of these."""
    m = A1_RANGE.match(text or "")
    if not m or not any(m.groups()): return None
    c1, r1, c2, r2 = m.groups(); two = bool(c2 or r2)
    if two and bool(c1) != bool(c2): return None  # "C5:20", "5:F20"
    cols = tuple(sorted((col_number(c1), col_number(c2 or c1)))) if c1 else None
    rows = None
    if r1 or r2:
        a = int(r1) if r1 else 1; b = int(r2) if r2 else (LAST_ROW if two else a)
        rows = tuple(sorted((a, b)))
    return rows, cols

def row_cells(line):
    """The cells of one table line as gfm wrote it ("| 12 | a | b |"); a | inside a cell is written \\|."""
    return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip()[1:-1])]

def sheet_rows(body, rows=None, cols=None, limit=None):
    """A sheet's text cut to a window: the table's header and separator lines, then the rows from rows[0] to
    rows[1] (by row number) and, with cols, only the columns cols[0] to cols[1] (rows with no value there are left out);
    without rows or cols, the first rows. Rows are kept up to limit bytes (SHEET_WINDOW_BYTES by default) and never cut
    inside a row; lines after the table (charts, pictures) stay. Returns (text, (first, last) row shown or None, last row
    of the sheet, last column of the sheet, first row left out by the limit or None)."""
    lines = body.split("\n"); head, table, tail = [], [], []
    for line in lines:
        m = ROW_LINE.match(line)
        if m: table.append((int(m.group(1)), line))
        elif table: tail.append(line)
        else: head.append(line)
    if not table: return body, None, 0, 0, None
    width = len(row_cells(head[0])) - 1 if head else 0
    cand = [(n, l) for n, l in table if not rows or rows[0] <= n <= rows[1]]
    if cols:
        a, b = max(1, cols[0]), min(cols[1], width)
        cut = lambda line: (lambda cs: [cs[0]] + cs[a:b + 1])(row_cells(line))
        head = ["| " + " | ".join(cut(head[0])) + " |", "|" + "---|" * (b - a + 2)] if a <= b and head else head
        cand = [(n, cs) for n, cs in ((n, cut(l)) for n, l in cand) if a <= b and any(cs[1:])]
        cand = [(n, "| " + " | ".join(cs) + " |") for n, cs in cand]
    keep, size, more = [], sum(len(l.encode("utf-8")) + 1 for l in head + tail), None
    for n, l in cand:
        size += len(l.encode("utf-8")) + 1
        if keep and size > (limit or SHEET_WINDOW_BYTES): more = n; break
        keep.append((n, l))
    shown = (keep[0][0], keep[-1][0]) if keep else None
    return "\n".join(head + [l for _, l in keep] + tail), shown, table[-1][0], width, more

def not_covered(meta, r):
    """What this result does not cover, each with the next step (for the rest the harness's own means take over). xread cannot know the question, so it names what it
    knows it did not return: (1) parts of the file it does not read (not_read_parts); (2) for a large workbook, that it
    returns rows and does not calculate over them."""
    notes = []
    parts = meta.get("not_read") or []
    if parts and r["mode"] != "region":
        how = f"it is {parts[0][1]}" if parts[0][1] in (XLS_WHERE, XLSB_WHERE, ODS_WHERE) \
            else ("it is a ZIP of XML parts (" + "; ".join(dict.fromkeys(w for _, w in parts)) + ")") if meta.get("format") != "pdf" and not parts[0][1].startswith("the ") \
            else "use a PDF library in a script (" + "; ".join(dict.fromkeys(w for _, w in parts)) + ")"
        notes.append(f"Not returned by xread: {', '.join(w for w, _ in parts)}. If you need them, read them from the file with your own tools: {how}.")
    units = meta["units"]
    if units and units[0]["kind"] == "sheet" and r["mode"] in ("outline", "read") and sum(u.get("chars", 0) for u in units) > SHEET_OUTLINE_BYTES:
        notes.append("xread returns a sheet's rows; it does not calculate. For a total, a count or a filter over all rows of a large sheet, run a script "
                     "on the file (for example Python with openpyxl in read-only mode, or pandas); the rows shown here give the header and the column letters.")
    return notes

# ----------------------------------------------------------------------------- render: the result of one read
def needs_export(meta, spec, images, region, picture=None):
    """Which export this result of a presentation still needs: False, True (the whole deck) or the numbers of the
    slides it names. None: find:, and a long deck's outline or whole text; and text alone (picture="none"). The whole deck: contact sheets and a short deck whole."""
    if meta.get("export") not in ("pending", "some"): return False
    s = (spec or "").strip()
    if picture == "none" and region is None and not re.match(r"overview\b", s, re.I): return False
    units = meta["units"]; k0 = units[0]["kind"] if units else "document"
    if s and k0 == "slide" and not FIND.match(s) and not re.match(r"overview\b", s, re.I):
        ids = set(parse_pages(s, units)[:PAGES_PER_READ]); named = [u["n"] for u in units if u["id"] in ids]
        if set(named) <= set(meta.get("exported") or ()): return False  # also when it names no slide of this deck: the answer says so
        return named if len(named) < len(units) else True
    if region is not None: return True
    if FIND.match(s):  # nothing to search: the result is the read without pages=
        texts = unit_texts(meta)
        return not any(searchable(texts.get(u["id"], "")) for u in units) and needs_export(meta, None, images, None, picture)
    if s: return True
    if k0 == "slide" and len(units) > WHOLE_MAX: return bool(images) and CONTACT_SHEETS and (picture == "overview" or blind(meta))
    return True

def render(meta, spec=None, images=True, region=None, picture=None, text=None):
    """The tool result: render_result's text and images, then what the result does not cover (not_covered).
    A presentation gets its export to PDF here, when this result needs it (needs_export)."""
    if region is not None or FIND.match(spec or "") or re.match(r"\s*overview\b", spec or "", re.I): text = None  # they say themselves what comes
    if text in ("index", "file") and not picture: picture = "none"
    if text == "none" and picture == "none": raise Unreadable(f'{meta["name"]}: text="none" with picture="none" leaves nothing to return.')
    need = needs_export(meta, spec, images, region, picture)
    if need: meta = convert(meta["source"], export=need)
    r = render_result(meta, spec, images, region, picture, text)
    if meta.get("deck"): write_pictures(meta, r)
    notes = [f"<not-covered>{n}</not-covered>" for n in not_covered(meta, r)]
    seen = {int(n) for n in re.findall(r'^<slide n="(\d+)"', r["text"], re.M)} if r["mode"] in ("read", "region") else {None}
    deck = (meta.get("export") == "pending" or meta.get("export") == "some" and not seen <= set(meta.get("exported") or ())) and meta["units"]
    if deck or r["mode"] == "outline" and any(u.get("pale") for u in meta["units"]):
        # a presentation's label "same colour as the background" is read from the export's pages (slide_text, export_pale_text),
        # a PDF's from the page itself when its text is returned (check_pages)
        notes.insert(0, f"<note>Not labelled in this result: text in the colour of its background. A read of {'slides' if deck else 'pages'}{' with a picture' if deck and picture == 'none' else ''} checks it.</note>")
    if notes and r["text"].endswith("</xread>"):
        r["text"] = r["text"][:-len("</xread>")] + "".join(n + "\n" for n in notes) + "</xread>"
    return r

# The pictures that come with a page's text (picture=). Many pages bring one overview: 20 pictures at full size are
# about 50,000 tokens, which count again with every later request.
PICTURES = ("auto", "page", "small", "overview", "none")
EACH_MAX = 3                              # auto: so many pages bring a picture each at full size; more bring one overview picture of all
SMALL_SIDE = 1000                         # pixels on the long side of a small picture: normal print is legible
PAGES_PER_CALL = max(20, PAGES_PER_READ)  # pages one read returns at most; PAGES_PER_READ of them with a picture each

def pick_pages(meta, spec, picture):
    """Which pages or slides a read returns, and in which form each one's picture comes: {id: form}, the ids past the read's limits, and the
    parts of spec that the document does not have. The form is the one asked for; without one, "page" for up to EACH_MAX pages, and for more
    "overview", but "small" for a page without a text of its own (a scan, also one with a scanner's text), which only its picture shows."""
    units = meta["units"]; texts = unit_texts(meta); by_id = {u["id"]: u for u in units}; report = {}
    asked = list(dict.fromkeys(parse_pages(spec, units, report))) if spec else list(by_id)
    if spec and (report["unknown"] or not asked): raise refuse_pages(meta, spec, units, report)
    if picture == "overview" and not CONTACT_SHEETS: raise sheets_off(meta["name"])
    own = lambda i: bool(shown_text(texts[i])) and not by_id[i].get("text_layer")
    forms, single = {}, 0
    for i in asked:
        form = picture or ("page" if len(asked) <= EACH_MAX else "overview" if own(i) and CONTACT_SHEETS else "small")
        single += form in ("page", "small")
        if len(forms) >= PAGES_PER_CALL or single > PAGES_PER_READ: break
        forms[i] = form
    return forms, asked[len(forms):], report.get("missing")

def page_blocks(meta, forms, images, bare=False):
    """The text of these pages or slides, each with its own picture where its form is "page" or "small". Returns the blocks
    [(text, images it owns, unit)], their image files, and [(id, scale)] of the pages whose picture is smaller than the page."""
    from PIL import Image
    units = meta["units"]; texts = unit_texts(meta); sel = [u for u in units if u["id"] in forms]; cache = Path(meta["cache"]); page_pdf = meta.get("page_pdf") if images else None
    page_of = lambda u: u.get("page", u["n"])  # the unit's page in page_pdf (slide_pages); None: no page shows it
    scans = {page_of(u) for u in sel if page_of(u) and (u.get("text_layer") or not texts[u["id"]].strip())}  # text-layer="none" or "ocr"
    pngs = {}
    for form, folder, side in (("page", "pages", MAX_SIDE), ("small", "pages-small", min(SMALL_SIDE, MAX_SIDE))):
        want = [page_of(u) for u in sel if page_pdf and page_of(u) and forms[u["id"]] == form]
        if want: pngs |= dict(zip(want, render_pages(page_pdf, cache / folder, want, scans, side)))
    sizes = {}
    if pngs:  # page sizes in points as displayed, to tell a page image drawn smaller than its page
        pdoc = open_pdf(str(page_pdf)); sizes = {p: pdoc[p - 1].get_size() for p in pngs}
    blocks, files, shrunk = [], [], []
    for u in sel:
        body = texts[u["id"]]; kw, extra, png = {}, [], pngs.get(page_of(u))
        if png:
            files.append(str(png)); kw = {"image": len(files), "image_file": png.relative_to(cache).as_posix()}
            with Image.open(png) as im: iw, ih = im.size
            pw, ph = sizes[page_of(u)]; s = max(iw, ih) / max(pw, ph)  # pixels per point
            if s < 1:  # fewer pixels than the page has points: small print is lost
                extra = [f'page-size="{round(pw)}x{round(ph)} pt"', f'image-size="{iw}x{ih}"', f'scale="{s:.2f}"']; shrunk.append((u["id"], s))
        if bare and not png: blocks.append(("", 0, u)); continue  # text="none": the pages on an overview need no tag of their own
        full = "" if bare else "\n".join([x for x in [body.strip()] if x] + (pdf_embedded(meta, u) if u["kind"] == "page" else []))
        blocks.append((unit_tag(u, len(units), empty=not body.strip(), extra=extra, **kw) + ("\n" + full if full else "") + f"\n</{u['kind']}>", int(bool(png)), u))
    return blocks, files, shrunk

def overview_cells(meta, forms, images):
    """[(label, page number)] of the pages whose picture is one on an overview; a hidden slide, which no page shows, is not on it."""
    return [c for c in sheet_cells(meta, meta["units"], {i for i, f in forms.items() if f == "overview"}) if c[1]] if images and meta.get("page_pdf") else []

def overview_pictures(meta, cells, before):
    """One picture of all these pages, in place of a picture of each (more than one when the pages are too large for that): the lines
    that go with the pictures, and their files. before: how many images stand before them in the result."""
    cache = Path(meta["cache"]); k = {"p": "page", "s": "slide"}[cells[0][0][0]]
    files, per, limit = contact_sheets(meta["page_pdf"], cells, cache / "overview", len(cells))
    lines = []
    for i, f in enumerate(files):
        c = cells[i * per:(i + 1) * per]; pages = c[0][0] if len(c) == 1 else f"{c[0][0]}-{c[-1][0]}" if unbroken(c) else ",".join(x for x, _ in c)
        lines.append(f'<overview pages="{pages}" image="{before + i + 1}" image-file="{Path(f).relative_to(cache).as_posix()}"/>')
    lines.append(f"<note>{'One overview picture stands' if len(files) == 1 else f'{len(files)} overview pictures stand'} for the pictures of {'this ' + k if len(cells) == 1 else f'these {len(cells)} {k}s'}: "
                 f"print under {limit[1]:.0f} pt is not legible there. A read of 1 to {EACH_MAX} {k}s, or picture=\"small\" or \"page\", shows each {k} on its own.</note>")
    return lines, [str(f) for f in files]

def picture_tokens(w, h): return math.ceil(w / 28) * math.ceil(h / 28)  # as Claude counts a picture; for GPT models it is about 0.9 of that

def prices(meta):
    """One line for an outline: what this document's text and each form of its pictures put into the conversation."""
    units = meta["units"]; about = lambda n: f"{int(float(f'{n:.2g}')):,}"; k = units[0]["kind"]
    if not meta.get("page_pdf") and k != "slide": return ""
    w, h = sheet_size(meta["page_pdf"], sheet_cells(meta, units)) if meta.get("page_pdf") else (960, 540)  # a deck is not exported yet
    at = lambda side: about(picture_tokens(w * side / max(w, h), h * side / max(w, h)))
    cols, rows, cw, ch = sheet_grid(w, h); n = min(cols * rows, len(units))
    sheet = picture_tokens(cols * (cw + SHEET_GAP) + SHEET_GAP, SHEET_HEADER + -(-n // cols) * (ch + SHEET_BAND + SHEET_GAP) + SHEET_GAP)
    return (f"<note>In tokens, about: the text of all {len(units)} {k}s {about(sum(u['chars'] for u in units) / 3)}; the picture of one {k} {at(MAX_SIDE)}, small {at(SMALL_SIDE)}"
            + (f"; one overview picture of {n} {k}s {about(sheet)}" if CONTACT_SHEETS else "") + ".</note>\n")

def render_long(meta, images, picture):
    """A paged document of more than WHOLE_MAX pages, read without pages=: its whole text when that is short (whole_text), else its
    outline; contact sheets with it when its pages have no text, or in its place when they are asked for."""
    if picture == "overview" and images: return render_overview(meta, "", images, SHEET_AUTO)
    # how to ask for pages and how to search them is the same for every outline: it is in the tool's guidelines
    # (tool_text.json), not in each result
    units = meta["units"]; texts = unit_texts(meta); page_pdf = meta.get("page_pdf")
    trace(f"render outline: {len(units)} {units[0]['kind']}s > {WHOLE_MAX}, no pages= given")
    if not (CONTACT_SHEETS and images and page_pdf and blind(meta) and picture != "none"):
        whole = None if blind(meta) else whole_text(meta, units, texts)  # pages without text: nothing to show as text
        if whole and any(u.get("pale") for u in units):  # every page's text is returned: checked first, then built again
            check_pages(meta, {u["id"] for u in units}); whole = whole_text(meta, meta["units"], unit_texts(meta))
        if whole: return whole
        text = envelope(meta, mode="outline") + "\n<outline>\n" + outline(meta) + "\n</outline>\n" + (prices(meta) if images else "") + "</xread>"
        return {"mode": "outline", "text": text, "images": []}
    # pages without text: the outline cannot tell them apart, so contact sheets of the first pages come with it
    cells = sheet_cells(meta, units); files, per, limit = contact_sheets(page_pdf, cells, Path(meta["cache"]) / "overview", SHEET_AUTO)
    trace(f"render outline with contact sheets: {len(files)} sheets of {per}")
    text = envelope(meta, mode="outline", images=len(files)) + "\n<outline>\n" + outline(meta) + "\n</outline>\n" + sheet_block(meta, cells, files, per, limit) + "\n</xread>"
    return {"mode": "outline", "text": text, "images": [str(f) for f in files]}

def pick_units(meta, spec):
    """The sheets, sections or cells that spec names (all of them without it), and for a sheet {id: (rows or None, columns or None)} asked for
    with "<sheet>!<range>"."""
    units = meta["units"]; ranges = {}; report = {}
    if not spec: return units, ranges
    if not units or units[0]["kind"] != "sheet":
        sel = [u for u in units if u["id"] in parse_pages(spec, units, report)]
        if report["unknown"] or not sel: raise refuse_pages(meta, spec, units, report)
        return sel, ranges
    named = lambda t: next((x for x in units if x["id"] == t), None) or next((x for x in units if x.get("title", "").lower() == t.lower()), None)
    picked, bad = [], []
    for part in ([spec] if named(spec.strip()) else spec.split(",")):
        part = part.strip(); name, bang, rng = part.rpartition("!")
        if not part: continue
        u = named(part)
        if not u and bang and named(name.strip()) and sheet_range(rng): u = named(name.strip()); ranges[u["id"]] = sheet_range(rng)
        if u: picked.append(u["id"])
        else: bad.append(part)
    if bad or not picked: raise refuse_pages(meta, spec, units, report)
    return [u for u in units if u["id"] in picked], ranges

def other_blocks(meta, spec, images):
    """The blocks of a workbook's sheets, a notebook's cells, a web page's or a book's sections. Returns the blocks [(text, images it
    owns, unit)], their image files, and the notes on sheet windows: what is shown, what was left out and how to get it."""
    units = meta["units"]; texts = unit_texts(meta); sel, ranges = pick_units(meta, spec); blocks, files, windows = [], [], []
    for u in sel:
        body, owned = texts[u["id"]], 0
        win_extra = []
        if u["kind"] == "sheet" and (u["id"] in ranges or len(body.encode("utf-8")) > SHEET_WINDOW_BYTES):
            rows_, cols_ = ranges.get(u["id"], (None, None)); name = u["id"]
            body, shown, last, width, more = sheet_rows(body, rows_, cols_, limit=(MAX_BYTES - 3000) if u["id"] in ranges else None)
            cpart = (col_letter(max(1, cols_[0])), col_letter(min(cols_[1], width))) if cols_ else None
            if shown: win_extra = [f'rows="{shown[0]}-{shown[1]}"'] + ([f'columns="{cpart[0]}-{cpart[1]}"'] if cpart else [])
            at = lambda a, b: f'{name}!{cpart[0]}{a}:{cpart[1]}{b}' if cpart else f'{name}!{a}:{b}'
            if not shown:
                windows.append(f'<note>Sheet "{name}" holds no value in {attr(spec.rpartition("!")[2].strip()) if len(sel) == 1 else "the range asked for"}: its values lie in rows 1-{last} and columns A-{col_letter(width)}.</note>')
            elif more and u["id"] in ranges:
                end = min(rows_[1], last) if rows_ else last
                windows.append(f'<note>Sheet "{name}": rows {shown[0]}-{shown[1]} shown of the rows asked for (this read\'s text limit). Next rows: pages="{at(more, end)}".</note>')
            elif more:
                n = shown[1] - shown[0] + 1
                windows.append(f'<note>Sheet "{name}": rows {shown[0]}-{shown[1]} shown of rows 1-{last} (its cell text is over {SHEET_WINDOW_BYTES // 1024} KB). '
                               f'Next rows: pages="{name}!{more}:{min(last, more + n - 1)}"; any rows, columns or cells: pages="{name}!100:200", "{name}!C:F", "{name}!C5:F20"; '
                               f'rows that hold a value: pages="find:<words>".</note>')
        for rel in ((u.get("images") or [])[:max(0, PAGES_PER_READ - len(files))] if images else []):  # notebook output images
            files.append(str(Path(meta["cache"]) / rel)); owned += 1; body += f'\n<output-image file="{rel}" image="{len(files)}"/>'
        blocks.append((unit_block(u, len(units), body, extra=win_extra), owned, u))
    return blocks, files, windows

def within_limits(blocks, reserve=0):
    """The blocks that one result may hold. By bytes (UTF-8, MAX_BYTES): blocks that fit go in whole; the first one that does not fit is
    cut (its tag gets cut="yes" and is closed); every later block is left out with its images. By the harness's result size
    (RESULT_UNITS), less reserve: a page past it is left out, text and image alike. Returns the texts, the number of images
    they own, whether a block was cut or left out by bytes, the units left out by bytes, and those left out by the harness's size."""
    out, size, left, kept, cutting_done = [], 0, [], 0, False
    units_cap = RESULT_UNITS - UNITS_RESERVE - reserve if RESULT_UNITS else None; units_used, left_units = 0, []
    for b, owned, u in blocks:
        if left_units or (units_cap is not None and out and not cutting_done and units_used + len(b) + IMAGE_UNITS * owned > units_cap):
            left_units.append(u); continue
        bb = len(b.encode("utf-8"))
        if not cutting_done and size + bb <= MAX_BYTES:
            out.append(b); size += bb; kept += owned; units_used += len(b) + IMAGE_UNITS * owned; continue
        if not cutting_done and MAX_BYTES - size > 2000:
            head, _, rest = b.partition("\n"); close = rest[rest.rfind("\n</"):] if "\n</" in rest else ""
            room = MAX_BYTES - size - len(head.encode("utf-8")) - 200
            if units_cap is not None: room = min(room, units_cap - units_used - IMAGE_UNITS * owned - len(head) - 200)
            cut = rest.encode("utf-8")[:max(0, room)].decode("utf-8", "ignore")
            nb = head[:-1] + ' cut="yes">' + "\n" + cut + close
            out.append(nb); size = MAX_BYTES; kept += owned; units_used += len(nb) + IMAGE_UNITS * owned; cutting_done = True; continue
        cutting_done = True; left.append(u)
    return out, kept, cutting_done, left, left_units

CUT = "yes; the full text is in the cache folder"

def render_pages_read(meta, spec, images, picture, bare=False):
    """A read of pages or slides: which (pick_pages), their text, and their pictures in the form asked for (page_blocks, overview_pictures)."""
    forms, past, missing = pick_pages(meta, spec, picture); units = meta["units"]
    if not bare: check_pages(meta, set(forms)); units = meta["units"]
    blocks, files, shrunk = page_blocks(meta, forms, images, bare); cells = overview_cells(meta, forms, images)
    grid = sheet_grid(*sheet_size(meta["page_pdf"], cells)) if cells else (1, 1)
    out, kept, cut, left, left_units = within_limits(blocks, reserve=IMAGE_UNITS * -(-len(cells) // (grid[0] * grid[1])))
    files = files[:kept]  # blocks keep document order, so the images of the blocks left out are the last ones
    gone = {u["id"] for u in left + left_units}; returned = [u for _, _, u in blocks if u["id"] not in gone]
    cells = [c for c in cells if c[0] not in gone]  # the pages left out come with the next read, on its overview
    if cells: lines, sheets = overview_pictures(meta, cells, len(files)); out += lines; files += sheets
    if picture == "none" and images and (dark := [u for u in returned if not shown_text(unit_texts(meta)[u["id"]])]):
        out.append(f"<note>No text, so this result shows nothing of {id_ranges(dark)}: only a picture shows {'it' if len(dark) == 1 else 'them'}.</note>")
    capped = [u for u in units if u["id"] in past]; omitted = id_ranges(sorted(left + left_units + capped, key=lambda u: u["n"]))
    read = id_ranges(returned) or "none"
    env = envelope(meta, read=read, images=(len(files) or None), **{"page-images": "off: the model has no image input" if not images else "not asked for" if picture == "none" else None},
                   cut=CUT if cut else None, omitted=omitted or None)
    trace(f"render read={read}: {len(out)} blocks, {len(files)} images" + (", text cut at the budget" if cut else ""))
    if omitted:  # what this result leaves out, why, and how to get it (design D7)
        most = f"at most {PAGES_PER_READ} pages per read" if PAGES_PER_READ == PAGES_PER_CALL else f"at most {PAGES_PER_READ} pages with a picture each, {PAGES_PER_CALL} pages in all, per read"
        why = ([f"{id_ranges(left)} (this result reached its text limit of {MAX_BYTES // 1024} KB)"] if left else []) + \
              ([f"{id_ranges(left_units)} (this result reached the size limit of this harness's tool results)"] if left_units else []) + \
              ([f"{id_ranges(capped)} ({most})"] if capped else [])
        out.append(f"<note>Left out of this result: {', '.join(why)}. Read them with pages=\"{omitted}\".</note>")
    if missing:  # part of what was asked for does not exist
        out.append(f'<note>Not in this document: {", ".join(missing)}. It has {span_of(units)}.</note>')
    shrunk = [(i, s) for i, s in shrunk if i not in gone]
    if shrunk:  # one note line: which pages, how small, and how to look closer
        out.append("<note>Shown smaller than " + ("its page" if len(shrunk) == 1 else "their pages") + ": " + ", ".join(f"{i} at {s:.0%}" for i, s in shrunk) +
                   f". Print smaller than about {math.ceil(8 / min(s for _, s in shrunk))} pt may be unreadable there; to see an area at full size, "
                   'read that page again with region="x0,y0,x1,y1" (fractions 0-1 of its page image, origin top-left).</note>')
    return {"mode": "read", "text": env + "\n" + "\n".join(out) + "\n</xread>", "images": files}

# The form of the text (text=), in any combination with pages= and picture=.
TEXTS = ("auto", "full", "index", "file", "none")
INDEX_LINES = 60                          # headings of a web page, and pages with their first words, listed at most
FOLDER_TEXTS, FOLDER_TEXT_SECONDS = 40, 100  # text="file" or "index" for a folder stops after so many documents or seconds and names the rest

def about(n): return f"{int(float(f'{n:.2g}')):,}"

def unit_lines(meta):
    """{unit id: the line of doc.md its tag stands on}, and the file's lines; no line numbers when the tags do not match the units."""
    lines = (Path(meta["cache"]) / "doc.md").read_text(encoding="utf-8").splitlines(); units = meta["units"]
    k = units[0]["kind"] if units else "document"; at = [n for n, l in enumerate(lines, 1) if l.startswith(f"<{k} ")]
    return ({u["id"]: n for u, n in zip(units, at)} if len(at) == len(units) else {}), lines

def index_of(meta, sel, lined):
    """One line for each of these units: its id, with lined the line of doc.md it begins on, its size and its first words. A web page or a text
    is one unit: its headings. More than INDEX_LINES pages: ten to a line, sizes only."""
    texts = unit_texts(meta); at, lines = unit_lines(meta); where = lambda i: f"line {at[i]:<6} " if lined and i in at else ""; k = sel[0]["kind"]
    peek = lambda t, n=70: re.sub(r"\s+", " ", searchable(t))[:n] or "(no text)"
    if k == "document":
        heads = [(n, l) for n, l in enumerate(lines, 1) if re.match(r"#{1,6} \S", l)]; out = []
        for (n, l), (m, _) in zip(heads[:INDEX_LINES], heads[1:] + [(len(lines) + 1, "")]):
            out.append((f"line {n:<6} " if lined else "") + f"{sum(len(x) + 1 for x in lines[n - 1:m - 1]):>6} chars | {attr(l)[:90]}")
        if len(heads) > INDEX_LINES: out.append(f"{len(heads) - INDEX_LINES} more headings")
        return out or [f"no headings | {peek(texts[sel[0]['id']], 300)}"]
    if k in ("page", "slide") and len(sel) > INDEX_LINES:
        return [f"{c[0]['id']}-{c[-1]['id']}: {where(c[0]['id'])}" + " ".join(str(u["chars"]) for u in c) + " chars" for c in (sel[i:i + 10] for i in range(0, len(sel), 10))]
    out = []
    for u in sel:
        t = texts.get(u["id"], ""); name = u["id"] if k in ("page", "slide", "sheet") else f"{u['id']} {attr(u.get('title') or '')[:60]}".strip()
        if k == "sheet":
            rows = [l for l in t.splitlines() if ROW_LINE.match(l)]; last = ROW_LINE.match(rows[-1])[1] if rows else 0
            wide = (u.get("attrs") or {}).get("range"); t = " | ".join(c for c in row_cells(rows[0])[1:] if c) if rows else ""; name += f": {wide or f'rows 1-{last}'}"
        out.append(f"{name:<4} {where(u['id'])}{u.get('chars', len(t)):>6} chars | " + ("(hidden slide) " if u.get("hidden") else "") + peek(t, 160 if k == "sheet" else 70))
    return out

def text_file(meta):
    """The line that hands the document's text over as a file: doc.md in its cache folder, every page or sheet in its tag."""
    check_pages(meta, {u["id"] for u in meta["units"]})  # text in the colour of its background gets its mark in the file too; once a document
    f = Path(meta["cache"]) / "doc.md"; t = f.read_text(encoding="utf-8"); k = meta["units"][0]["kind"] if meta["units"] else "document"
    return (f'<text-file path="{attr(f.as_posix())}" of="{attr(meta["name"])}"' + (f' {k}s="{len(meta["units"])}"' if k != "document" else "")
            + f' lines="{len(t.splitlines())}" chars="{len(t)}" tokens="about {about(len(t) / 3)}"/>')

def render_chosen(meta, spec, images, picture, text):
    """text="index", "file" or "none": the index of the units asked for, the text file, or neither, and the pictures asked for."""
    units = meta["units"]; k = units[0]["kind"] if units else "document"; paged = k in ("page", "slide"); out, files = [], []
    if paged:
        report = {}; ids = set(parse_pages(spec, units, report)) if spec else {u["id"] for u in units}; sel = [u for u in units if u["id"] in ids]
        if spec and (report["unknown"] or not sel): raise refuse_pages(meta, spec, units, report)
    else: sel, _ = pick_units(meta, spec)
    if text == "none" and not (paged and images):
        raise Unreadable(f'{meta["name"]}: text="none" leaves nothing, ' + ("because this model has no image input." if paged else f"because this {meta['format']} file has no page pictures."))
    if text == "file": out.append(text_file(meta))
    if text != "none":
        out += ["<outline>", *index_of(meta, sel, text == "file"), "</outline>"]
        if paged and (dark := [u for u in units if not shown_text(unit_texts(meta)[u["id"]])]): out.append(f"<note>Without text, only a picture shows them: {id_ranges(dark)}.</note>")
        if paged and len(sel) > INDEX_LINES: out.append(f'<note>First words of each page: text="index" for at most {INDEX_LINES} pages, as in pages="{sel[0]["id"]}-{sel[INDEX_LINES - 1]["id"]}".</note>')
        if text == "index" and images and paged: out.append(prices(meta).strip())
        if text == "index" and k == "document": out.append(f"<note>In tokens, about: the whole text {about(sum(u['chars'] for u in units) / 3)}.</note>")
    kw = {}
    if picture != "none" and images and not paged: out.append(f"<note>This {meta['format']} file has no page pictures.</note>")
    elif picture != "none" and images:
        r = render_overview(meta, spec or "", images, SHEET_AUTO) if picture == "overview" or not picture and not spec and len(units) > WHOLE_MAX else render_pages_read(meta, spec, images, picture, bare=True)
        body = r["text"].partition("\n")[2]; out.append(body[:body.rfind("</xread>")].rstrip("\n")); files = r["images"]
        kw = {"images": len(files) or None, "read": re.search(r' read="([^"]*)"', r["text"])[1] if text == "none" else None}
    trace(f"render text={text}: {len(sel)} units, {len(files)} images")
    return {"mode": "read" if text == "none" else "outline", "text": envelope(meta, mode=None if text == "none" else "outline", text=None if text == "index" else {"file": "in the text file", "none": "not asked for"}[text], **kw)
            + "\n" + "\n".join(x for x in out if x) + "\n</xread>", "images": files}

def render_result(meta, spec=None, images=True, region=None, picture=None, text=None):
    """Build the text part of the tool result and the ordered list of image files to attach after it. With region, the
    result is that area of one page instead (render_region), whatever picture says."""
    if region is not None:
        if not images: raise Unreadable(f"{meta['name']}: region returns an image, and this model has no image input.")
        return render_region(meta, spec, parse_region(meta["name"], region))
    m = re.match(r"\s*overview\b\s*(.*)$", spec or "", re.I)
    if m: return render_overview(meta, m.group(1).strip(), images)
    m = FIND.match(spec or "")
    if m: return render_find(meta, m[2].strip(), images, picture, m[1] and int(m[1]))
    if text in ("index", "file", "none"): return render_chosen(meta, spec, images, picture, text)
    units = meta["units"]; k0 = units[0]["kind"] if units else "document"
    if k0 in ("page", "slide"): return render_pages_read(meta, spec, images, picture) if spec or text == "full" or len(units) <= WHOLE_MAX else render_long(meta, images, picture)
    texts = unit_texts(meta)
    if k0 == "sheet" and not spec and text != "full" and sum(len(texts.get(u["id"], "").encode("utf-8")) for u in units) > SHEET_OUTLINE_BYTES:
        return render_sheet_outline(meta, units, texts)
    asked = images and picture != "none"; blocks, files, windows = other_blocks(meta, spec, asked)
    out, kept, cut, left, left_units = within_limits(blocks); files = files[:kept]
    omitted = ",".join(str(u.get("title") or u["n"]) if u["kind"] == "sheet" else str(u["n"]) for u in left + left_units)
    env = envelope(meta, read=spec or "all", images=(len(files) or None), **{"page-images": "off: the model has no image input" if not images and meta.get("page_pdf") else None,
                   "output-images": "not asked for" if images and not asked and any(u.get("images") for _, _, u in blocks) else None},
                   cut=CUT if cut else None, omitted=omitted or None)
    trace(f"render read={spec or 'all'}: {len(out)} unit blocks, {len(files)} images" + (", text cut at the budget" if cut else ""))
    return {"mode": "read", "text": env + "\n" + "\n".join(out + windows) + "\n</xread>", "images": files}

# ----------------------------------------------------------------------------- one read, as the adapters ask for it
def answer(path, spec=None, images=True, region=None, picture=None, text=None):
    """One file's result as render gives it, or {"error": one line for the model, what the file is and what to do, no traceback, no
    local paths; "failed": whose failure it is}. By "failed" an adapter knows whether the harness's own read tool is worth a try: "file" (damaged, locked, empty, not a kind xread reads), "request" (a page past the end, a value not
    understood), "page" (the file opens, a page of it does not load) or "reader" (an error in xread)."""
    step = "file"
    try:
        if region and sniff(Path(path))[0] == "image": return render_region_of_image(path, region)  # an image file: crop it
        meta = convert(path); step = "request"
        return render(meta, spec, images, region, picture, text)
    except Unreadable as e: return {"error": str(e), **({"scope": "harness"} if isinstance(e, HandedBack) else {"failed": e.failed or step})}
    except Exception as e:  # an error in xread: the traceback goes to <cache>/errors.log
        log_error(path); return {"error": error_line(Path(path).name, e), "failed": "file" if isinstance(e, FileNotFoundError) else "reader"}
    finally: close_pdfs()

# A folder as the path: saves the request that only lists the folder when the task names a folder and not a file.
FOLDER_EXT = {".pdf", ".xlsx", ".xlsm", ".xltx", ".xltm", ".xlsb", ".xls", ".xlt", ".ods", ".pptx", ".pptm", ".ppsx", ".ppsm", ".potx", ".potm", ".ppt", ".pps", ".pot",
              ".odp", ".html", ".htm", ".xhtml", ".mht", ".mhtml", ".epub", ".ipynb", ".tif", ".tiff"}  # by name only: opening every file of a folder would cost too much
FOLDER_ENTRIES = 5000                    # files and folders looked at, the nearest first
FOLDER_DOCS_CHARS, FOLDER_OTHER_CHARS = 3000, 600  # characters of names listed: documents, other files
FOLDER_FIND_DOCS, FOLDER_FIND_SECONDS = 10, 60     # find: in a folder stops after this many documents or seconds and names the rest

def folder_files(folder):
    """([documents], [other files], whether everything was looked at), the nearest first; without hidden files and Office's lock files (~$)."""
    docs, other, folders, seen = [], [], [Path(folder)], 0
    while folders:
        here = folders.pop(0)
        try: entries = sorted(os.scandir(here), key=lambda e: e.name.lower())
        except OSError: continue  # no permission
        for e in entries:
            if e.name.startswith((".", "~$")): continue
            seen += 1
            if seen > FOLDER_ENTRIES: return docs, other, False
            if e.is_symlink(): continue  # it may lead back to a folder above
            if e.is_dir(): folders.append(here / e.name)
            else: (docs if Path(e.name).suffix.lower() in FOLDER_EXT else other).append(here / e.name)
    return docs, other, True

def passages_of(path, spec, room):
    """One document's passages for a folder's search, in at most room bytes."""
    global MAX_BYTES
    most, MAX_BYTES = MAX_BYTES, max(2500, room)
    try: return answer(path, spec, images=False)
    finally: MAX_BYTES = most

def read_folder(folder, shown=None, spec=None, images=True, region=None, picture=None, text=None):
    """A folder: its one document, after a line that names it; of several, the list, and with find: what each holds. shown: the
    folder as the caller wrote it, so that the names in the result can be given back as path. "file": that
    one document."""
    folder = Path(folder); shown = str(shown or folder); docs, other, whole = folder_files(folder)
    name = lambda p: (Path(shown) / p.relative_to(folder)).as_posix()
    def names(files, room):
        listed = []
        for f in files:
            if listed and sum(map(len, listed)) + 2 * len(listed) + len(name(f)) > room: return ", ".join(listed) + f" and {len(files) - len(listed)} more"
            listed.append(name(f))
        return ", ".join(listed)
    rest = (f" Other files: {names(other, FOLDER_OTHER_CHARS)}." if other else "") + ("" if whole else f" Only the first {FOLDER_ENTRIES:,} files and folders were looked at.")
    note = lambda s: f"<note>{attr(s)}</note>"
    if not docs: return {"mode": "folder", "text": note(f"{shown} holds no document that xread reads.{rest}"), "images": []}
    if len(docs) == 1:
        r = answer(docs[0], spec, images, region, picture, text) | {"file": str(docs[0])}; head = f"{shown} holds one document: {name(docs[0])}.{rest}"
        return r | ({"error": f"{head} {r['error']}"} if "error" in r else {"text": note(head) + "\n" + r["text"]})
    out = [note(f"{shown} holds {len(docs)} documents: {names(docs, FOLDER_DOCS_CHARS)}.{rest}")]
    m = FIND.match(spec or ""); size, left = 0, []; until = time.time() + FOLDER_FIND_SECONDS
    if text in ("index", "file") and not m:  # every document in one call: its text file, or its index
        until = time.time() + FOLDER_TEXT_SECONDS
        for i, d in enumerate(docs):
            if left or i >= FOLDER_TEXTS or time.time() > until: left.append(d); continue
            r = answer(d, None, images=False, text=text)
            if "error" in r: part = note(f"{name(d)}: {r['error']}")
            elif text == "file": part = re.search(r"<text-file [^>]*>", r["text"])[0].replace(' of="' + attr(d.name) + '"', f' of="{attr(name(d))}"') + "".join("\n" + x for x in re.findall(r"<note>Without text[^\n]*</note>", r["text"]))
            else: part = note(f"{name(d)}:") + "\n" + r["text"]
            if size and size + len(part.encode("utf-8")) > MAX_BYTES: left.append(d); continue
            out.append(part); size += len(part.encode("utf-8"))
        if left: out.append(note(f"Not in this result: {names(left, FOLDER_DOCS_CHARS)}. Ask for them by their own path."))
        return {"mode": "folder", "text": "\n".join(out), "images": []}
    for i, d in enumerate(docs if m else []):
        if left or i >= FOLDER_FIND_DOCS or time.time() > until: left.append(d); continue
        if m[1] is None: r = answer(d, spec, images=False)
        else: r = passages_of(d, spec, (MAX_BYTES - size) // (len(docs) - i))  # each document its share of what is left
        if "error" in r: part = note(f"{name(d)}: {r['error']}")
        elif r["mode"] != "find": part = note(f"{name(d)}: it has no text to search. Read it by itself to see it.")  # find: then returns the document itself
        else: part = (note(f"{name(d)}:") + "\n" if sum(x.name == d.name for x in docs) > 1 else "") + r["text"]  # its tag holds the file name only
        if size and size + len(part.encode("utf-8")) > MAX_BYTES: left.append(d); continue
        out.append(part); size += len(part.encode("utf-8"))
    if left: out.append(note(f"Not searched in this result: {names(left, FOLDER_DOCS_CHARS)}. Search them by their own path."))
    return {"mode": "folder", "text": "\n".join(out), "images": []}

def read_path(path, shown=None, spec=None, images=True, region=None, picture=None, text=None):
    spec, region, asked, form = (v if str(v or "").strip() else None for v in (spec, region, picture, text))  # some models fill every argument: an empty one is none
    picture = str(asked or "auto").strip().lower(); picture = "none" if picture == "text-only" else picture  # its earlier name, still taken
    text = str(form or "auto").strip().lower()
    if text not in TEXTS: return {"error": f"text is one of {', '.join(TEXTS[1:])}, not {form}.", "failed": "request"}
    text = None if text == "auto" else text
    if picture not in PICTURES: return {"error": f"picture is one of page, small, overview, none, not {asked}.", "failed": "request"}
    picture = None if picture == "auto" else picture
    return read_folder(path, shown, spec, images, region, picture, text) if os.path.isdir(path) else answer(path, spec, images, region, picture, text)

# ----------------------------------------------------------------------------- after a read: the log for the user, the cache's age
def log_read(path, r):
    """One line in <cache>/reads.log, the same in every harness, for a person who wants to see what xread read: time, file, what came
    back. The model is not told of it."""
    tag = re.search(r"<xread\b[^>]*>", r.get("text", "")); said = {k: html.unescape(v) for k, v in re.findall(r'([\w-]+)="([^"]*)"', tag[0])} if tag else {}
    n = len(r.get("images") or []); pictures = f", {n} picture{'s' if n != 1 else ''}" if n else ""
    if "error" in r: what = "not read: " + r["error"]
    elif r["mode"] == "folder": what = "searched the folder" if tag else "listed the folder"
    elif r["mode"] == "find":
        hits = list(dict.fromkeys(re.findall(r'<hit unit="([^"]*)"', r["text"])))
        what = f'searched for {said.get("find")}: ' + ("found in " + ", ".join(map(html.unescape, hits)) if hits else "nothing found")
    elif r["mode"] == "outline": what = ("text file" if "<text-file " in r["text"] else "outline only") + pictures
    else: what = f'read {said.get("read", "the picture")}' + (f' (area {said["region"]})' if "region" in said else "") + pictures + (f'; left out {said["omitted"]}' if "omitted" in said else "")
    with contextlib.suppress(OSError):
        CACHE.mkdir(parents=True, exist_ok=True)
        with open(CACHE / "reads.log", "a", encoding="utf-8") as f: f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {os.path.abspath(r.get('file') or path)}  {' '.join(what.split())}\n")

def clean_cache():
    """Once a day at most: deletes what was not used for KEEP_DAYS days, as Claude Code does with its own session files. No limit by size.
    An entry is moved aside before it is deleted, so that nobody finds half of one; one that is in use stays."""
    now = time.time(); old = now - KEEP_DAYS * 86400; stamp = CACHE / ".cleaned"
    age = lambda *files: max((f.stat().st_mtime for f in files if f.exists()), default=now)
    with contextlib.suppress(OSError):
        if stamp.exists() and now - age(stamp) < 86400: return
        CACHE.mkdir(parents=True, exist_ok=True); stamp.touch()
        for e in list(CACHE.iterdir()):
            with contextlib.suppress(OSError):
                if e.is_symlink(): continue
                if re.fullmatch(r"[0-9a-f]{16}(?:[0-9a-f]{48})?", e.name) and age(*[f for f in (e / "meta.json", e / ".lock") if f.exists()] or [e]) < old: e = e.rename(CACHE / f".old-{e.name}")
                if e.name.startswith(".old-"): shutil.rmtree(e, ignore_errors=True)
                elif e.name in ("trace.log", "errors.log") and age(e) < old: e.unlink()
        for f in (CACHE / "regions").glob("*"):
            with contextlib.suppress(OSError):
                if age(f) < old: f.unlink()
        log = CACHE / "reads.log"; first = time.strftime("%Y-%m-%d", time.localtime(old)); lines = log.read_text(encoding="utf-8").splitlines(True)
        if lines and lines[0] < first: write_text(log, "".join(l for l in lines if l >= first))

def serve():
    """The engine kept for a session (class Kept in adapters/xread_adapter.py and in pi-extension/xread.ts): one JSON line in,
    {"path", "shown", "pages", "region", "picture", "text", "images": false for a model without image input,
    "max_bytes": a lower text limit for this call}, and one line out, as readjson prints it, until the input closes. It saves each call Python's start and the imports."""
    global POOL, MAX_BYTES
    most = MAX_BYTES
    import gc, multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    # requests and answers get handles of their own: a program that the engine starts would inherit 0 and 1
    requests = os.fdopen(os.dup(0), encoding="utf-8"); out = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    null = os.open(os.devnull, os.O_RDWR); os.dup2(null, 0); os.dup2(null, 1); os.close(null)
    if WORKERS > 1:
        POOL = pool = ProcessPoolExecutor(WORKERS, mp_context=multiprocessing.get_context("spawn"), initializer=worker_start)
        for _ in range(WORKERS): pool.submit(time.sleep, 0.05)  # starts them all now, beside the first request
    import pypdfium2, PIL.Image, PIL.ImageDraw, PIL.ImageFont  # noqa: loaded before the first request
    for line in requests:
        a = json.loads(line); MAX_BYTES = min(most, a.get("max_bytes") or most); r = read_path(a["path"], a.get("shown"), a.get("pages"), a.get("images", True), a.get("region"), a.get("picture"), a.get("text"))
        out.write(json.dumps(r) + "\n"); out.flush()
        log_read(a["path"], r); threading.Thread(target=clean_cache, daemon=True).start()
        r = None; gc.collect()
    if WORKERS > 1: pool.shutdown(cancel_futures=True)

if __name__ == "__main__":
    args = sys.argv[1:]
    if not args or args[0] == "info":
        print(json.dumps({"engine": VERSION, "cache": str(CACHE), "renderer": detect_renderer(), "whole_max_pages": WHOLE_MAX, "pages_per_read": PAGES_PER_READ, "max_side": MAX_SIDE, "max_bytes": MAX_BYTES, "page_format": PAGE_FORMAT, "contact_sheets": "auto" if CONTACT_SHEETS else "off"}, indent=1)); sys.exit()
    if args[0] == "serve": serve(); sys.exit()
    cmd, files, opt, rest = args[0], [], {}, iter(args[1:])
    for a in rest:
        k, eq, v = a.partition("=")
        if not a.startswith("--"): files.append(a)
        else: opt[k] = v if eq else next(rest, "") if k in ("--pages", "--region", "--shown", "--picture", "--text") else True  # "--pages p3" as well as "--pages=p3"
    for f in files:
        r = read_path(f, opt.get("--shown"), opt.get("--pages"), not opt.get("--no-images"), opt.get("--region"), opt.get("--picture"), opt.get("--text")); log_read(f, r)
        if "error" in r:
            trace(f"error: {r['error']}")
            print(json.dumps(r) if cmd == "readjson" else r["error"]); continue
        if cmd == "read":
            print(r["text"])
            for i, p in enumerate(r["images"], 1): print(f"[image block {i}, attached after the text: {p}]")
        elif cmd == "readjson": print(json.dumps(r, ensure_ascii=False))
    sys.stdout.flush(); clean_cache()
