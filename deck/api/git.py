"""Git integration endpoints for the Code view (status, diff, stage, commit, pull, push, PR, checkpoints)."""
import asyncio
from typing import Any, cast

from aiohttp import web

from .. import git
from . import bad_request, read_json_obj


def _git_err(e: Exception) -> web.Response:
    if isinstance(e, FileNotFoundError):
        return web.json_response({"error": str(e)}, status=404)
    if isinstance(e, PermissionError):
        return web.json_response({"error": str(e) or "not allowed"}, status=403)
    return bad_request(e)


def _paths_arg(b: dict[str, Any]) -> list[str] | None:
    paths = b.get("paths")
    if isinstance(paths, str):
        return [paths]
    return [str(p) for p in cast(list[Any], paths)] if isinstance(paths, list) else None


async def git_status(request: web.Request) -> web.Response:
    try:
        return web.json_response(await asyncio.to_thread(git.repo_info, request.query.get("root", "")))
    except (OSError, TypeError, ValueError, RuntimeError) as e:
        return _git_err(e)


async def git_diff(request: web.Request) -> web.Response:
    q = request.query
    try:
        out = await asyncio.to_thread(git.file_diff, q.get("root", ""), q.get("path", ""),
                                      staged=q.get("staged") in ("1", "true"))
        return web.json_response(out)
    except (OSError, TypeError, ValueError, RuntimeError) as e:
        return _git_err(e)


async def git_stage(request: web.Request) -> web.Response:
    b = await read_json_obj(request)
    try:
        out = await asyncio.to_thread(git.stage, str(b.get("root", "")), _paths_arg(b), all_=bool(b.get("all")))
        return web.json_response(out)
    except (OSError, TypeError, ValueError, RuntimeError) as e:
        return _git_err(e)


async def git_unstage(request: web.Request) -> web.Response:
    b = await read_json_obj(request)
    try:
        out = await asyncio.to_thread(git.unstage, str(b.get("root", "")), _paths_arg(b), all_=bool(b.get("all")))
        return web.json_response(out)
    except (OSError, TypeError, ValueError, RuntimeError) as e:
        return _git_err(e)


async def git_discard(request: web.Request) -> web.Response:
    b = await read_json_obj(request)
    try:
        out = await asyncio.to_thread(git.discard, str(b.get("root", "")), _paths_arg(b) or [])
        return web.json_response(out)
    except (OSError, TypeError, ValueError, RuntimeError) as e:
        return _git_err(e)


async def git_commit(request: web.Request) -> web.Response:
    b = await read_json_obj(request)
    try:
        out = await asyncio.to_thread(git.commit, str(b.get("root", "")), str(b.get("message", "")),
                                      stage_all=bool(b.get("stage_all")))
        return web.json_response(out)
    except (OSError, TypeError, ValueError, RuntimeError) as e:
        return _git_err(e)


async def git_pull(request: web.Request) -> web.Response:
    b = await read_json_obj(request)
    try:
        return web.json_response(await asyncio.to_thread(git.pull, str(b.get("root", ""))))
    except (OSError, TypeError, ValueError, RuntimeError) as e:
        return _git_err(e)


async def git_push(request: web.Request) -> web.Response:
    b = await read_json_obj(request)
    try:
        out = await asyncio.to_thread(git.push, str(b.get("root", "")),
                                      set_upstream=bool(b.get("set_upstream")),
                                      confirm_public=bool(b.get("confirm_public")))
        return web.json_response(out)
    except (OSError, TypeError, ValueError, RuntimeError) as e:
        return _git_err(e)


async def git_pr(request: web.Request) -> web.Response:
    b = await read_json_obj(request)
    try:
        out = await asyncio.to_thread(git.create_pr, str(b.get("root", "")), str(b.get("title", "")),
                                      str(b.get("body", "")), base=str(b.get("base", "")), draft=bool(b.get("draft")))
        return web.json_response(out)
    except (OSError, TypeError, ValueError, RuntimeError) as e:
        return _git_err(e)


async def git_checkpoints(request: web.Request) -> web.Response:
    q = request.query
    try:
        items = await asyncio.to_thread(git.list_checkpoints, q.get("root", ""), q.get("session", ""))
        return web.json_response({"checkpoints": items})
    except (OSError, TypeError, ValueError, RuntimeError) as e:
        return _git_err(e)


async def git_create_checkpoint(request: web.Request) -> web.Response:
    b = await read_json_obj(request)
    try:
        turn = b.get("turn")
        out = await asyncio.to_thread(git.create_checkpoint, str(b.get("root", "")), str(b.get("session", "manual")),
                                      None if turn is None else int(turn), label=str(b.get("label", "")))
        return bad_request("not a Git repository") if out is None else web.json_response(out)
    except (OSError, TypeError, ValueError, RuntimeError) as e:
        return _git_err(e)


async def git_restore_checkpoint(request: web.Request) -> web.Response:
    b = await read_json_obj(request)
    try:
        out = await asyncio.to_thread(git.restore_checkpoint, str(b.get("root", "")), str(b.get("ref", "")),
                                      paths=_paths_arg(b))
        return web.json_response(out)
    except (OSError, TypeError, ValueError, RuntimeError) as e:
        return _git_err(e)


def routes() -> list[web.RouteDef]:
    return [
        web.get("/api/git/status", git_status),
        web.get("/api/git/diff", git_diff),
        web.post("/api/git/stage", git_stage),
        web.post("/api/git/unstage", git_unstage),
        web.post("/api/git/discard", git_discard),
        web.post("/api/git/commit", git_commit),
        web.post("/api/git/pull", git_pull),
        web.post("/api/git/push", git_push),
        web.post("/api/git/pr", git_pr),
        web.get("/api/git/checkpoints", git_checkpoints),
        web.post("/api/git/checkpoints", git_create_checkpoint),
        web.post("/api/git/checkpoints/restore", git_restore_checkpoint),
    ]
