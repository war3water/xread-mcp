/**
 * Test helper: load the xread extension with a stand-in for pi's extension API,
 * call its `read` tool once, and print the result as JSON: {thrown, isError, texts, images, imageTypes, imageMagic, ms}
 * (imageMagic: the first 12 bytes of each image). Run under pi's resolver:
 *   node --import <PI>/packages/coding-agent/src/experimental/source-resolver.ts ext_call.ts <extension.ts> <file> [pages] [region] [picture]
 * With `--definition` in place of <file>: print the text the tool puts into pi's prompt, beside pi's own read tool's:
 *   {xread: {description, promptSnippet, promptGuidelines}, pi: {...}}.
 * With `--call <arguments as JSON>`: print the line pi's screen shows for that call, drawn twice into one component, as pi does.
 * PI_SOURCE: the folder of the pi checkout (set by conftest.py).
 */
import { registerHooks } from "node:module";
import { dirname } from "node:path";
import { pathToFileURL } from "node:url";

const PI = process.env.PI_SOURCE;
registerHooks({
	resolve(specifier, context, nextResolve) {
		if (specifier === "typebox" || specifier.startsWith("typebox/"))
			return nextResolve(specifier, { ...context, parentURL: pathToFileURL(`${PI}/packages/coding-agent/src/index.ts`).href });
		return nextResolve(specifier, context);
	},
});

const [extPath, file, pagesArg, regionArg, pictureArg] = process.argv.slice(2); // "-" = none (to pass a later one alone)
const [pages, region, picture] = [pagesArg, regionArg, pictureArg].map((a) => (a && a !== "-" ? a : undefined));
const mod = await import(pathToFileURL(extPath).href);
let tool: any;
mod.default({ registerTool: (def: any) => (tool = def), on: () => {}, registerCommand: () => {} });
if (file === "--definition") {
	const { createReadToolDefinition } = await import("@earendil-works/pi-coding-agent");
	const prompt = (d: any) => ({ description: d.description, promptSnippet: d.promptSnippet, promptGuidelines: d.promptGuidelines, parameters: d.parameters });
	process.stdout.write(JSON.stringify({ xread: prompt(tool), pi: prompt(createReadToolDefinition(process.cwd())) }));
	process.exit(0);
}
if (file === "--call") {
	const theme = { fg: (_color: string, s: string) => s, bold: (s: string) => s };
	const context = { cwd: process.cwd(), expanded: false, lastComponent: undefined as any };
	context.lastComponent = tool.renderCall({}, theme, context); // the arguments have not arrived yet
	const lines = tool.renderCall(JSON.parse(pagesArg), theme, context).render(400);
	process.stdout.write(JSON.stringify(lines.map((l: string) => l.replace(/\x1b\]8;;.*?(\x07|\x1b\\)|\x1b\[[\d;]*m/g, "").trimEnd())));
	process.exit(0);
}
const ctx = { cwd: dirname(file), model: { id: "test", input: ["text", "image"] } };
const t0 = Date.now();
let out: any;
try {
	const r = await tool.execute("ext-call", { path: file, ...(pages ? { pages } : {}), ...(region ? { region } : {}), ...(picture ? { picture } : {}) }, undefined, undefined, ctx);
	const content = r?.content ?? [];
	const images = content.filter((c: any) => c.type === "image");
	out = { thrown: null, isError: Boolean(r?.isError), texts: content.filter((c: any) => c.type === "text").map((c: any) => c.text), images: images.length,
		imageTypes: images.map((c: any) => c.mimeType), imageMagic: images.map((c: any) => Buffer.from(c.data, "base64").subarray(0, 12).toString("latin1")) };
} catch (e: any) {
	out = { thrown: String(e?.message ?? e) };
}
out.ms = Date.now() - t0;
process.stdout.write(JSON.stringify(out));
