"""Shelf, skills file editor, Board cards, and Code view endpoints."""
import asyncio
import re
from pathlib import Path
from typing import Any, cast

from aiohttp import web

from .. import auth, board, code, config, sessions, settings, shelf, site, skills
from . import bad_request, read_json_obj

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
    try:
        body = await read_json_obj(request)
        info = (shelf.peer_link_info(body.get("info"))
                if auth.is_host(request.headers.get("Authorization")) and "info" in body else None)
        meta = await asyncio.to_thread(session_meta, body)
        return web.json_response(await asyncio.to_thread(shelf.link_file, body, meta, new_on_top(), info))
    except ValueError as e:
        return bad_request(e)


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


async def put_shelf(request: web.Request) -> web.Response:
    try:
        body = await read_json_obj(request)
        meta = await asyncio.to_thread(session_meta, body)
        return web.json_response(await asyncio.to_thread(shelf.add, body, meta, new_on_top()))
    except ValueError as e:
        return bad_request(e)


async def pin_shelf(request: web.Request) -> web.Response:
    try:
        body = await read_json_obj(request)
        name = str(body.get("session", ""))
        if body.get("main") and body.get("folder") and await asyncio.to_thread(sessions.session_exists, name):
            await asyncio.to_thread(sessions.set_session_project, name, folder=str(body["folder"]))
        is_peer = auth.is_host(request.headers.get("Authorization")) and isinstance(body.get("meta"), dict)
        meta = cast(dict[str, Any], body["meta"]) if is_peer else await asyncio.to_thread(session_meta, body)
        return web.json_response(await asyncio.to_thread(shelf.pin, body, meta, new_on_top()))
    except ValueError as e:
        return bad_request(e)


async def put_shelf_file(request: web.Request) -> web.Response:
    try:
        data = await request.read()
        return web.json_response(await asyncio.to_thread(shelf.put_file, request.match_info["id"],
                                                         request.query.get("name", ""), request.query.get("type", ""), data))
    except ValueError as e:
        return bad_request(e)


async def edit_shelf_text(request: web.Request) -> web.Response:
    item_id = request.match_info["id"]
    body = await read_json_obj(request)
    text = str(body.get("text", ""))
    try:
        raw_patch = body.get("file_patch")
        patch = (cast(dict[str, Any], raw_patch)
                 if auth.is_host(request.headers.get("Authorization")) and isinstance(raw_patch, dict) else None)
        return web.json_response(await asyncio.to_thread(shelf.edit_text, item_id, text, patch))
    except ValueError as e:
        return bad_request(e)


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


async def del_shelf(request: web.Request) -> web.Response:
    await asyncio.to_thread(shelf.delete, request.match_info["id"], request.query.get("forever") == "1")
    return web.json_response({"ok": True})


async def restore_shelf(request: web.Request) -> web.Response:
    await asyncio.to_thread(shelf.restore, request.match_info["id"])
    return web.json_response({"ok": True})


