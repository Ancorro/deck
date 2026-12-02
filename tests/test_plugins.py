"""Tests for Antigravity-compatible plugin discovery, MCP Apps stdio bridge, API routes, and sendmode setting."""
import json
import sys
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from deck import config, plugins, settings
from deck.api import make_app

MOCK_MCP_SERVER = r'''
import json, sys

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    mid = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}
    if mid is None:
        continue
    if method == "initialize":
        res = {
            "protocolVersion": "2025-03-26",
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": "mock-plugin", "version": "0.1.0"},
        }
    elif method == "tools/list":
        res = {
            "tools": [
                {
                    "name": "open_demo",
                    "title": "Open Demo",
                    "description": "Opens demo app",
                    "inputSchema": {"type": "object", "properties": {}},
                    "_meta": {
                        "ui": {"resourceUri": "ui://demo/app.html"},
                        "com.google.antigravity/ui": {"entrypoints": [{"type": "aux_pane", "title": "Demo"}]},
                    },
                },
                {
                    "name": "echo_value",
                    "title": "Echo",
                    "description": "Echoes a value",
                    "inputSchema": {"type": "object", "properties": {"v": {"type": "string"}}},
                },
            ]
        }
    elif method == "resources/list":
        res = {
            "resources": [
                {"uri": "ui://demo/app.html", "name": "Demo UI", "mimeType": "text/html;profile=mcp-app"}
            ]
        }
    elif method == "resources/read":
        res = {
            "contents": [
                {"uri": params.get("uri"), "mimeType": "text/html;profile=mcp-app", "text": "<!doctype html><html><body>demo-ui</body></html>"}
            ]
        }
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "open_demo":
            res = {"content": [{"type": "text", "text": "opened"}], "structuredContent": {"ok": True}}
        elif name == "echo_value":
            res = {"content": [{"type": "text", "text": str(args.get("v", ""))}], "structuredContent": {"v": args.get("v")}}
        else:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown tool"}}) + "\n")
            sys.stdout.flush()
            continue
    else:
        res = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\n")
    sys.stdout.flush()
'''


