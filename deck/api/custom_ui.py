import asyncio
from typing import Any

from aiohttp import web

from ..core import config, settings
from ..features import custom_ui as mod
from . import Fields, error_response, json_route, read_json_obj


async def save(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    try:
        return web.json_response(await asyncio.to_thread(mod.save, request.match_info["id"], body))
    except mod.Conflict as e:
        return web.json_response({"error": str(e)}, status=409)
    except (OSError, ValueError) as e:
        return error_response(e)


async def file(request: web.Request) -> web.Response:
    try:
        body, ctype = await asyncio.to_thread(mod.file, *(request.match_info[k] for k in ("id", "version", "file")))
    except (OSError, ValueError) as e:
        return error_response(e)
    return web.Response(body=body, content_type=ctype, charset="utf-8" if ctype.startswith("text/") else None,
                        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})


def delete(body: Fields) -> None:
    mod.delete(body["id"])
    if settings.scalar("customui") == body["id"]:
        settings.save_settings({"customui": ""})


def _listing(_body: Fields) -> dict[str, Any]:
    return {"using": settings.scalar("customui"), "folder": config.UI_DIR, "customs": mod.listing()}


def routes() -> list[web.RouteDef]:
    return [
        json_route("GET", "/api/custom-ui", _listing),
        json_route("GET", "/api/custom-ui/{id}", lambda b: mod.get(b["id"])),
        web.put("/api/custom-ui/{id}", save),
        json_route("DELETE", "/api/custom-ui/{id}", delete),
        json_route("POST", "/api/custom-ui/{id}/copy", lambda b: mod.copy(b["id"])),
        json_route("POST", "/api/custom-ui/{id}/undo", lambda b: mod.undo(b["id"])),
        json_route("POST", "/api/custom-ui/{id}/report", lambda b: {"reports": mod.report(b["id"], b)}),
        web.get("/api/custom-ui/{id}/{version}/{file}", file),
    ]
