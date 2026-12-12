"""Shelf, skills file editor, Board cards, and Code view endpoints."""
import asyncio
import re
from pathlib import Path
from typing import Any, cast

from aiohttp import web

from .. import auth, board, code, config, sessions, settings, shelf, site, skills
from . import Fields, answer, error_response, json_route, read_json_obj

DOC_PREVIEW = 3000
_SAFE_SHELF_INLINE = (
    "application/pdf", "text/plain", "text/markdown", "text/csv", "application/json",
    *shelf.IMAGE_TYPES,
)
_BLOCKED_INLINE = frozenset({"text/html", "application/xhtml+xml", "image/svg+xml"})


def new_on_top() -> bool:
    return settings.settings().get("shelfnew") == "top"


def session_meta(body: dict[str, Any]) -> dict[str, Any]:
    name = str(body.get("session", ""))
    return sessions.session_meta(name) if name else {}


async def get_shelf(_request: web.Request) -> web.Response:
    items = await asyncio.to_thread(shelf.load)
    for it in items:
        text = str(it.get("text") or "")
        if len(text) > DOC_PREVIEW:
            it["text"], it["cut"] = text[:DOC_PREVIEW], len(text)
    return web.json_response(items)


async def get_shelf_item(request: web.Request) -> web.Response:
    items = await asyncio.to_thread(shelf.load)
    it = next((x for x in items if x.get("id") == request.match_info["id"]), None)
    if not it:
        raise web.HTTPNotFound()
    fi = cast(dict[str, Any], it["file"]) if isinstance(it.get("file"), dict) else {}
    if (fi.get("linked") and fi.get("host") == config.HOST_NAME
            and await asyncio.to_thread(shelf.refresh_linked, it) and site.role() == "writer"):
        await asyncio.to_thread(shelf.save_item, it)
    return web.json_response(it)


