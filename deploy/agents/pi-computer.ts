// Deck loads this into Pi Computer sessions (pi -e): registers Deck's desktop MCP server (computer_mcp.py)
// directly for this session from DECK_COMPUTER_MCP without modifying global ~/.pi/agent/mcp.json.
import fs from "node:fs";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export default function (pi: ExtensionAPI) {
	const cfgPath = process.env.DECK_COMPUTER_MCP;
	if (!cfgPath) return;
	try {
		const raw = JSON.parse(fs.readFileSync(cfgPath, "utf8"));
		const srv = raw?.mcpServers?.computer;
		if (!srv || typeof srv.command !== "string" || !srv.command) return;
		pi.registerMcpServer("computer", {
			type: "stdio",
			command: srv.command,
			args: Array.isArray(srv.args) ? srv.args.map(String) : [],
			exposure: "direct",
			description: "Deck Computer session desktop tools (screenshot, click, type_text, key, scroll, drag, wait, run_goal).",
		});
	} catch {
		// missing or unreadable computer-mcp.json
	}
}
