"""Git integration endpoints for the Code view (status, diff, stage, commit, pull, push, PR, checkpoints)."""
from typing import Any, cast

from aiohttp import web

from .. import git
from . import Fields, json_route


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


def routes() -> list[web.RouteDef]:
    return [
        json_route("GET", "/api/git/status", lambda b: git.repo_info(_root(b))),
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
