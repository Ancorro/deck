import json
import sys
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from deck import config, plugins, settings
from deck.api.app import make_app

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
    assert found["shelf"]["displayName"] == "Review"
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
        r = await client.get("/api/plugins")
        assert r.status == 200
        body = await r.json()
        by_id = {p["id"]: p for p in body["plugins"]}
        assert set(by_id) == {"shelf", "demo-plugin"}
        assert "_dir" not in by_id["demo-plugin"]

        r = await client.get("/api/plugins/demo-plugin/logo")
        assert r.status == 200
        assert "<svg" in await r.text()

        r = await client.post("/api/plugins/demo-plugin/open", json={})
        assert r.status == 200
        opened = await r.json()
        assert opened["server"] == "demo"
        assert opened["tool"] == "open_demo"
        assert opened["resourceUri"] == "ui://demo/app.html"
        assert opened["toolResult"]["structuredContent"] == {"ok": True}

        r = await client.get("/api/plugins/demo-plugin/ui?server=demo&uri=ui://demo/app.html")
        assert r.status == 200
        assert r.headers.get("X-Frame-Options") == "SAMEORIGIN"
        assert "frame-ancestors 'self'" in r.headers.get("Content-Security-Policy", "")
        assert "demo-ui" in await r.text()

        r = await client.post("/api/plugins/demo-plugin/rpc", json={
            "server": "demo",
            "method": "tools/call",
            "params": {"name": "echo_value", "arguments": {"v": "hello"}},
        })
        assert r.status == 200
        rpc = await r.json()
        assert rpc["result"]["structuredContent"] == {"v": "hello"}

        r = await client.post("/api/plugins/demo-plugin/rpc", json={"method": "shutdown"})
        assert r.status == 400

        r = await client.post("/api/plugins/demo-plugin/toggle", json={"enabled": False})
        assert r.status == 200
        assert (await r.json())["plugin"]["enabled"] is False
        r = await client.post("/api/plugins/demo-plugin/open", json={})
        assert r.status == 400
    await plugins.stop_all()


@pytest.mark.asyncio
async def test_all_models_endpoint(tmp_path, monkeypatch):
    from deck import agents

    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setattr(agents, "agents_installed", lambda: ["claude"])
    monkeypatch.setattr(agents, "_models_cache", {})
    monkeypatch.setattr(agents, "_models_empty_at", {})
    monkeypatch.setattr(agents, "_models_inflight", {})
    monkeypatch.setattr(agents, "_models_disk_loaded", None)

    calls = 0
    orig_local = agents._local_models

    async def counting_local(kind):
        nonlocal calls
        calls += 1
        return await orig_local(kind)

    monkeypatch.setattr(agents, "_local_models", counting_local)

    app = make_app()
    async with TestClient(TestServer(app)) as client:
        r = await client.get("/api/models")
        assert r.status == 200
        body = await r.json()
        assert len(body["providers"]) == 1
        assert body["providers"][0]["id"] == "claude"
        assert any(m["model"] == "opus" for m in body["providers"][0]["models"])
        assert calls == 1

        r2 = await client.get("/api/models")
        assert r2.status == 200
        assert calls == 1

        agents._models_cache.clear()
        agents._models_disk_loaded = None
        r3 = await client.get("/api/models")
        assert r3.status == 200
        assert calls == 1

        r4 = await client.get("/api/models?fresh=1")
        assert r4.status == 200
        assert calls == 2


