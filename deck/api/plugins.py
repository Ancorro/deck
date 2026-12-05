"""HTTP routes for Antigravity-compatible plugins and MCP Apps UI hosting."""
from __future__ import annotations

import asyncio
import html

from aiohttp import web

from .. import plugins as mod
from .. import settings
from . import bad_request, read_json_obj


async def list_plugins(_):
    items = await asyncio.to_thread(mod.discover)
    roots = [str(r) for r in mod.plugin_roots()]
    return web.json_response({"plugins": [mod.public_info(p) for p in items], "roots": roots})


async def plugin_logo(request):
    pid = request.match_info["id"]
    found = await asyncio.to_thread(mod.logo_file, pid)
    if not found:
        return web.json_response({"error": "logo not found"}, status=404)
    path, ctype = found
    return web.FileResponse(path, headers={"Content-Type": ctype, "Cache-Control": "private, max-age=300"})


async def toggle_plugin(request):
    pid = request.match_info["id"]
    body = await read_json_obj(request)
    if "enabled" not in body:
        return bad_request("enabled is required")
    enabled = bool(body["enabled"])
    p = await asyncio.to_thread(mod.get_plugin, pid)
    if not p:
        return web.json_response({"error": f"plugin not found: {pid}"}, status=404)
    try:
        await asyncio.to_thread(settings.save_settings, {"plugins": {pid: {"enabled": enabled}}})
    except ValueError as e:
        return bad_request(e)
    if not enabled:
        await mod.stop_plugin(pid)
    updated = await asyncio.to_thread(mod.get_plugin, pid)
    return web.json_response({"plugin": mod.public_info(updated) if updated else None})


async def open_plugin(request):
    pid = request.match_info["id"]
    body = await read_json_obj(request, optional=True)
    server_name = body.get("server") if isinstance(body.get("server"), str) else None
    tool_name = body.get("tool") if isinstance(body.get("tool"), str) else None
    arguments = body.get("arguments") if isinstance(body.get("arguments"), dict) else None
    try:
        data = await mod.open_plugin_ui(pid, server_name=server_name, tool_name=tool_name, arguments=arguments)
        return web.json_response(data)
    except ValueError as e:
        return bad_request(e)
    except (mod.McpError, OSError) as e:
        return web.json_response({"error": str(e)}, status=502)


async def plugin_ui(request):
    pid = request.match_info["id"]
    server_name = request.query.get("server") or None
    uri = request.query.get("uri") or None
    try:
        html_text, _, _ = await mod.read_ui_html(pid, server_name=server_name, uri=uri)
        return web.Response(text=html_text, content_type="text/html", charset="utf-8",
                            headers={
                                "Cache-Control": "no-store",
                                "X-Frame-Options": "SAMEORIGIN",
                                "Content-Security-Policy": "frame-ancestors 'self'",
                            })
    except ValueError as e:
        return bad_request(e)
    except (mod.McpError, OSError) as e:
        return web.Response(
            text=f"<!doctype html><html><body><pre>{html.escape(str(e))}</pre></body></html>",
            content_type="text/html",
            status=502,
            headers={
                "Cache-Control": "no-store",
                "X-Frame-Options": "SAMEORIGIN",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox; default-src 'none'; frame-ancestors 'self'",
            },
        )


async def plugin_rpc(request):
    pid = request.match_info["id"]
    body = await read_json_obj(request)
    method = body.get("method")
    if not isinstance(method, str) or not method:
        return bad_request("method is required")
    params = body.get("params")
    if params is not None and not isinstance(params, dict):
        return bad_request("params must be an object")
    server_name = body.get("server") if isinstance(body.get("server"), str) else None
    try:
        res = await mod.rpc_call(pid, method, params=params, server_name=server_name)
        return web.json_response({"result": res})
    except ValueError as e:
        return bad_request(e)
    except (mod.McpError, OSError) as e:
        code = e.code if isinstance(e, mod.McpError) else -32000
        return web.json_response({"error": {"code": code, "message": str(e)}}, status=200)


async def stop_plugin_route(request):
    pid = request.match_info["id"]
    stopped = await mod.stop_plugin(pid)
    return web.json_response({"stopped": stopped})


def routes() -> list[web.RouteDef]:
    return [
        web.get("/api/plugins", list_plugins),
        web.get("/api/plugins/{id}/logo", plugin_logo),
        web.post("/api/plugins/{id}/toggle", toggle_plugin),
        web.post("/api/plugins/{id}/open", open_plugin),
        web.get("/api/plugins/{id}/ui", plugin_ui),
        web.post("/api/plugins/{id}/rpc", plugin_rpc),
        web.post("/api/plugins/{id}/stop", stop_plugin_route),
    ]
