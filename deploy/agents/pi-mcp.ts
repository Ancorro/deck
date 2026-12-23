import fs from "node:fs";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export default function (pi: ExtensionAPI) {
	const cfgPath = process.env.DECK_MCP_CONFIG;
	if (!cfgPath) return;
	try {
		const raw = JSON.parse(fs.readFileSync(cfgPath, "utf8"));
		const servers = raw?.mcpServers;
		if (!servers || typeof servers !== "object") return;
		for (const [name, srv] of Object.entries(servers) as [string, any][]) {
			if (!srv || typeof srv.command !== "string" || !srv.command) continue;
			pi.registerMcpServer(name, {
				type: "stdio",
				command: srv.command,
				args: Array.isArray(srv.args) ? srv.args.map(String) : [],
				exposure: "direct",
			});
		}
	} catch {
	}
}