@pytest.mark.asyncio
async def test_flowspec_workflows_local_and_peer_aggregation(tmp_path, monkeypatch):
    from aiohttp import web

    from deck import auth
    from deck.api import plugins as plugins_api

    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setattr(config, "HOST_NAME", "hub")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("FLOWSPEC_DIR", raising=False)
    monkeypatch.setattr(auth, "host_key", lambda: "test-host-key")

    peer_wf_dir = tmp_path / "peer-repo" / "workflows"
    peer_wf_dir.mkdir(parents=True)
    (peer_wf_dir / "dual-pool.json").write_text(json.dumps({
        "id": "dual-pool-auditor-workflow",
        "name": "Research & Audit",
        "description": "Dual-pool research workflow",
        "category": "research",
        "version": "1.0",
        "nodes": [{"id": "n1", "type": "workflowNode"}, {"id": "g1", "type": "groupNode"}],
        "edges": [{"id": "e1"}],
    }), encoding="utf-8")
    (peer_wf_dir / "shared.json").write_text(json.dumps({
        "id": "shared-wf",
        "name": "Peer Shared",
        "nodes": [{"id": "n1", "type": "workflowNode"}],
        "edges": [],
    }), encoding="utf-8")

    peer_seen_queries: list[str] = []

    async def peer_handler(request: web.Request) -> web.Response:
        peer_seen_queries.append(request.query_string)
        assert request.headers.get("Authorization") == "Bearer test-host-key"
        prev = config.HOST_NAME
        monkeypatch.setattr(config, "HOST_NAME", "workstation")
        monkeypatch.setenv("FLOWSPEC_DIR", str(tmp_path / "peer-repo"))
        items = plugins_api._read_flowspec_workflows()
        monkeypatch.setattr(config, "HOST_NAME", prev)
        monkeypatch.delenv("FLOWSPEC_DIR", raising=False)
        return web.json_response({"workflows": items})

    peer_app = web.Application()
    peer_app.router.add_get("/api/flowspec/workflows", peer_handler)
    async with TestServer(peer_app) as peer_srv:
        peer_url = str(peer_srv.make_url("")).rstrip("/")
        monkeypatch.setattr(settings, "peers", lambda: [{"name": "workstation", "url": peer_url}])
        app = make_app()
        async with TestClient(TestServer(app)) as client:
            r_local = await client.get("/api/flowspec/workflows?local=1")
            assert r_local.status == 200
            assert (await r_local.json())["workflows"] == []
            assert peer_seen_queries == []

            r_all = await client.get("/api/flowspec/workflows")
            assert r_all.status == 200
            wfs = (await r_all.json())["workflows"]
            assert [w["id"] for w in wfs] == ["shared-wf", "dual-pool-auditor-workflow"]
            assert all(w["host"] == "workstation" for w in wfs)
            assert peer_seen_queries == ["local=1"]

            local_wf_dir = tmp_path / "local-repo" / "workflows"
            local_wf_dir.mkdir(parents=True)
            (local_wf_dir / "shared.json").write_text(json.dumps({
                "id": "shared-wf",
                "name": "Local Shared",
                "nodes": [],
                "edges": [],
            }), encoding="utf-8")
            monkeypatch.setenv("FLOWSPEC_DIR", str(tmp_path / "local-repo"))

            r_merged = await client.get("/api/flowspec/workflows")
            assert r_merged.status == 200
            merged = {w["id"]: w for w in (await r_merged.json())["workflows"]}
            assert merged["shared-wf"]["name"] == "Local Shared"
            assert merged["shared-wf"]["host"] == "hub"
            assert merged["dual-pool-auditor-workflow"]["host"] == "workstation"

            monkeypatch.setattr(settings, "inventory", lambda: {"workstation": {}, "hub": {}})
            settings.save_settings({"workflow_hosts": {"shared-wf": "workstation"}})
            chosen = await client.get("/api/flowspec/workflows")
            row = next(w for w in (await chosen.json())["workflows"] if w["id"] == "shared-wf")
            assert row["host"] == row["runHost"] == "workstation"
            with pytest.raises(ValueError):
                settings.save_settings({"workflow_hosts": {"shared-wf": "not-a-host"}})
            settings.save_settings({"workflow_hosts": {"shared-wf": None}})
            assert not settings.load_settings().get("workflow_hosts")
            assert (await client.post("/api/flowspec/init", json={})).status == 403

