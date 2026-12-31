/**
 * xread extension for pi.
 *
 * Registers a tool named `read`, which replaces pi's built-in `read` for the whole session (pi's documented override mechanism).
 * Routing by the file's first bytes (route()), not its extension alone:
 * - an image pi's read can show (PNG, JPEG, GIF, WebP, BMP), or plain text (UTF-8, no NUL bytes; Markdown, CSV, JSON, code ...):
 *   forwarded unchanged to pi's own read implementation (createReadTool);
 * - everything else, plus HTML/MHT/RTF/notebooks, which are text but need converting: the xread engine (engine/xread.py).
 *   It sorts the file into a format family or answers with a one-line error (isError).
 *
 * Tool result for a document = one text block + zero or more image blocks:
 *   text block  the engine's output, unchanged: <xread ...> envelope with <page>/<slide>/<sheet>/<document> unit tags
 *               (format described in xread.py)
 *   image k     the file named by image-file of the unit tag carrying image="k" (base64 in the block; the provider decodes it to pixels)
 * One engine process is kept for the session (class Kept), so that a call does not wait for Python's start.
 * The Python that runs the engine: XREAD_PY; else the one in xread.json beside this file (written by adapters/install.py);
 * else the .venv of the checkout this file is in. Without one, a document's read says so.
 * Config (env): XREAD_PY, XREAD_CLI, XREAD_CACHE, XREAD_RENDERER, XREAD_TIMEOUT (seconds per engine call, 180),
 *               XREAD_ENGINE_IDLE (seconds without a call after which the kept engine stops, 600; 0: none is kept),
 *               XREAD_DISABLE=1 (register nothing: stock pi behaviour).
 */