async def arrange_shelf(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    await asyncio.to_thread(shelf.arrange, cast(list[dict[str, Any]], body.get("order") or []),
                            cast(list[dict[str, Any]], body.get("folders") or []))
    return web.json_response({"ok": True})


async def agent_shelf(request: web.Request) -> web.Response:
    if not settings.settings().get("shelfagents"):
        return web.Response(status=403, text="The user hasn't let agents read the shelf (Deck: shelf > Agents can read).\n")
    q = request.query
    text = await asyncio.to_thread(shelf.for_agent, q.get("id", ""), q.get("all") == "1")
    return web.Response(text=text, content_type="text/markdown")


async def autoname_shelf(request: web.Request) -> web.Response:
    try:
        return web.json_response({"title": await asyncio.to_thread(shelf.autoname, request.match_info["id"])})
    except ValueError as e:
        return bad_request(e)


async def main_shelf(request: web.Request) -> web.Response:
    try:
        project = str((await read_json_obj(request)).get("project", ""))
        await asyncio.to_thread(shelf.main, request.match_info["id"], project)
    except ValueError as e:
        return bad_request(e)
    return web.json_response({"ok": True})


async def rename_shelf(request: web.Request) -> web.Response:
    title = str((await read_json_obj(request)).get("title", ""))
    await asyncio.to_thread(shelf.rename, request.match_info["id"], title)
    return web.json_response({"ok": True})


async def get_skills(request: web.Request) -> web.Response:
    if request.query.get("all") == "1":
        return web.json_response({"skills": await asyncio.to_thread(skills.slash_skills)})
    return web.json_response(await asyncio.to_thread(skills.listing))


async def get_skill_file(request: web.Request) -> web.Response:
    try:
        path = request.query.get("path", "")
        return web.json_response({"path": path, "text": await asyncio.to_thread(skills.read, path)})
    except (ValueError, OSError) as e:
        return bad_request(e)


async def get_skill_stat(request: web.Request) -> web.Response:
    try:
        return web.json_response(await asyncio.to_thread(skills.stat_of, request.query.get("path", "")))
    except (ValueError, OSError) as e:
        return bad_request(e)


async def put_skill_file(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    try:
        await asyncio.to_thread(skills.write, str(body.get("path", "")), str(body.get("text", "")))
    except (ValueError, OSError) as e:
        return bad_request(e)
    return web.json_response({"ok": True})


async def get_board(_request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(board.load))


async def post_board(request: web.Request) -> web.Response:
    try:
        body = await read_json_obj(request)
        meta = await asyncio.to_thread(session_meta, body)
        return web.json_response(await asyncio.to_thread(board.post, body, meta))
    except ValueError as e:
        return bad_request(e)


async def move_card(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    await asyncio.to_thread(board.move, request.match_info["id"], body)
    return web.json_response({"ok": True})


async def del_card(request: web.Request) -> web.Response:
    await asyncio.to_thread(board.delete, request.match_info["id"], request.query.get("forever") == "1")
    return web.json_response({"ok": True})


async def restore_card(request: web.Request) -> web.Response:
    await asyncio.to_thread(board.restore, request.match_info["id"])
    return web.json_response({"ok": True})


def _code_err(e: Exception) -> web.Response:
    if isinstance(e, FileNotFoundError):
        return web.json_response({"error": str(e)}, status=404)
    if isinstance(e, (PermissionError, IsADirectoryError, NotADirectoryError)):
        return web.json_response({"error": str(e) or "not allowed"}, status=403)
    return bad_request(e)


async def code_list(request: web.Request) -> web.Response:
    q = request.query
    try:
        return web.json_response(await asyncio.to_thread(code.listing, q.get("root", ""), q.get("path", "")))
    except (OSError, ValueError) as e:
        return _code_err(e)


async def code_file(request: web.Request) -> web.Response:
    q = request.query
    try:
        return web.json_response(await asyncio.to_thread(code.read, q.get("root", ""), q.get("path", "")))
    except (OSError, ValueError) as e:
        return _code_err(e)


async def code_stat(request: web.Request) -> web.Response:
    q = request.query
    try:
        return web.json_response(await asyncio.to_thread(code.stat_of, q.get("root", ""), q.get("path", "")))
    except (OSError, ValueError) as e:
        return _code_err(e)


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
        return _code_err(e)
    return web.json_response(out)


async def file_info(request: web.Request) -> web.Response:
    try:
        _, info = await asyncio.to_thread(code.resolve_file, request.query.get("path", ""))
        return web.json_response(info)
    except (OSError, ValueError) as e:
        return _code_err(e)


async def get_local_file(request: web.Request) -> web.StreamResponse:
    try:
        f, info = await asyncio.to_thread(code.resolve_file, request.query.get("path", ""))
    except (OSError, ValueError) as e:
        return _code_err(e)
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


async def reveal_local_file(request: web.Request) -> web.Response:
    try:
        body = await read_json_obj(request)
        out = await asyncio.to_thread(code.reveal_file, str(body.get("path", "")))
        return web.json_response(out)
    except (OSError, ValueError) as e:
        return _code_err(e)


def routes() -> list[web.RouteDef]:
    return [
        web.get("/api/shelf", get_shelf),
        web.get("/api/shelf/agent", agent_shelf),
        web.get("/api/shelf/{id}", get_shelf_item),
        web.post("/api/shelf", put_shelf),
        web.post("/api/shelf/pin", pin_shelf),
        web.post("/api/shelf/link", link_shelf),
        web.get("/api/shelf/{id}/mtime", shelf_mtime),
        web.delete("/api/shelf/{id}", del_shelf),
        web.put("/api/shelf/{id}/file", put_shelf_file),
        web.get("/api/shelf/{id}/file", get_shelf_file),
        web.put("/api/shelf/{id}/text", edit_shelf_text),
        web.post("/api/shelf/{id}/restore", restore_shelf),
        web.post("/api/shelf/{id}/rename", rename_shelf),
        web.post("/api/shelf/{id}/main", main_shelf),
        web.post("/api/shelf/{id}/autoname", autoname_shelf),
        web.post("/api/shelf-arrange", arrange_shelf),
        web.get("/api/skills", get_skills),
        web.get("/api/skills/stat", get_skill_stat),
        web.get("/api/skills/file", get_skill_file),
        web.put("/api/skills/file", put_skill_file),
        web.get("/api/board", get_board),
        web.post("/api/board", post_board),
        web.put("/api/board/{id}", move_card),
        web.delete("/api/board/{id}", del_card),
        web.post("/api/board/{id}/restore", restore_card),
        web.get("/api/code/list", code_list),
        web.get("/api/code/file", code_file),
        web.get("/api/code/stat", code_stat),
        web.put("/api/code/file", code_save),
        web.get("/api/file/info", file_info),
        web.get("/api/file", get_local_file),
        web.post("/api/file/reveal", reveal_local_file),
    ]
