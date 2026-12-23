from __future__ import annotations

import asyncio
import html
import json
import os
import shutil
from pathlib import Path
from typing import Any, cast

import aiohttp
from aiohttp import web

from .. import auth, config, settings
from .. import plugins as mod
from . import bad_request, read_json_obj


def _flowspec_workflows_dir() -> Path | None:
    env_dir = os.environ.get("FLOWSPEC_DIR", "").strip()
    candidates = ([Path(os.path.expanduser(env_dir))] if env_dir else []) + [
        Path.home() / "Desktop" / "projects" / "agent-workflow-viewer",
        Path.home() / "src" / "agent-workflow-viewer",
        Path.home() / "projects" / "agent-workflow-viewer",
        Path.home() / "work" / "agent-workflow-viewer",
    ]
    for root in candidates:
        wf = root / "workflows"
        if wf.is_dir():
            return wf
    return None


def _read_flowspec_workflows() -> list[dict[str, Any]]:
    wf_dir = _flowspec_workflows_dir()
    if wf_dir is None:
        return []
    out: list[dict[str, Any]] = []
    for f in sorted(wf_dir.glob("*.json")):
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        d = cast(dict[str, Any], doc)
        wid = str(d.get("id") or f.stem).strip()
        if not wid:
            continue
        nodes, edges = (cast(list[Any], v) if isinstance(v := d.get(k), list) else [] for k in ("nodes", "edges"))
        comp = sum(1 for n in nodes if isinstance(n, dict) and cast(dict[str, Any], n).get("type") == "workflowNode")
        out.append({
            "id": wid,
            "name": str(d.get("name") or wid),
            "description": str(d.get("description") or ""),
            "category": str(d.get("category") or "general"),
            "version": str(d.get("version") or ""),
            "nodeCount": comp,
            "edgeCount": len(edges),
            "file": f.as_posix(),
            "host": config.HOST_NAME,
        })
    out.sort(key=lambda w: str(w["name"]).lower())
    return out


async def _peer_flowspec_workflows(app: web.Application, peer: dict[str, Any]) -> list[dict[str, Any]]:
    peer_name = str(peer.get("name") or "")
    if not peer_name:
        return []
    try:
        async with app["peer_http"].get(
            settings.peer_url(peer, "/api/flowspec/workflows?local=1"),
            timeout=aiohttp.ClientTimeout(total=3, sock_connect=2),
            headers=auth.host_headers(),
        ) as r:
            if r.status != 200:
                return []
            payload = await r.json()
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
        return []
    raw = payload.get("workflows") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        row = dict(cast(dict[str, Any], item))
        if not str(row.get("id") or "").strip():
            continue
        row.setdefault("host", peer_name)
        out.append(row)
    return out