import { type ImageContent, StringEnum, type TextContent } from "@earendil-works/pi-ai";
import { createReadTool, createReadToolDefinition, type ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Text } from "@earendil-works/pi-tui";
import { type ChildProcess, execFile, spawn } from "node:child_process";
import { appendFileSync, closeSync, existsSync, mkdirSync, openSync, readFileSync, readSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, extname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { Type } from "typebox";

// Text files that still need the engine (converted to Markdown, or opened by Office); all other text goes to pi's read.
const ENGINE_TEXT_EXT = new Set([".html", ".htm", ".xhtml", ".mht", ".mhtml", ".rtf", ".ipynb"]);
const HERE = dirname(fileURLToPath(import.meta.url));

/** The file that a path names, as pi's own read places it (normalizePath in packages/coding-agent/src/utils/paths.ts, which pi's package
 *  does not export): ~ is the home folder, a file:// address is its file and, on Windows, /d/x (Git Bash) and /mnt/d/x (WSL) are D:/x. */
function place(path: string, cwd: string): string {
	let p = path.startsWith("@") ? path.slice(1) : path;
	const windows = process.platform === "win32";
	const drive = windows && !p.includes("\\") && /^\/(?:mnt\/|cygdrive\/)?([a-z])(\/.*)?$/i.exec(p);
	if (drive) p = `${drive[1]}:${drive[2] ?? "/"}`;
	if (p === "~" || p.startsWith("~/") || (windows && p.startsWith("~\\"))) p = join(homedir(), p.slice(1));
	try {
		if (p.startsWith("file://")) p = fileURLToPath(p);
	} catch {
		// not a file's address: no such file, and pi's read says so
	}
	return resolve(cwd, p);
}

/** "pi" = pi's own read shows it (image or plain text); "engine" = xread's engine. Decided from the first 8 KB. */
function route(abs: string): "pi" | "engine" {
	let head: Buffer;
	try {
		const st = statSync(abs);
		if (st.isDirectory()) return "engine"; // the documents in it; pi's read gives an error on a folder
		if (!st.isFile()) return "pi";
		const fd = openSync(abs, "r");
		head = Buffer.alloc(8192);
		head = head.subarray(0, readSync(fd, head, 0, 8192, 0));
		closeSync(fd);
	} catch {
		return "pi";
	}
	const b = (i: number) => head[i];
	const isPiImage =
		(b(0) === 0x89 && head.subarray(1, 4).toString("latin1") === "PNG") ||
		(b(0) === 0xff && b(1) === 0xd8 && b(2) === 0xff) ||
		head.subarray(0, 4).toString("latin1") === "GIF8" ||
		head.subarray(0, 2).toString("latin1") === "BM" ||
		(head.subarray(0, 4).toString("latin1") === "RIFF" && head.subarray(8, 12).toString("latin1") === "WEBP");
	if (isPiImage) return "pi";
	if (ENGINE_TEXT_EXT.has(extname(abs).toLowerCase())) return "engine";
	if (head.length === 0 || head.includes(0) || head.subarray(0, 5).toString("latin1") === "%PDF-" || head.subarray(0, 5).toString("latin1") === "{\\rtf")
		return head.length === 0 ? "pi" : "engine";
	try {
		new TextDecoder("utf-8", { fatal: true }).decode(head.subarray(0, Math.max(0, head.length - 3))); // a character cut at 8 KB is fine
		return "pi";
	} catch {
		return "engine";
	}
}
/** What adapters/install.py wrote beside the installed copy of this file. */
const INSTALLED: { python?: string; engine?: string } = existsSync(join(HERE, "xread.json")) ? JSON.parse(readFileSync(join(HERE, "xread.json"), "utf8")) : {};
const PY = process.env.XREAD_PY || INSTALLED.python || ["Scripts/python.exe", "bin/python"].map((p) => join(HERE, "..", ".venv", p)).find(existsSync) || "";
const CLI = process.env.XREAD_CLI || INSTALLED.engine || join(HERE, "..", "engine", "xread.py");
const NO_PYTHON = "xread did not find the Python it runs with. Tell the user: run adapters/install.py --harness pi in xread's folder, or set XREAD_PY to a Python that has the packages of engine/requirements.txt.";
const CACHE = process.env.XREAD_CACHE || join(homedir(), ".cache", "xread"); // the engine's default, for its errors.log

/** The engine process itself failed: keep its stderr in <cache>/errors.log; the model gets one line. */
function logEngineFailure(file: string, detail: string) {
	try {
		mkdirSync(CACHE, { recursive: true });
		appendFileSync(join(CACHE, "errors.log"), `[${new Date().toISOString()}] extension: the engine failed on ${file}\n${detail}\n\n`);
	} catch {
		// the log is for debugging; reading must not fail because of it
	}
}

/** The tool's words, one copy for pi and the MCP server (engine/tool_text.json, beside the engine). */
type Words = { description: string; guidelines: string[]; parameters: Record<string, string> };
const WORDS_FILE = [join(HERE, "tool_text.json"), join(dirname(CLI), "tool_text.json"), join(HERE, "..", "engine", "tool_text.json")].find(existsSync);
// without it (a copy of this file alone) the tool still loads, and a read says what is missing
const WORDS: Words = WORDS_FILE ? JSON.parse(readFileSync(WORDS_FILE, "utf-8")) : { description: "PDF, spreadsheets, slides, web pages, e-books, notebooks.", guidelines: [], parameters: {} };
const fill = (s: string) => s.replace("{pages}", "20 pages").replace("{kb}", "50").replace("{tool}", "read");
const says = (k: string) => ({ description: fill(WORDS.parameters[k] ?? k) });
const readSchema = Type.Object({
	path: Type.String(says("path")),
	offset: Type.Optional(Type.Number({ description: "Text files only: first line to read (1-indexed)" })),
	limit: Type.Optional(Type.Number({ description: "Text files only: maximum number of lines" })),
	pages: Type.Optional(Type.String(says("pages"))),
	text: Type.Optional(StringEnum(["full", "index", "file", "none"] as const, says("text"))),
	picture: Type.Optional(StringEnum(["page", "small", "overview", "none"] as const, says("picture"))),
	region: Type.Optional(Type.String(says("region"))),
});

const TIMEOUT_S = Number(process.env.XREAD_TIMEOUT || 180); // longer than two converter runs (XREAD_RENDER_TIMEOUT, 60 s each)

/** Kill a process and every process it started. A copy of pi's killProcessTree (packages/coding-agent/src/utils/shell.ts),
 *  which pi's package does not export. */
function killProcessTree(pid: number) {
	if (process.platform === "win32") {
		try {
			spawn(join(process.env.SystemRoot || "C:\\Windows", "System32", "taskkill.exe"), ["/F", "/T", "/PID", String(pid)], {
				stdio: "ignore",
				detached: true,
				windowsHide: true,
			}).once("error", () => {});
		} catch {
			// already gone, or taskkill is missing
		}
	} else {
		try {
			process.kill(-pid, "SIGKILL");
		} catch {
			try {
				process.kill(pid, "SIGKILL");
			} catch {
				// already gone
			}
		}
	}
}

class EngineTimeout extends Error {}

type EngineAnswer = { mode?: string; text?: string; images?: string[]; error?: string };
/** The line on pi's screen for a call: pi's own, with the pages and the area asked for behind it. pi's drawing sets the text of the
 *  component it gets as lastComponent, so that its look (short path, link) stays pi's. */
class CallLine extends Text {
	asked = "";
	setText(line: string) {
		super.setText(line + this.asked);
	}
}

/** Our environment without the variables of another Python: pi started from a Python program passes them on, and ours would load the wrong library. */
const engineEnv = () => ({ ...process.env, PYTHONHOME: undefined, PYTHONPATH: undefined });
const IDLE_S = Number(process.env.XREAD_ENGINE_IDLE || 600);

/** The engine process kept for the session (its command serve), as the MCP server keeps one
 *  (adapters/xread_adapter.py, class Kept): started with the session, stopped after IDLE_S seconds without a call, started
 *  again by the next call. Calls wait for one another; the engine shares the drawing of pages out over its own workers. */
class Kept {
	private child?: ChildProcess;
	private idle?: NodeJS.Timeout;
	private last: Promise<unknown> = Promise.resolve();

	start() {
		if (this.child || !(IDLE_S > 0)) return;
		if (!PY) return;
		const child = spawn(PY, [CLI, "serve"], { stdio: ["pipe", "pipe", "ignore"], env: engineEnv(), windowsHide: true, detached: process.platform !== "win32" });
		this.child = child;
		const gone = () => {
			if (this.child === child) this.child = undefined;
		};
		child.once("error", gone);
		child.once("exit", gone);
		child.stdin!.on("error", () => {}); // it ended: the call that writes gets its answer from a process of its own
		child.stdout!.setEncoding("utf8");
		for (const h of [child, child.stdin, child.stdout] as any[]) h.unref?.(); // pi may end while it waits; its input then closes, and it ends too
		this.rest();
	}

	private rest() {
		clearTimeout(this.idle);
		this.idle = setTimeout(() => this.stop(), IDLE_S * 1000);
		this.idle.unref();
	}

	/** Its input closed, it ends by itself, with its workers. */
	stop() {
		clearTimeout(this.idle);
		this.child?.stdin?.end();
		this.child = undefined;
	}

	/** The engine's answer; undefined when it gave none (none is kept, it could not start, or this file ended it). */
	ask(request: object, signal?: AbortSignal): Promise<EngineAnswer | undefined> {
		const mine = this.last.then(() => this.one(request, signal));
		this.last = mine.catch(() => {});
		return mine;
	}

	private one(request: object, signal?: AbortSignal): Promise<EngineAnswer | undefined> {
		signal?.throwIfAborted();
		this.start();
		const child = this.child;
		if (!child) return Promise.resolve(undefined);
		clearTimeout(this.idle);
		return new Promise((ok, fail) => {
			let line = "";
			const done = (act: () => void) => {
				clearTimeout(timer);
				signal?.removeEventListener("abort", onAbort);
				child.stdout!.off("data", onData);
				child.off("error", none);
				child.off("exit", none);
				if (this.child === child) this.rest();
				act();
			};
			const none = () => done(() => ok(undefined));
			const onData = (part: string) => {
				line += part;
				if (!line.includes("\n")) return;
				try {
					const answer = JSON.parse(line);
					done(() => ok(answer));
				} catch {
					kill();
					none();
				}
			};
			const kill = () => {
				if (this.child === child) this.child = undefined;
				if (child.pid) killProcessTree(child.pid);
			};
			const onAbort = () => {
				kill();
				done(() => fail(signal?.reason ?? new Error("aborted")));
			};
			const timer = setTimeout(() => {
				kill();
				done(() => fail(new EngineTimeout(`xread's kept engine stopped after ${TIMEOUT_S} s`)));
			}, TIMEOUT_S * 1000);
			child.stdout!.on("data", onData);
			child.once("error", none);
			child.once("exit", none);
			signal?.addEventListener("abort", onAbort, { once: true });
			child.stdin!.write(`${JSON.stringify(request)}\n`);
		});
	}
}

/** Run the engine once. After TIMEOUT_S, or when the call is cancelled, kill its whole process tree: the
 *  engine's converters and their children would otherwise keep running. */
function runEngine(args: string[], signal?: AbortSignal): Promise<EngineAnswer> {
	if (!PY) return Promise.resolve({ error: NO_PYTHON });
	return new Promise((ok, fail) => {
		let timedOut = false;
		const child = execFile(
			PY,
			[CLI, ...args],
			{ maxBuffer: 64 * 1024 * 1024, env: engineEnv(), windowsHide: true, detached: process.platform !== "win32" },
			(err, stdout, stderr) => {
				clearTimeout(timer);
				signal?.removeEventListener("abort", onAbort);
				if ((err as NodeJS.ErrnoException | null)?.code === "ENOENT") return ok({ error: NO_PYTHON });
				if (timedOut) return fail(new EngineTimeout(`xread engine stopped after ${TIMEOUT_S} s\n${String(stderr).slice(-8000)}`));
				if (err) return fail(new Error(`xread engine failed: ${err.message}\n${String(stderr).slice(-8000)}`));
				try {
					ok(JSON.parse(String(stdout)));
				} catch {
					fail(new Error(`xread engine returned non-JSON output:\n${String(stdout).slice(0, 400)}`));
				}
			},
		);
		const onAbort = () => child.pid && killProcessTree(child.pid);
		const timer = setTimeout(() => {
			timedOut = true;
			onAbort();
		}, TIMEOUT_S * 1000);
		if (signal?.aborted) onAbort();
		else signal?.addEventListener("abort", onAbort, { once: true });
	});
}

export default function (pi: ExtensionAPI) {
	if (process.env.XREAD_DISABLE === "1") return;
	const kept = new Kept();
	pi.on("session_start", () => kept.start()); // now, so that it is ready at the first call
	pi.on("session_shutdown", () => kept.stop());
	const builtinByCwd = new Map<string, ReturnType<typeof createReadTool>>();
	const builtin = (cwd: string) => {
		let t = builtinByCwd.get(cwd);
		if (!t) builtinByCwd.set(cwd, (t = createReadTool(cwd)));
		return t;
	};

	// The tool's text starts from pi's own read tool's (its description, snippet and guideline), because text files and
	// images still go to that tool; xread's lines follow. Fixed usage hints live in the
	// guidelines, not in each result.
	const piRead = createReadToolDefinition(process.cwd());
	pi.registerTool({
		name: "read",
		label: "read",
		description:
			piRead.description + " Documents: " + fill(WORDS.description),
		promptSnippet: `${piRead.promptSnippet}; documents (PDF, spreadsheets, slides, HTML, EPUB, notebooks) come back as tagged text plus page images`,
		promptGuidelines: [
			...(piRead.promptGuidelines ?? []),
			...WORDS.guidelines.map(fill),
		],
		parameters: readSchema,

		renderCall(args, theme, context) {
			const { path, pages, text: form, picture, region } = (args ?? {}) as { path?: unknown; pages?: unknown; text?: unknown; picture?: unknown; region?: unknown }; // while the model still writes the call, any of them is missing
			const given = (v: unknown) => (typeof v === "string" ? v.replace(/\p{Cc}+/gu, " ").trim() : "");
			const line = (context.lastComponent as CallLine | undefined) ?? new CallLine("", 0, 0);
			line.asked = [given(pages), given(form) && `text ${given(form)}`, given(picture) && `picture ${given(picture)}`, given(region) && `region ${given(region)}`].filter(Boolean).map((s) => " " + theme.fg("warning", s)).join("");
			// a document has no lines: offset and limit are not used, and some models fill them with 0
			const lines = typeof path === "string" && route(place(path, context.cwd)) === "engine" ? { offset: undefined, limit: undefined } : {};
			return piRead.renderCall!({ ...args, ...lines }, theme, { ...context, lastComponent: line });
		},

		async execute(toolCallId, params, signal, onUpdate, ctx) {
			const { path, offset, limit, pages, text: form, picture, region } = params as { path: string; offset?: number; limit?: number; pages?: string; text?: string; picture?: string; region?: string };
			const abs = place(path, ctx.cwd);
			if (route(abs) === "pi" && !region) {
				// with region, an image file goes to the engine, which crops it
				// some models fill every field; a limit of 0 would return no line at all
				return builtin(ctx.cwd).execute(toolCallId, { path, offset: offset || undefined, limit: limit || undefined }, signal, onUpdate, ctx);
			}
			const vision = ctx.model?.input?.includes("image") ?? false;
			let r: EngineAnswer;
			try {
				r =
					(await kept.ask({ path: abs, shown: path, pages, text: form, picture, region, images: vision }, signal)) ??
					(await runEngine(
						["readjson", abs, `--shown=${path}`, ...(pages ? [`--pages=${pages}`] : []), ...(form ? [`--text=${form}`] : []), ...(picture ? [`--picture=${picture}`] : []), ...(region ? [`--region=${region}`] : []), ...(vision ? [] : ["--no-images"])],
						signal,
					));
			} catch (e: any) {
				if (signal?.aborted) throw e; // cancelled by the user: pi reports that itself
				logEngineFailure(abs, String(e?.message ?? e));
				const line =
					e instanceof EngineTimeout
						? `${basename(abs)} could not be read: xread stopped after ${TIMEOUT_S} s. Read fewer pages at a time, or read the file another way or tell the user.`
						: `${basename(abs)} could not be read because the xread engine stopped with an error. Do not retry; read the file another way or tell the user.`;
				return { content: [{ type: "text", text: line }], details: {}, isError: true };
			}
			if (r.error) {
				const text = r.error === NO_PYTHON ? `${basename(abs)} could not be read: ${NO_PYTHON}` : r.error;
				return { content: [{ type: "text", text }], details: {}, isError: true };
			}
			const content: (TextContent | ImageContent)[] = [{ type: "text", text: r.text ?? "" }];
			for (const file of r.images ?? []) {
				// page images are WebP; zoomed areas and pictures are PNG
				const mimeType = file.endsWith(".webp") ? "image/webp" : file.endsWith(".jpg") || file.endsWith(".jpeg") ? "image/jpeg" : "image/png";
				content.push({ type: "image", data: readFileSync(file).toString("base64"), mimeType });
			}
			return { content, details: {} };
		},
	});
}
