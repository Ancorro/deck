import json
import sys
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from deck.agents import agent_models, agent_programs
from deck.api import access
from deck.api.app import make_app
from deck.core import config, settings
from deck.features import plugin_cache, plugin_process, plugin_runtime, plugins
from deck.hosts import host_list, site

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
    assert set(found) == {"shelf", "board", "alpha", "beta"}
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
        assert set(by_id) == {"shelf", "board", "demo-plugin"}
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
        assert opened["webApp"] is None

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
    await plugin_runtime.stop_all()


def test_web_app_takes_only_web_addresses():
    def said(app):
        return plugin_runtime._web_app({"_meta": {"deck/web-app": app}})
    assert said({"url": "https://pc.ts.net:4173/"}) == "https://pc.ts.net:4173/"
    for bad in ({"url": "javascript:alert(1)"}, {"url": "file:///etc/passwd"}, {"url": "https://"}, {"url": 3}, "x", None):
        assert said(bad) == ""
    assert plugin_runtime._web_app({"content": []}) == plugin_runtime._web_app(None) == ""


@pytest.mark.asyncio
async def test_all_models_endpoint(tmp_path, monkeypatch):

    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setattr(agent_programs, "agents_installed", lambda: ["claude"])
    monkeypatch.setattr(agent_models, "model_cache", {})
    monkeypatch.setattr(agent_models, "_models_empty_at", {})
    monkeypatch.setattr(agent_models, "_models_inflight", {})
    monkeypatch.setattr(agent_models, "_models_disk_loaded", None)

    calls = 0
    orig_local = agent_models.local_models

    async def counting_local(kind):
        nonlocal calls
        calls += 1
        return await orig_local(kind)

    monkeypatch.setattr(agent_models, "local_models", counting_local)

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

        agent_models.model_cache.clear()
        agent_models._models_disk_loaded = None
        r3 = await client.get("/api/models")
        assert r3.status == 200
        assert calls == 1

        r4 = await client.get("/api/models?fresh=1")
        assert r4.status == 200
        assert calls == 2


@pytest.mark.asyncio
async def test_flowspec_workflows_local_and_peer_aggregation(tmp_path, monkeypatch):
    from aiohttp import web

    from deck.api import plugins as plugins_api
    from deck.core import auth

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
        monkeypatch.setattr(host_list, "peers", lambda: [{"name": "workstation", "url": peer_url}])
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

            monkeypatch.setattr(host_list, "inventory", lambda: {"workstation": {}, "hub": {}})
            settings.save_settings({"workflow_hosts": {"shared-wf": "workstation"}})
            chosen = await client.get("/api/flowspec/workflows")
            row = next(w for w in (await chosen.json())["workflows"] if w["id"] == "shared-wf")
            assert row["host"] == row["runHost"] == "workstation"
            with pytest.raises(ValueError):
                settings.save_settings({"workflow_hosts": {"shared-wf": "not-a-host"}})
            settings.save_settings({"workflow_hosts": {"shared-wf": None}})
            assert not settings.load_settings().get("workflow_hosts")
            assert (await client.post("/api/flowspec/init", json={})).status == 403