async def link_shelf(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    is_peer = auth.is_host(request.headers.get("Authorization")) and "info" in body

    def link() -> dict[str, Any]:
        info = shelf.peer_link_info(body.get("info")) if is_peer else None
        return shelf.link_file(body, session_meta(body), new_on_top(), info)
    return await answer(link)


async def shelf_mtime(request: web.Request) -> web.Response:
    item_id = request.match_info["id"]

    def _stat() -> dict[str, float | int] | None:
        items = shelf.load()
        it = next((x for x in items if x.get("id") == item_id), None)
        f = shelf.file_path(item_id, items)
        if f is not None:
            try:
                st = f.stat()
                return {"mtime": st.st_mtime, "size": st.st_size}
            except FileNotFoundError:
                pass
        if it and not it.get("deleted"):
            return {"mtime": float(it.get("at") or 0), "size": len(str(it.get("text") or ""))}
        return None

    res = await asyncio.to_thread(_stat)
    if res is None:
        raise web.HTTPNotFound()
    return web.json_response(res)


def put_shelf(body: Fields) -> dict[str, Any]:
    return shelf.add(body, session_meta(body), new_on_top())


async def pin_shelf(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    is_peer = auth.is_host(request.headers.get("Authorization")) and isinstance(body.get("meta"), dict)

    def pin() -> dict[str, Any]:
        name = str(body.get("session", ""))
        if body.get("main") and body.get("folder") and sessions.session_exists(name):
            sessions.set_session_project(name, folder=str(body["folder"]))
        return shelf.pin(body, cast(dict[str, Any], body["meta"]) if is_peer else session_meta(body), new_on_top())
    return await answer(pin)


async def put_shelf_file(request: web.Request) -> web.Response:
    q = request.query
    return await answer(shelf.put_file, request.match_info["id"], q.get("name", ""), q.get("type", ""), await request.read())


async def edit_shelf_text(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    raw_patch = body.get("file_patch")
    patch = (cast(dict[str, Any], raw_patch)
             if auth.is_host(request.headers.get("Authorization")) and isinstance(raw_patch, dict) else None)
    return await answer(shelf.edit_text, request.match_info["id"], str(body.get("text", "")), patch)


async def get_shelf_file(request: web.Request) -> web.FileResponse:
    item_id = request.match_info["id"]

    def _lookup() -> tuple[dict[str, Any], Path | None]:
        items = shelf.load()
        empty: dict[str, Any] = {}
        it = next((x for x in items if x.get("id") == item_id), empty)
        return it, shelf.file_path(item_id, items)

    it, f = await asyncio.to_thread(_lookup)
    if f is None:
        raise web.HTTPNotFound(text="that document's file is on another host, or gone")
    fi = cast(dict[str, Any], it.get("file") or {})
    ctype = str(fi.get("type") or "application/octet-stream").split(";")[0].strip().lower()
    inline = ctype.startswith(_SAFE_SHELF_INLINE) and ctype not in _BLOCKED_INLINE
    fname = re.sub(r"[^\w .,()+-]", "_", str(fi.get("name") or f.name))[:150] or "file"
    headers = {
        "Content-Type": ctype if inline else "application/octet-stream",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-cache" if fi.get("linked") else "private, max-age=3600",
        "Content-Disposition": "inline" if inline else f'attachment; filename="{fname}"',
    }
    if inline and ctype == "application/pdf":
        headers["X-Frame-Options"] = "SAMEORIGIN"
        headers["Content-Security-Policy"] = "default-src 'none'; object-src 'self'; frame-ancestors 'self'"
    else:
        headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
    return web.FileResponse(f, headers=headers)


def arrange_shelf(body: Fields) -> None:
    shelf.arrange(cast(list[dict[str, Any]], body.get("order") or []), cast(list[dict[str, Any]], body.get("folders") or []))


async def agent_shelf(request: web.Request) -> web.Response:
    if not settings.settings().get("shelfagents"):
        return web.Response(status=403, text="The user hasn't let agents read the shelf (Deck: shelf > Agents can read).\n")
    q = request.query
    text = await asyncio.to_thread(shelf.for_agent, q.get("id", ""), q.get("all") == "1")
    return web.Response(text=text, content_type="text/markdown")


def get_skills(q: Fields) -> Any:
    return {"skills": skills.slash_skills()} if q.get("all") == "1" else skills.listing()


async def get_board(_request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(board.load))


def post_board(body: Fields) -> dict[str, Any]:
    return board.post(body, session_meta(body))


async def code_save(request: web.Request) -> web.Response:
    b = await read_json_obj(request)
    base = b.get("base")
    try:
        out = await asyncio.to_thread(code.write, str(b.get("root", "")), str(b.get("path", "")), str(b.get("text", "")),
                                      None if base is None else str(base), str(b.get("eol", "")), bool(b.get("bom")),
                                      bool(b.get("create")))
    except code.Conflict as c:
        return web.json_response({"error": str(c), "conflict": True, "now": c.now}, status=409)
    except FileExistsError as e:
        return web.json_response({"error": str(e)}, status=409)
    except (OSError, ValueError) as e:
        return error_response(e)
    return web.json_response(out)


async def get_local_file(request: web.Request) -> web.StreamResponse:
    try:
        f, info = await asyncio.to_thread(code.resolve_file, request.query.get("path", ""))
    except (OSError, ValueError) as e:
        return error_response(e)
    ctype = str(info["type"])
    inline = (request.query.get("download") != "1") and bool(info["inline"])
    fname = re.sub(r"[^\w .,()+-]", "_", str(info["name"]))[:150] or "file"
    csp = "default-src 'none'; object-src 'self'" if inline and ctype == "application/pdf" else "sandbox; default-src 'none'"
    headers = {
        "Content-Type": ctype if inline else "application/octet-stream",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": csp,
        "Cache-Control": "no-cache",
        "Content-Disposition": "inline" if inline else f'attachment; filename="{fname}"',
    }
    return web.FileResponse(f, headers=headers)


def _s(b: Fields, key: str) -> str:
    return str(b.get(key, ""))


def routes() -> list[web.RouteDef]:
    return [
        web.get("/api/shelf", get_shelf),
        web.get("/api/shelf/agent", agent_shelf),
        web.get("/api/shelf/{id}", get_shelf_item),
        json_route("POST", "/api/shelf", put_shelf),
        web.post("/api/shelf/pin", pin_shelf),
        web.post("/api/shelf/link", link_shelf),
        web.get("/api/shelf/{id}/mtime", shelf_mtime),
        json_route("DELETE", "/api/shelf/{id}", lambda b: shelf.delete(b["id"], b.get("forever") == "1")),
        web.put("/api/shelf/{id}/file", put_shelf_file),
        web.get("/api/shelf/{id}/file", get_shelf_file),
        web.put("/api/shelf/{id}/text", edit_shelf_text),
        json_route("POST", "/api/shelf/{id}/restore", lambda b: shelf.restore(b["id"])),
        json_route("POST", "/api/shelf/{id}/rename", lambda b: shelf.rename(b["id"], _s(b, "title"))),
        json_route("POST", "/api/shelf/{id}/main", lambda b: shelf.main(b["id"], _s(b, "project"))),
        json_route("POST", "/api/shelf/{id}/autoname", lambda b: {"title": shelf.autoname(b["id"])}),
        json_route("POST", "/api/shelf-arrange", arrange_shelf),
        json_route("GET", "/api/skills", get_skills),
        json_route("GET", "/api/skills/stat", lambda b: skills.stat_of(_s(b, "path"))),
        json_route("GET", "/api/skills/file", lambda b: {"path": _s(b, "path"), "text": skills.read(_s(b, "path"))}),
        json_route("PUT", "/api/skills/file", lambda b: skills.write(_s(b, "path"), _s(b, "text"))),
        json_route("GET", "/api/board", lambda _b: board.load()),
        json_route("POST", "/api/board", post_board),
        json_route("PUT", "/api/board/{id}", lambda b: board.move(b["id"], b)),
        json_route("DELETE", "/api/board/{id}", lambda b: board.delete(b["id"], b.get("forever") == "1")),
        json_route("POST", "/api/board/{id}/restore", lambda b: board.restore(b["id"])),
        json_route("GET", "/api/code/list", lambda b: code.listing(_s(b, "root"), _s(b, "path"))),
        json_route("GET", "/api/code/file", lambda b: code.read(_s(b, "root"), _s(b, "path"))),
        json_route("GET", "/api/code/stat", lambda b: code.stat_of(_s(b, "root"), _s(b, "path"))),
        web.put("/api/code/file", code_save),
        json_route("GET", "/api/file/info", lambda b: code.resolve_file(_s(b, "path"))[1]),
        web.get("/api/file", get_local_file),
        json_route("POST", "/api/file/reveal", lambda b: code.reveal_file(_s(b, "path"))),
    ]
