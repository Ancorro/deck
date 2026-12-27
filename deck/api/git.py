import asyncio
from typing import Any, cast

from aiohttp import web

from ..features import git, git_workspace
from . import Fields, bad_request, host_only, json_route, read_json_obj


def _paths(b: Fields) -> list[str] | None:
    paths = b.get("paths")
    if isinstance(paths, str):
        return [paths]
    return [str(p) for p in cast(list[Any], paths)] if isinstance(paths, list) else None


def _root(b: Fields) -> str:
    return str(b.get("root", ""))


def _checkpoint(b: Fields) -> dict[str, Any]:
    turn = b.get("turn")
    if not isinstance(turn, int | float | str | None):
        raise ValueError("turn must be a number")
    out = git.create_checkpoint(_root(b), str(b.get("session", "manual")), None if turn is None else int(turn),
                                label=str(b.get("label", "")))
    if out is None:
        raise ValueError("not a Git repository")
    return out


async def send_workspace(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    try:
        res = await git_workspace.send_workspace(
            str(body.get("root") or ""),
            str(body.get("target_host") or ""),
            branch=str(body.get("branch") or ""),
            worktree=body.get("worktree", True) is not False,
            include_uncommitted=bool(body.get("include_uncommitted")),
            session_hint=str(body.get("session_hint") or ""),
        )
        return web.json_response(res)
    except (OSError, ValueError, RuntimeError) as e:
        return bad_request(e)


async def receive_workspace(request: web.Request) -> web.Response:
    host_only(request)
    header = request.headers.get("X-Deck-Workspace-Meta", "")
    try:
        meta = git_workspace.decode_workspace_meta(header)
        bundle_bytes = await request.read()
        if len(bundle_bytes) > git_workspace.MAX_BUNDLE_BYTES:
            raise ValueError("workspace bundle exceeds 24 MB")
        res = await asyncio.to_thread(
            git_workspace.prepare_workspace,
            repo=str(meta.get("repo") or ""),
            branch=str(meta.get("branch") or ""),
            worktree=meta.get("worktree", True) is not False,
            session_hint=str(meta.get("session_hint") or ""),
            bundle_bytes=bundle_bytes,
            bundle_ref=str(meta.get("ref") or ""),
            bundle_name=str(meta.get("repo_name") or ""),
            bundle_head=str(meta.get("head") or ""),
        )
        return web.json_response(res)
    except (OSError, ValueError, RuntimeError) as e:
        return bad_request(e)


def routes() -> list[web.RouteDef]:
    return [
        json_route("GET", "/api/git/status", lambda b: git.repo_info(_root(b))),
        json_route("GET", "/api/git/repos",
                   lambda b: git_workspace.list_repos(include_github=b.get("github") in ("1", "true"))),
        json_route("GET", "/api/git/branches",
                   lambda b: git_workspace.list_branches(repo=str(b.get("repo") or ""), root=_root(b))),
        json_route("POST", "/api/git/workspace", lambda b: git_workspace.prepare_workspace(
            repo=str(b.get("repo") or ""), branch=str(b.get("branch") or ""),
            worktree=b.get("worktree", True) is not False, session_hint=str(b.get("session_hint") or ""))),
        web.post("/api/git/workspace/send", send_workspace),
        web.post("/api/git/workspace/receive", receive_workspace),
        json_route("GET", "/api/git/diff", lambda b: git.file_diff(_root(b), str(b.get("path", "")),
                                                                    staged=b.get("staged") in ("1", "true"))),
        json_route("POST", "/api/git/stage", lambda b: git.stage(_root(b), _paths(b), all_=bool(b.get("all")))),
        json_route("POST", "/api/git/unstage", lambda b: git.unstage(_root(b), _paths(b), all_=bool(b.get("all")))),
        json_route("POST", "/api/git/discard", lambda b: git.discard(_root(b), _paths(b) or [])),
        json_route("POST", "/api/git/commit", lambda b: git.commit(_root(b), str(b.get("message", "")),
                                                                   stage_all=bool(b.get("stage_all")))),
        json_route("POST", "/api/git/pull", lambda b: git.pull(_root(b))),
        json_route("POST", "/api/git/push", lambda b: git.push(_root(b), set_upstream=bool(b.get("set_upstream")),
                                                               confirm_public=bool(b.get("confirm_public")))),
        json_route("POST", "/api/git/pr", lambda b: git.create_pr(_root(b), str(b.get("title", "")), str(b.get("body", "")),
                                                                  base=str(b.get("base", "")), draft=bool(b.get("draft")))),
        json_route("GET", "/api/git/checkpoints",
                   lambda b: {"checkpoints": git.list_checkpoints(_root(b), str(b.get("session", "")))}),
        json_route("POST", "/api/git/checkpoints", _checkpoint),
        json_route("POST", "/api/git/checkpoints/restore",
                   lambda b: git.restore_checkpoint(_root(b), str(b.get("ref", "")), paths=_paths(b))),
    ]
