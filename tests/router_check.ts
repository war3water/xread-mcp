/**
 * Test helper for Claude Code's router (hooks/register.ts of the plugin): load the module, stand in for Claude Code's $ and run its hooks
 * on calls of Read, against the plugin's real MCP server. node router_check.ts <register.ts> <python> <server.py>, on stdin a JSON list of
 * calls {file_path, pages?, connected?: false, permission?}. Prints one JSON list: {original: true}, {deny} or {result, content} per call.
 */
import { spawn } from "node:child_process";
import { openSync, readFileSync, readSync } from "node:fs";
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

const [register, python, script] = process.argv.slice(2);
const server = spawn(python, [script], { stdio: ["pipe", "pipe", "inherit"], windowsHide: true });
const lines = createInterface({ input: server.stdout })[Symbol.asyncIterator]();
let id = 0;
const rpc = async (method: string, params: any) => {
	server.stdin.write(JSON.stringify({ jsonrpc: "2.0", id: ++id, method, params }) + "\n");
	return JSON.parse((await lines.next()).value).result;
};
await rpc("initialize", {});
const hooks: Record<string, any> = {};
(await import(pathToFileURL(register).href)).register((event: string, matcher: any, hook: any) => { if (matcher.tool === "Read") hooks[event] = hook; });
const out: any[] = [];
for (const { connected = true, permission = "allow", ...call } of JSON.parse(readFileSync(0, "utf8"))) {
	const $ = {
		fs: { read: async (path: string, o: any) => { const b = Buffer.alloc(o.length); const n = readSync(openSync(path, "r"), b, 0, o.length, 0); return { base64: b.subarray(0, n).toString("base64") }; } },
		tool: { check: async () => ({ decision: permission }) },
		mcp: { connect: async (name: string) => (connected ? { isConnected: true, server: `plugin:xread:${name}` } : { isConnected: false, reason: "failed" }),
			call: async (name: string, tool: string, args: any) => { if (name !== "plugin:xread:xread") throw new Error(name); return rpc("tools/call", { name: tool, arguments: args }); } },
	};
	const e = { tool: "Read", tool_use_id: "t1", ...call };
	const run = (event: string, beneath: any) => hooks[event]($, e, beneath);  // Claude Code's order: tool.call around tool.run around Read
	out.push(await run("tool.call", () => run("tool.run", () => ({ original: true }))));
}
console.log(JSON.stringify(out));
server.stdin.end();