async def test_board_plugin_turns_off_without_losing_cards(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setenv("DECK_PLUGINS", str(tmp_path / "none"))
    async with TestClient(TestServer(make_app())) as client:
        card = await (await client.post("/api/board", json={"title": "Kept"})).json()
        assert (await client.get("/static/plugins/board/page.js")).status == 200
        assert (await client.get("/static/plugins/board/server.py")).status == 404

        assert (await client.post("/api/plugins/board/toggle", json={"enabled": False})).status == 200
        listed = {p["id"]: p for p in (await (await client.get("/api/plugins")).json())["plugins"]}
        assert listed["board"]["enabled"] is False and listed["board"]["page"] is True
        for r in (await client.get("/api/board"), await client.post("/api/board", json={"title": "No"}),
                  await client.delete(f"/api/board/{card['id']}")):
            assert r.status == 409 and "Board is off" in (await r.json())["error"]

        await client.post("/api/plugins/board/toggle", json={"enabled": True})
        assert [c["title"] for c in await (await client.get("/api/board")).json()] == ["Kept"]


def test_board_is_shared_and_forwarded_like_the_rest():
    assert "board.json" in site.WHOLE
    for p in ("/api/board", "/api/board/x1", "/api/board/x1/restore"):
        assert access.WRITES.match(p)
    assert not access.WRITES.match("/api/boards")


@pytest.mark.asyncio
async def test_plugin_ui_etag_disk_cache_fast_open_and_warm(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    proot = tmp_path / "plugins"
    pdir = _make_demo_plugin(proot, "fast-demo")
    monkeypatch.setenv("DECK_PLUGINS", str(proot))
    app = make_app()
    async with TestClient(TestServer(app)) as client:
        r_warm = await client.post("/api/plugins/warm", json={})
        assert r_warm.status == 200
        assert (await r_warm.json())["warming"] == ["fast-demo"]

        r_open = await client.post("/api/plugins/fast-demo/open", json={})
        assert r_open.status == 200
        opened = await r_open.json()
        assert opened["cached"] is False
        assert opened["htmlEtag"].startswith('"')

        r_ui = await client.get("/api/plugins/fast-demo/ui?server=demo&uri=ui://demo/app.html")
        assert r_ui.status == 200
        etag = r_ui.headers["ETag"]
        assert r_ui.headers["Cache-Control"] == "private, no-cache"
        assert "demo-ui" in await r_ui.text()

        r_304 = await client.get(
            "/api/plugins/fast-demo/ui?server=demo&uri=ui://demo/app.html",
            headers={"If-None-Match": f"W/{etag}"},
        )
        assert r_304.status == 304
        assert r_304.headers["ETag"] == etag

        # Stop without clearing disk cache: /open fast and /ui still return cached copy immediately.
        await plugin_runtime.stop_plugin("fast-demo", clear_cache=False)
        plugin_cache._UI_CACHE.clear()
        plugin_cache._OPEN_CACHE.clear()
        r_fast = await client.post("/api/plugins/fast-demo/open", json={"fast": True})
        assert r_fast.status == 200
        fast_body = await r_fast.json()
        assert fast_body["cached"] is True
        assert fast_body["stale"] is True
        assert fast_body["toolResult"]["structuredContent"] == {"ok": True}
        assert fast_body["htmlEtag"] == etag

        # Explicit /stop clears disk cache.
        r_stop = await client.post("/api/plugins/fast-demo/stop")
        assert r_stop.status == 200
        assert not plugin_cache._plugin_cache_dir("fast-demo").exists()

        # Warm again, then touch source app.html to confirm UI cache fingerprint invalidates.
        html_src = pdir / "ui" / "dist" / "app.html"
        spec = plugins.get_plugin("fast-demo")["_servers"]["demo"]
        await client.get("/api/plugins/fast-demo/ui?server=demo&uri=ui://demo/app.html")
        assert plugin_cache.get_ui("fast-demo", "demo", pdir, spec, "ui://demo/app.html") is not None
        html_src.write_text("<html><body>updated</body></html>", encoding="utf-8")
        assert plugin_cache.get_ui("fast-demo", "demo", pdir, spec, "ui://demo/app.html") is None
    await plugin_runtime.stop_all()


@pytest.mark.asyncio
async def test_concurrent_webapp_open_does_not_mutate_shared_inflight_dict(tmp_path, monkeypatch):
    import asyncio

    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    proot = tmp_path / "plugins"
    pdir = _make_demo_plugin(proot, "webapp-demo")
    srv_src = (pdir / "server" / "srv.py").read_text(encoding="utf-8")
    srv_src = srv_src.replace(
        'res = {"content": [{"type": "text", "text": "opened"}], "structuredContent": {"ok": True}}',
        'import time; time.sleep(0.15); '
        'res = {"content": [{"type": "text", "text": "opened"}], '
        '"_meta": {"deck/web-app": {"url": "https://app.example:4173/"}}}',
    )
    (pdir / "server" / "srv.py").write_text(srv_src, encoding="utf-8")
    monkeypatch.setenv("DECK_PLUGINS", str(proot))
    async with TestClient(TestServer(make_app())) as client:
        r1, r2 = await asyncio.gather(
            client.post("/api/plugins/webapp-demo/open", json={}),
            client.post("/api/plugins/webapp-demo/open", json={}),
        )
        assert r1.status == 200 and r2.status == 200
        b1, b2 = await r1.json(), await r2.json()
        want = {"url": "https://app.example:4173/", "origin": "https://app.example:4173"}
        assert b1["webApp"] == want and b2["webApp"] == want
    await plugin_runtime.stop_all()


@pytest.mark.asyncio
async def test_disk_cache_collision_isolation_and_stop_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    proot = tmp_path / "plugins"
    for pid in ("foo", "foo--bar", "foo_bar"):
        _make_demo_plugin(proot, pid)
    monkeypatch.setenv("DECK_PLUGINS", str(proot))
    async with TestClient(TestServer(make_app())) as client:
        await client.post("/api/plugins/foo/open", json={})
        await client.post("/api/plugins/foo--bar/open", json={})
        await client.post("/api/plugins/foo_bar/open", json={})
        assert plugin_cache._plugin_cache_dir("foo").exists()
        assert plugin_cache._plugin_cache_dir("foo--bar").exists()
        assert plugin_cache._plugin_cache_dir("foo_bar").exists()

        # Stopping foo must not delete foo--bar's disk cache.
        assert (await client.post("/api/plugins/foo/stop")).status == 200
        assert not plugin_cache._plugin_cache_dir("foo").exists()
        assert plugin_cache._plugin_cache_dir("foo--bar").exists()

        # Invalid plugin id returns 400 and must not wipe foo_bar.
        assert (await client.post("/api/plugins/foo:bar/stop")).status == 400
        assert plugin_cache._plugin_cache_dir("foo_bar").exists()

        # Distinct long / punctuation server names map to distinct disk cache paths.
        p1 = plugin_cache._open_cache_path("p", "a" * 80 + ":1", "")
        p2 = plugin_cache._open_cache_path("p", "a" * 80 + "/2", "")
        p3 = plugin_cache._open_cache_path("p", "my server", "")
        p4 = plugin_cache._open_cache_path("p", "my_server", "")
        assert len({p1, p2, p3, p4}) == 4
    await plugin_runtime.stop_all()


@pytest.mark.asyncio
async def test_multi_uri_and_multi_tool_cache_keys_do_not_collide(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    proot = tmp_path / "plugins"
    pdir = _make_demo_plugin(proot, "multi-demo")
    multi_srv = r'''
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
        res = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}, "resources": {}},
               "serverInfo": {"name": "multi", "version": "0.1.0"}}
    elif method == "tools/list":
        res = {"tools": [
            {"name": "open_main", "title": "Main", "inputSchema": {"type": "object", "properties": {}},
             "_meta": {"ui": {"resourceUri": "ui://m/main.html"},
                       "com.google.antigravity/ui": {"entrypoints": [{"type": "aux_pane", "title": "Main"}]}}},
            {"name": "open_alt", "title": "Alt", "inputSchema": {"type": "object", "properties": {}},
             "_meta": {"ui": {"resourceUri": "ui://m/aux.html"}}},
        ]}
    elif method == "resources/list":
        res = {"resources": [{"uri": "ui://m/main.html"}, {"uri": "ui://m/aux.html"}]}
    elif method == "resources/read":
        uri = params.get("uri")
        body = "MAIN-HTML" if uri == "ui://m/main.html" else "AUX-HTML"
        res = {"contents": [{"uri": uri, "mimeType": "text/html;profile=mcp-app", "text": body}]}
    elif method == "tools/call":
        name = params.get("name")
        res = {"content": [], "structuredContent": {"tool": name}}
    else:
        res = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\n")
    sys.stdout.flush()
'''
    (pdir / "server" / "srv.py").write_text(multi_srv, encoding="utf-8")
    monkeypatch.setenv("DECK_PLUGINS", str(proot))
    async with TestClient(TestServer(make_app())) as client:
        r_main = await client.post("/api/plugins/multi-demo/open", json={})
        assert (await r_main.json())["tool"] == "open_main"
        assert await (await client.get("/api/plugins/multi-demo/ui")).text() == "MAIN-HTML"

        # Reading secondary URI or opening secondary tool must not clobber defaults.
        assert await (await client.get("/api/plugins/multi-demo/ui?uri=ui://m/aux.html")).text() == "AUX-HTML"
        r_alt = await client.post("/api/plugins/multi-demo/open", json={"tool": "open_alt"})
        assert (await r_alt.json())["tool"] == "open_alt"

        assert await (await client.get("/api/plugins/multi-demo/ui")).text() == "MAIN-HTML"
        r_fast = await client.post("/api/plugins/multi-demo/open", json={"fast": True})
        fast_body = await r_fast.json()
        assert fast_body["tool"] == "open_main"
        assert fast_body["resourceUri"] == "ui://m/main.html"
        assert fast_body["toolResult"]["structuredContent"] == {"tool": "open_main"}
    await plugin_runtime.stop_all()


@pytest.mark.asyncio
async def test_ui_fingerprint_custom_html_arg_and_dynamic_ttl(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    proot = tmp_path / "plugins"
    pdir = _make_demo_plugin(proot, "custom-html")
    (pdir / "ui" / "dist" / "app.html").unlink()
    custom = tmp_path / "external.html"
    custom.write_text("<html>v1</html>", encoding="utf-8")
    (pdir / "mcp_config.json").write_text(json.dumps({
        "mcpServers": {
            "demo": {"command": sys.executable, "args": ["${PLUGIN_ROOT}/server/srv.py", f"--html={custom}"]},
        }
    }), encoding="utf-8")
    monkeypatch.setenv("DECK_PLUGINS", str(proot))
    spec = plugins.get_plugin("custom-html")["_servers"]["demo"]
    plugin_cache.save_ui("custom-html", "demo", pdir, spec, "ui://demo/app.html", "<html>v1</html>", is_default=True)
    assert plugin_cache.get_ui("custom-html", "demo", pdir, spec, None) is not None
    custom.write_text("<html>version-2-longer</html>", encoding="utf-8")
    assert plugin_cache.get_ui("custom-html", "demo", pdir, spec, None) is None

    # Dynamic plugin with no HTML file expires once DYNAMIC_UI_CACHE_TTL passes.
    custom.unlink()
    monkeypatch.setattr(plugin_cache, "DYNAMIC_UI_CACHE_TTL", 10.0)
    plugin_cache.save_ui("custom-html", "demo", pdir, spec, "ui://demo/app.html", "<html>dyn</html>", is_default=True)
    assert plugin_cache.get_ui("custom-html", "demo", pdir, spec, None) is not None
    for entry in plugin_cache._UI_CACHE.values():
        entry["cachedAt"] -= 20.0
    for meta_path in plugin_cache._plugin_cache_dir("custom-html").glob("*.meta.json"):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["cachedAt"] -= 20.0
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
    assert plugin_cache.get_ui("custom-html", "demo", pdir, spec, None) is None


@pytest.mark.asyncio
async def test_stop_and_disable_cancel_inflight_and_block_cache_repopulate(tmp_path, monkeypatch):
    import asyncio

    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    proot = tmp_path / "plugins"
    pdir = _make_demo_plugin(proot, "race-demo")
    srv_src = (pdir / "server" / "srv.py").read_text(encoding="utf-8")
    srv_src = srv_src.replace(
        'if name == "open_demo":',
        'if name == "open_demo":\n            import time; time.sleep(0.4)',
    )
    (pdir / "server" / "srv.py").write_text(srv_src, encoding="utf-8")
    monkeypatch.setenv("DECK_PLUGINS", str(proot))

    open_task = asyncio.create_task(plugin_runtime.open_plugin_ui("race-demo"))
    await asyncio.sleep(0.1)
    await plugin_runtime.stop_plugin("race-demo", clear_cache=True)
    with pytest.raises((asyncio.CancelledError, Exception)):
        await open_task
    assert not any(k[0] == "race-demo" for k in plugin_process.RUNNING)
    assert not any(k[0] == "race-demo" for k in plugin_runtime._STARTING_PROCS)
    assert not plugin_cache._plugin_cache_dir("race-demo").exists()

    # stop_all cancels _OPEN_INFLIGHT tasks too.
    t2 = asyncio.create_task(plugin_runtime.open_plugin_ui("race-demo"))
    await asyncio.sleep(0.05)
    await plugin_runtime.stop_all()
    assert not plugin_runtime._OPEN_INFLIGHT
    with pytest.raises((asyncio.CancelledError, Exception)):
        await t2

    # Local disable override holds until settings.json changes.
    settings_path = tmp_path / "data" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text("{}", encoding="utf-8")
    plugins.note_disabled("race-demo")
    assert plugins.get_plugin("race-demo")["enabled"] is False
    settings_path.write_text('{"plugins": {"race-demo": {"enabled": true}}}', encoding="utf-8")
    assert plugins.get_plugin("race-demo")["enabled"] is True


@pytest.mark.asyncio
async def test_fast_open_validates_cached_webapp_and_timestamp(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    proot = tmp_path / "plugins"
    _make_demo_plugin(proot, "bad-cache")
    monkeypatch.setenv("DECK_PLUGINS", str(proot))
    app = make_app()
    async with TestClient(TestServer(app)) as client:
        for bad_url in ("ftp://evil.example/", "javascript:alert(1)", "https://", 123):
            plugin_cache._OPEN_CACHE.clear()
            plugin_cache.save_open("bad-cache", "demo", None, {
                "server": "demo", "tool": "open_demo", "resourceUri": "ui://demo/app.html",
                "toolResult": {}, "webApp": bad_url, "tools": [], "htmlEtag": 99, "cachedAt": "bad",
            })
            r = await client.post("/api/plugins/bad-cache/open", json={"fast": True})
            assert r.status == 200
            body = await r.json()
            assert body["webApp"] is None
            assert body["htmlEtag"] == ""
            assert body["stale"] is True

        for bad_ts in (float("nan"), float("inf"), float("-inf")):
            plugin_cache._OPEN_CACHE.clear()
            plugin_cache.save_open("bad-cache", "demo", None, {
                "server": "demo", "tool": "open_demo", "resourceUri": "ui://demo/app.html",
                "toolResult": {}, "webApp": "", "tools": [], "htmlEtag": '"x"', "cachedAt": bad_ts,
            })
            body = await (await client.post("/api/plugins/bad-cache/open", json={"fast": True})).json()
            assert body["stale"] is True
    await plugin_runtime.stop_all()


@pytest.mark.asyncio
async def test_bundle5_hash_injectivity_fingerprint_cwd_and_local_disable(tmp_path, monkeypatch):
    import asyncio

    # ITEM-33: _hash_key must be injective even with embedded NUL characters.
    assert plugin_cache._hash_key("a\0b", "c") != plugin_cache._hash_key("a", "b\0c")

    # ITEM-34: ${PLUGIN_DATA} resolves to pdir/data, relative --html resolves against spec['cwd'],
    # mcp_config.json changes invalidate, and UI_CACHE_TTL bounds HTML cache lifetime.
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    proot = tmp_path / "plugins"
    pdir = _make_demo_plugin(proot, "cwd-demo")
    (pdir / "ui" / "dist" / "app.html").unlink()
    workdir = pdir / "sub"
    workdir.mkdir()
    html_file = workdir / "page.html"
    html_file.write_text("<html>v1</html>", encoding="utf-8")
    data_html = pdir / "data" / "dyn.html"
    data_html.parent.mkdir(parents=True)
    data_html.write_text("<html>d1</html>", encoding="utf-8")
    (pdir / "mcp_config.json").write_text(json.dumps({
        "mcpServers": {
            "demo": {
                "command": sys.executable,
                "cwd": "${PLUGIN_ROOT}/sub",
                "args": ["../server/srv.py", "--html=page.html", "--extra=${PLUGIN_DATA}/dyn.html"],
            }
        }
    }), encoding="utf-8")
    monkeypatch.setenv("DECK_PLUGINS", str(proot))
    spec = plugins.get_plugin("cwd-demo")["_servers"]["demo"]
    paths = plugin_cache._html_arg_paths(pdir, spec)
    assert any(p.resolve() == html_file.resolve() for p in paths)
    assert any(p.resolve() == data_html.resolve() for p in paths)

    plugin_cache.save_ui("cwd-demo", "demo", pdir, spec, "ui://demo/app.html", "<html>v1</html>", is_default=True)
    assert plugin_cache.get_ui("cwd-demo", "demo", pdir, spec, None) is not None
    data_html.write_text("<html>d2-updated</html>", encoding="utf-8")
    assert plugin_cache.get_ui("cwd-demo", "demo", pdir, spec, None) is None

    # Finite UI_CACHE_TTL applies even when an HTML file exists.
    monkeypatch.setattr(plugin_cache, "UI_CACHE_TTL", 5.0)
    plugin_cache.save_ui("cwd-demo", "demo", pdir, spec, "ui://demo/app.html", "<html>ttl</html>", is_default=True)
    for entry in plugin_cache._UI_CACHE.values():
        entry["cachedAt"] -= 10.0
    for mp in plugin_cache._plugin_cache_dir("cwd-demo").glob("*.meta.json"):
        meta = json.loads(mp.read_text(encoding="utf-8"))
        meta["cachedAt"] -= 10.0
        mp.write_text(json.dumps(meta), encoding="utf-8")
    assert plugin_cache.get_ui("cwd-demo", "demo", pdir, spec, None) is None

    # ITEM-35: _LOCAL_DISABLED survives unrelated per-host writes (same site.rev() and same plugin pref).
    monkeypatch.setattr(site, "_state", {**site._state, "rev": 1})
    plugins.note_disabled("cwd-demo")
    assert plugins.get_plugin("cwd-demo")["enabled"] is False
    settings.save_settings({"led": "#123456"})
    assert plugins.get_plugin("cwd-demo")["enabled"] is False
    monkeypatch.setattr(site, "_state", {**site._state, "rev": 2})
    assert plugins.get_plugin("cwd-demo")["enabled"] is True

    # ITEM-43 & ITEM-44: deterministic warm_plugins cancellation does not raise CancelledError or abort sibling.
    _make_demo_plugin(proot, "other-demo")
    started = asyncio.Event()
    gate = asyncio.Event()
    other_done = asyncio.Event()

    class _FakeProc:
        server_name = "demo"

    async def fake_ensure(pid, server_name=None, *, expected_gen=None):
        if pid == "cwd-demo":
            started.set()
            await gate.wait()
        return _FakeProc(), plugins.get_plugin(pid)

    async def fake_read(pid, server_name=None, uri=None, *, fresh=False, is_default=False, expected_gen=None):
        if pid == "other-demo":
            other_done.set()
        return "<html>ok</html>", "demo", "ui://demo/app.html", '"ok"'

    monkeypatch.setattr(plugin_runtime, "ensure_server", fake_ensure)
    monkeypatch.setattr(plugin_runtime, "read_ui_html", fake_read)
    warm_task = asyncio.create_task(plugin_runtime.warm_plugins(["cwd-demo", "other-demo"]))
    await asyncio.wait_for(started.wait(), timeout=2.0)
    await plugin_runtime.stop_plugin("cwd-demo", clear_cache=True)
    warmed = await asyncio.wait_for(warm_task, timeout=2.0)
    assert other_done.is_set()
    assert "other-demo" in warmed and "cwd-demo" not in warmed
    assert not any(k[0] == "cwd-demo" for k in plugin_process.RUNNING)
    assert not any(k[0] == "cwd-demo" for k in plugin_runtime._STARTING_PROCS)
    await plugin_runtime.stop_all()


@pytest.mark.asyncio
async def test_peer_proxy_forwards_etag_and_304(tmp_path, monkeypatch):
    from aiohttp import web

    from deck.core import auth

    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setattr(auth, "host_key", lambda: "k")
    seen_inm: list[str] = []

    async def peer_ui(request: web.Request) -> web.Response:
        inm = request.headers.get("If-None-Match", "")
        seen_inm.append(inm)
        if inm == '"abc123"':
            return web.Response(status=304, headers={"ETag": '"abc123"', "Cache-Control": "private, no-cache"})
        return web.Response(text="<html>peer</html>", content_type="text/html", headers={"ETag": '"abc123"'})

    peer_app = web.Application()
    peer_app.router.add_get("/api/plugins/hw/ui", peer_ui)
    async with TestServer(peer_app) as peer_srv:
        peer_url = str(peer_srv.make_url("")).rstrip("/")
        monkeypatch.setattr(host_list, "peers", lambda: [{"name": "peer", "url": peer_url}])
        async with TestClient(TestServer(make_app())) as client:
            r1 = await client.get("/peer/peer/api/plugins/hw/ui")
            assert r1.status == 200
            assert r1.headers["ETag"] == '"abc123"'
            r2 = await client.get("/peer/peer/api/plugins/hw/ui", headers={"If-None-Match": '"abc123"'})
            assert r2.status == 304
            assert r2.headers["ETag"] == '"abc123"'
            assert seen_inm == ["", '"abc123"']


@pytest.mark.asyncio
async def test_add_and_remove_local_and_git_plugins(tmp_path, monkeypatch):
    import subprocess

    data_dir = tmp_path / "data"
    proot = data_dir / "plugins"
    monkeypatch.setattr(config, "DATA", data_dir)
    monkeypatch.setenv("DECK_PLUGINS", str(proot))
    monkeypatch.setattr(site, "_state", {**site._state, "role": "writer"})
    plugins.invalidate_cache()

    src_dir = tmp_path / "src-plugins" / "local-demo"
    _make_demo_plugin(tmp_path / "src-plugins", "local-demo")
    bad_dir = tmp_path / "src-plugins" / "no-manifest"
    bad_dir.mkdir(parents=True)

    # Create a local bare git repo containing a plugin.
    repo_work = tmp_path / "git-work"
    _make_demo_plugin(tmp_path, "git-work")
    bare_repo = tmp_path / "git-demo.git"
    subprocess.run(["git", "init", "--bare", str(bare_repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_work), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_work), "config", "user.email", "test@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_work), "config", "user.name", "Test"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_work), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_work), "commit", "-m", "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_work), "push", str(bare_repo), "HEAD:refs/heads/main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(bare_repo), "symbolic-ref", "HEAD", "refs/heads/main"], check=True, capture_output=True)

    async with TestClient(TestServer(make_app())) as client:
        # Built-in Review is non-removable and cannot be deleted.
        r_list = await client.get("/api/plugins")
        shelf = next(p for p in (await r_list.json())["plugins"] if p["id"] == "shelf")
        assert shelf["removable"] is False
        r_del_builtin = await client.delete("/api/plugins/shelf")
        assert r_del_builtin.status == 400

        # Invalid source / missing manifest / bad id rejected.
        assert (await client.post("/api/plugins/add", json={"source": str(bad_dir)})).status == 400
        assert (await client.post("/api/plugins/add", json={"source": str(src_dir), "id": "../escape"})).status == 400

        # Add local folder -> linked, removable, duplicate rejected.
        r_add = await client.post("/api/plugins/add", json={"source": str(src_dir)})
        assert r_add.status == 201
        info = (await r_add.json())["plugin"]
        assert info["id"] == "local-demo" and info["removable"] is True
        assert (await client.post("/api/plugins/add", json={"source": str(src_dir)})).status == 400

        # Removing linked plugin deletes only the link/junction, never the target folder.
        r_del = await client.delete("/api/plugins/local-demo")
        assert r_del.status == 200
        assert (await r_del.json())["removed"] == "local-demo"
        assert (src_dir / "plugin.json").is_file()
        assert not (proot / "local-demo").exists()

        # Add from git URL (file:// bare repo) and remove cleanly.
        r_git = await client.post("/api/plugins/add", json={"source": bare_repo.as_uri(), "id": "git-demo"})
        assert r_git.status == 201
        assert (await r_git.json())["plugin"]["id"] == "git-demo"
        assert (proot / "git-demo" / "plugin.json").is_file()
        r_del_git = await client.delete("/api/plugins/git-demo")
        assert r_del_git.status == 200
        assert not (proot / "git-demo").exists()
        assert (await client.delete("/api/plugins/git-demo")).status == 404