def _merge_flowspec_workflows(groups: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for group in groups:
        for wf in group:
            key = str(wf.get("id") or "").strip().lower()
            if key and key not in seen:
                seen[key] = wf
    out = list(seen.values())
    out.sort(key=lambda w: str(w.get("name") or w.get("id") or "").lower())
    return out


async def init_peer_workflow(request: web.Request) -> web.Response:
    """Initialize on this peer so paths, permissions and child sessions are local."""
    if not auth.is_host(request.headers.get("Authorization")) or not request.headers.get("X-Deck-Proxy"):
        raise web.HTTPForbidden()
    body = await read_json_obj(request)
    if body.get("host") != config.HOST_NAME:
        return bad_request("Wrong FlowSpec destination")
    wf_dir = _flowspec_workflows_dir()
    node = shutil.which("node")
    if not wf_dir or not node or not (wf_dir.parent / "bin/flowspec.mjs").is_file():
        return web.json_response({"error": "FlowSpec is not installed on this host"}, status=503)
    proc = await asyncio.create_subprocess_exec(
        node, "bin/flowspec.mjs", "init", "--stdin", "--json", cwd=wf_dir.parent,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(json.dumps(body).encode()), timeout=90)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return web.json_response({"error": "Initialization timed out. Check Deck before retrying."}, status=504)
    if proc.returncode:
        return bad_request(err.decode(errors="replace")[:500] or "FlowSpec init failed")
    return web.Response(body=out, content_type="application/json")


async def list_flowspec_workflows(request: web.Request) -> web.Response:
    local = await asyncio.to_thread(_read_flowspec_workflows)
    include_peers = request.query.get("local") != "1" and auth.host_key() and "peer_http" in request.app
    peers = await asyncio.to_thread(settings.peers) if include_peers else []
    remote_groups = await asyncio.gather(*(_peer_flowspec_workflows(request.app, p) for p in peers))
    groups = [local, *remote_groups]
    preferred = (await asyncio.to_thread(settings.load_settings)).get("workflow_hosts", {})
    selected = [row for group in groups for row in group if preferred.get(row["id"]) == row.get("host")]
    items = _merge_flowspec_workflows([selected, *groups])
    for row in items:
        if row["id"] in preferred:
            row["runHost"] = preferred[row["id"]]
    return web.json_response({"workflows": items})


async def list_plugins(_request: web.Request) -> web.Response:
    items = await asyncio.to_thread(mod.discover)
    return web.json_response({"plugins": [mod.public_info(p) for p in items]})


async def plugin_logo(request: web.Request) -> web.StreamResponse:
    found = await asyncio.to_thread(mod.logo_file, request.match_info["id"])
    if not found:
        return web.json_response({"error": "logo not found"}, status=404)
    path, ctype = found
    return web.FileResponse(path, headers={"Content-Type": ctype, "Cache-Control": "private, max-age=300"})


async def toggle_plugin(request: web.Request) -> web.Response:
    pid = request.match_info["id"]
    body = await read_json_obj(request)
    if "enabled" not in body:
        return bad_request("enabled is required")
    enabled = bool(body["enabled"])
    if not await asyncio.to_thread(mod.get_plugin, pid):
        return web.json_response({"error": f"plugin not found: {pid}"}, status=404)
    try:
        await asyncio.to_thread(settings.save_settings, {"plugins": {pid: {"enabled": enabled}}})
    except ValueError as e:
        return bad_request(e)
    if not enabled:
        await mod.stop_plugin(pid)
    updated = await asyncio.to_thread(mod.get_plugin, pid)
    return web.json_response({"plugin": mod.public_info(updated) if updated else None})


def _str(body: dict[str, Any], key: str) -> str | None:
    v = body.get(key)
    return v if isinstance(v, str) else None


async def open_plugin(request: web.Request) -> web.Response:
    body = await read_json_obj(request, optional=True)
    args = body.get("arguments")
    try:
        return web.json_response(await mod.open_plugin_ui(
            request.match_info["id"], server_name=_str(body, "server"), tool_name=_str(body, "tool"),
            arguments=cast(dict[str, Any], args) if isinstance(args, dict) else None))
    except ValueError as e:
        return bad_request(e)
    except (mod.McpError, OSError) as e:
        return web.json_response({"error": str(e)}, status=502)


async def plugin_ui(request: web.Request) -> web.Response:
    pid = request.match_info["id"]
    try:
        html_text, _, _ = await mod.read_ui_html(pid, server_name=request.query.get("server") or None,
                                                 uri=request.query.get("uri") or None)
        return web.Response(text=html_text, content_type="text/html", charset="utf-8",
                            headers={"Cache-Control": "no-store", "X-Frame-Options": "SAMEORIGIN",
                                     "Content-Security-Policy": "frame-ancestors 'self'"})
    except ValueError as e:
        return bad_request(e)
    except (mod.McpError, OSError) as e:
        return web.Response(
            text=f"<!doctype html><html><body><pre>{html.escape(str(e))}</pre></body></html>",
            content_type="text/html", status=502,
            headers={"Cache-Control": "no-store", "X-Frame-Options": "SAMEORIGIN", "X-Content-Type-Options": "nosniff",
                     "Content-Security-Policy": "sandbox; default-src 'none'; frame-ancestors 'self'"},
        )


async def plugin_rpc(request: web.Request) -> web.Response:
    pid = request.match_info["id"]
    body = await read_json_obj(request)
    method = body.get("method")
    if not isinstance(method, str) or not method:
        return bad_request("method is required")
    params = body.get("params")
    if params is not None and not isinstance(params, dict):
        return bad_request("params must be an object")
    try:
        res = await mod.rpc_call(pid, method, params=cast(dict[str, Any] | None, params), server_name=_str(body, "server"))
        return web.json_response({"result": res})
    except ValueError as e:
        return bad_request(e)
    except (mod.McpError, OSError) as e:
        code = e.code if isinstance(e, mod.McpError) else -32000
        return web.json_response({"error": {"code": code, "message": str(e)}}, status=200)


async def stop_plugin_route(request: web.Request) -> web.Response:
    return web.json_response({"stopped": await mod.stop_plugin(request.match_info["id"])})


def routes() -> list[web.RouteDef]:
    return [
        web.get("/api/plugins", list_plugins),
        web.get("/api/plugins/{id}/logo", plugin_logo),
        web.post("/api/plugins/{id}/toggle", toggle_plugin),
        web.post("/api/plugins/{id}/open", open_plugin),
        web.get("/api/plugins/{id}/ui", plugin_ui),
        web.post("/api/plugins/{id}/rpc", plugin_rpc),
        web.post("/api/plugins/{id}/stop", stop_plugin_route),
        web.get("/api/flowspec/workflows", list_flowspec_workflows),
        web.post("/api/flowspec/init", init_peer_workflow),
    ]
