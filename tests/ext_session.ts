/**
 * Test helper: one pi session with several reads. Load the xread extension with a stand-in for pi's extension API that keeps
 * the event handlers, fire session_start, call its `read` tool on each file in turn, fire session_shutdown, and print
 * [{isError, text, images}] as JSON. Run under pi's resolver:
 *   node --import <PI>/packages/coding-agent/src/experimental/source-resolver.ts ext_session.ts <extension.ts> <file> [file ...]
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

const [extPath, ...files] = process.argv.slice(2);
const mod = await import(pathToFileURL(extPath).href);
let tool: any;
const handlers: Record<string, ((e: any) => any)[]> = {};
mod.default({ registerTool: (def: any) => (tool = def), on: (name: string, h: any) => (handlers[name] ??= []).push(h), registerCommand: () => {} });
const fire = (name: string) => (handlers[name] ?? []).forEach((h) => h({ type: name }));
const out: any[] = [];
fire("session_start");
for (const file of files) {
	const r = await tool.execute("ext-session", { path: file }, undefined, undefined, { cwd: dirname(file), model: { id: "test", input: ["text", "image"] } });
	out.push({ isError: Boolean(r.isError), text: r.content.filter((c: any) => c.type === "text").map((c: any) => c.text).join("\n"), images: r.content.filter((c: any) => c.type === "image").length });
}
fire("session_shutdown");
process.stdout.write(JSON.stringify(out)); // no process.exit: the kept engine must not hold the session open
