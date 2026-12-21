"""HTTP routes for Antigravity-compatible plugins and MCP Apps UI hosting."""
from __future__ import annotations

import asyncio
import html
import json
import os
from pathlib import Path
from typing import Any, cast

from aiohttp import web

from .. import plugins as mod
from .. import settings
from . import bad_request, read_json_obj


def _flowspec_workflows_dir() -> Path | None:
    env_dir = os.environ.get("FLOWSPEC_DIR", "").strip()
    candidates = ([Path(os.path.expanduser(env_dir))] if env_dir else []) + [
        Path.home() / "Desktop" / "projects" / "agent-workflow-viewer",
        Path.home() / "src" / "agent-workflow-viewer",
        Path.home() / "projects" / "agent-workflow-viewer",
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
        nodes = cast(list[Any], d.get("nodes") or []) if isinstance(d.get("nodes"), list) else []
        edges = cast(list[Any], d.get("edges") or []) if isinstance(d.get("edges"), list) else []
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
        })
    out.sort(key=lambda w: str(w["name"]).lower())
    return out


async def list_flowspec_workflows(_request: web.Request) -> web.Response:
    items = await asyncio.to_thread(_read_flowspec_workflows)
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
    ]