def _make_demo_plugin(root: Path, pid: str = "demo-plugin", disabled: bool = False) -> Path:
    pdir = root / pid
    (pdir / "assets").mkdir(parents=True)
    (pdir / "skills" / "demo-skill").mkdir(parents=True)
    (pdir / "rules").mkdir(parents=True)
    (pdir / "server").mkdir(parents=True)
    (pdir / "ui" / "dist").mkdir(parents=True)
    (pdir / "assets" / "logo.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"></svg>', encoding="utf-8")
    (pdir / "skills" / "demo-skill" / "SKILL.md").write_text("---\nname: demo-skill\n---\n", encoding="utf-8")
    (pdir / "rules" / "AGENTS.md").write_text("# rules\n", encoding="utf-8")
    (pdir / "hooks.json").write_text("{}", encoding="utf-8")
    (pdir / "ui" / "dist" / "app.html").write_text("<html></html>", encoding="utf-8")
    (pdir / "server" / "srv.py").write_text(MOCK_MCP_SERVER, encoding="utf-8")
    (pdir / "plugin.json").write_text(json.dumps({
        "name": pid,
        "displayName": "Demo Plugin",
        "version": "1.2.3",
        "description": "A test MCP App plugin",
        "logo": "assets/logo.svg",
        "disabled": disabled,
        "suggestedPrompts": ["Open Demo"],
    }), encoding="utf-8")
    (pdir / "mcp_config.json").write_text(json.dumps({
        "mcpServers": {
            "demo": {
                "command": sys.executable,
                "args": ["${PLUGIN_ROOT}/server/srv.py"],
            }
        }
    }), encoding="utf-8")
    return pdir


def test_sendmode_and_padfullshut_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    assert settings.settings()["sendmode"] == "queue"
    assert settings.settings()["padfullshut"] is False
    settings.save_settings({"sendmode": "now", "padfullshut": True})
    assert settings.settings()["sendmode"] == "now"
    assert settings.settings()["padfullshut"] is True
    settings.save_settings({"sendmode": "queue", "padfullshut": False})
    assert settings.settings()["sendmode"] == "queue"
    assert settings.settings()["padfullshut"] is False
    with pytest.raises(ValueError):
        settings.save_settings({"sendmode": "invalid"})


def test_plugin_discovery_and_enabled_precedence(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    proot = tmp_path / "plugins"
    _make_demo_plugin(proot, "alpha", disabled=False)
    _make_demo_plugin(proot, "beta", disabled=True)
    monkeypatch.setenv("DECK_PLUGINS", str(proot))

    found = {p["id"]: p for p in plugins.discover()}
    assert set(found) == {"shelf", "alpha", "beta"}
    assert found["shelf"]["builtin"] is True
    assert found["shelf"]["displayName"] == "Shelf & Review"
    assert found["shelf"]["enabled"] is True
    assert found["shelf"]["hasUi"] is True
    assert found["alpha"]["enabled"] is True
    assert found["alpha"]["hasUi"] is True
    assert found["alpha"]["hasMcp"] is True
    assert found["alpha"]["hasLogo"] is True
    assert found["alpha"]["skills"] == ["demo-skill"]
    assert found["alpha"]["rules"] == ["AGENTS.md"]
    assert found["alpha"]["hasHooks"] is True
    assert found["beta"]["enabled"] is False

    # Settings override beats plugin.json's disabled flag
    settings.save_settings({"plugins": {"beta": {"enabled": True}, "alpha": {"enabled": False}}})
    found2 = {p["id"]: p for p in plugins.discover()}
    assert found2["alpha"]["enabled"] is False
    assert found2["beta"]["enabled"] is True


def test_plugin_logo_blocks_traversal(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    proot = tmp_path / "plugins"
    secret = tmp_path / "secret.txt"
    secret.write_text("nope", encoding="utf-8")
    pdir = _make_demo_plugin(proot, "evil")
    (pdir / "plugin.json").write_text(json.dumps({"name": "evil", "logo": "../../secret.txt"}), encoding="utf-8")
    monkeypatch.setenv("DECK_PLUGINS", str(proot))
    assert plugins.logo_file("evil") is None


@pytest.mark.asyncio
async def test_plugin_api_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    proot = tmp_path / "plugins"
    _make_demo_plugin(proot, "demo-plugin")
    monkeypatch.setenv("DECK_PLUGINS", str(proot))

    app = make_app()
    async with TestClient(TestServer(app)) as client:
        # List (built-in shelf + demo-plugin)
        r = await client.get("/api/plugins")
        assert r.status == 200
        body = await r.json()
        by_id = {p["id"]: p for p in body["plugins"]}
        assert set(by_id) == {"shelf", "demo-plugin"}
        assert "_dir" not in by_id["demo-plugin"]

        # Logo
        r = await client.get("/api/plugins/demo-plugin/logo")
        assert r.status == 200
        assert "<svg" in await r.text()

        # Open MCP App
        r = await client.post("/api/plugins/demo-plugin/open", json={})
        assert r.status == 200
        opened = await r.json()
        assert opened["server"] == "demo"
        assert opened["tool"] == "open_demo"
        assert opened["resourceUri"] == "ui://demo/app.html"
        assert opened["toolResult"]["structuredContent"] == {"ok": True}

        # UI HTML resource (same-origin frameable inside Deck, not blocked by frame-ancestors 'none')
        r = await client.get("/api/plugins/demo-plugin/ui?server=demo&uri=ui://demo/app.html")
        assert r.status == 200
        assert r.headers.get("X-Frame-Options") == "SAMEORIGIN"
        assert "frame-ancestors 'self'" in r.headers.get("Content-Security-Policy", "")
        assert "demo-ui" in await r.text()

        # RPC tools/call
        r = await client.post("/api/plugins/demo-plugin/rpc", json={
            "server": "demo",
            "method": "tools/call",
            "params": {"name": "echo_value", "arguments": {"v": "hello"}},
        })
        assert r.status == 200
        rpc = await r.json()
        assert rpc["result"]["structuredContent"] == {"v": "hello"}

        # Disallowed RPC method
        r = await client.post("/api/plugins/demo-plugin/rpc", json={"method": "shutdown"})
        assert r.status == 400

        # Disable stops the server and blocks open
        r = await client.post("/api/plugins/demo-plugin/toggle", json={"enabled": False})
        assert r.status == 200
        assert (await r.json())["plugin"]["enabled"] is False
        r = await client.post("/api/plugins/demo-plugin/open", json={})
        assert r.status == 400
    await plugins.stop_all()


@pytest.mark.asyncio
async def test_all_models_endpoint(tmp_path, monkeypatch):
    from deck import agents
    from deck.api import host as host_api

    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setattr(agents, "agents_installed", lambda: ["claude"])
    monkeypatch.setattr(host_api, "_models_cache", {})
    monkeypatch.setattr(host_api, "_models_empty_at", {})
    monkeypatch.setattr(host_api, "_models_inflight", {})
    monkeypatch.setattr(host_api, "_models_disk_loaded", None)

    calls = 0
    orig_local = host_api._local_models

    async def counting_local(kind):
        nonlocal calls
        calls += 1
        return await orig_local(kind)

    monkeypatch.setattr(host_api, "_local_models", counting_local)

    app = make_app()
    async with TestClient(TestServer(app)) as client:
        r = await client.get("/api/models")
        assert r.status == 200
        body = await r.json()
        assert len(body["providers"]) == 1
        assert body["providers"][0]["id"] == "claude"
        assert any(m["model"] == "opus" for m in body["providers"][0]["models"])
        assert calls == 1

        # Second call hits memory cache without re-running CLI
        r2 = await client.get("/api/models")
        assert r2.status == 200
        assert calls == 1

        # Simulate server restart: clear in-memory cache, disk cache still serves immediately
        host_api._models_cache.clear()
        host_api._models_disk_loaded = None
        r3 = await client.get("/api/models")
        assert r3.status == 200
        assert calls == 1

        # ?fresh=1 forces refresh
        r4 = await client.get("/api/models?fresh=1")
        assert r4.status == 200
        assert calls == 2

