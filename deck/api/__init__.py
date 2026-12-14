"""Deck's web API: shared HTTP helpers for the route modules (the application itself is deck/api/app.py)."""
import asyncio
import json
from collections.abc import Callable
from typing import Any, cast

from aiohttp import WSMsgType, web

from .. import auth

type Fields = dict[str, Any]  # a request's query, JSON body and path fields (a later one wins a clash)


def bad_request(e: Exception | str) -> web.Response:
    return web.json_response({"error": str(e)}, status=400)


def error_response(e: OSError | ValueError | RuntimeError) -> web.Response:
    """An expected failure as {"error"}: a missing file 404, a refused path 403, anything else 400."""
    match e:
        case FileNotFoundError():
            return web.json_response({"error": str(e)}, status=404)
        case PermissionError() | IsADirectoryError() | NotADirectoryError():
            return web.json_response({"error": str(e) or "not allowed"}, status=403)
        case _:
            return bad_request(e)


async def answer[**P](fn: Callable[P, Any], *args: P.args, **kwargs: P.kwargs) -> web.Response:
    """Run a blocking call in a thread and answer its result as JSON ({"ok": true} for None)."""
    try:
        out = await asyncio.to_thread(fn, *args, **kwargs)
    except (OSError, ValueError, RuntimeError) as e:
        return error_response(e)
    return web.json_response({"ok": True} if out is None else out)


def json_route(method: str, path: str, fn: Callable[[Fields], Any]) -> web.RouteDef:
    """A route answered by answer(fn, fields): fn reads the query, the JSON body (POST, PUT) and the path's fields."""
    async def handler(request: web.Request) -> web.Response:
        body = await read_json_obj(request, optional=True) if request.method in ("POST", "PUT") else {}
        return await answer(fn, {**request.query, **body, **request.match_info})
    return web.route(method, path, handler)


async def read_json_obj(request: web.Request, *, optional: bool = False) -> dict[str, Any]:
    if optional and not request.can_read_body:
        return {}
    raw = await request.read()
    if optional and not raw.strip():
        return {}
    try:
        body = json.loads(raw.decode("utf-8-sig"))
    except ValueError:
        raise web.HTTPBadRequest(text=json.dumps({"error": "invalid JSON"}), content_type="application/json") from None
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text=json.dumps({"error": "JSON object required"}), content_type="application/json")
    return cast(dict[str, Any], body)


def host_only(request: web.Request) -> None:
    if request.headers.get("X-Deck-Proxy") or not auth.is_host(request.headers.get("Authorization")):
        raise web.HTTPForbidden()


async def ws_pipe(ws: web.WebSocketResponse, up: Any) -> web.WebSocketResponse:
    async def pipe(a: Any, b: Any) -> None:
        async for m in a:
            if m.type == WSMsgType.BINARY:
                await b.send_bytes(m.data)
            elif m.type == WSMsgType.TEXT:
                await b.send_str(m.data)

    tasks = [asyncio.ensure_future(pipe(ws, up)), asyncio.ensure_future(pipe(up, ws))]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await up.close()
        await ws.close()
    return ws
