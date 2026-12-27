"""Start, open, warm, call and stop plugins."""
from __future__ import annotations

import asyncio
import contextlib
import os
import re
import time
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from ..core import config
from . import plugin_cache, plugin_process, plugins


def _idle_timeout() -> float:
    raw = os.environ.get("DECK_PLUGIN_IDLE_TIMEOUT", "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return 1800.0


IDLE_TIMEOUT = _idle_timeout()
ALLOWED_RPC_METHODS = frozenset({
    "tools/list", "tools/call", "resources/list", "resources/templates/list", "resources/read",
    "prompts/list", "prompts/get", "ping",
})
_STARTING_PROCS: dict[tuple[str, str], plugin_process.McpProcess] = {}
_LOCKS: dict[tuple[str, str], asyncio.Lock] = {}
_OPEN_INFLIGHT: dict[tuple[str, str, str, str], asyncio.Task[dict[str, Any]]] = {}
_WARMING: set[tuple[str, str]] = set()
_BG_TASKS: set[asyncio.Task[Any]] = set()
_BG_BY_PLUGIN: dict[str, set[asyncio.Task[Any]]] = {}
_PLUGIN_GEN: dict[str, int] = {}
_stopping_all = False


def _gen(pid: str) -> int:
    return _PLUGIN_GEN.get(pid, 0)


def _bump_gen(pid: str) -> int:
    nxt = _PLUGIN_GEN.get(pid, 0) + 1
    _PLUGIN_GEN[pid] = nxt
    return nxt


def _can_commit(pid: str, expected_gen: int) -> bool:
    if _stopping_all or _gen(pid) != expected_gen:
        return False
    latest = plugins.get_plugin(pid)
    return bool(latest and latest["enabled"])


def _valid_web_app_url(value: Any) -> str:
    if not isinstance(value, str) or not re.match(r"https?://[^/\s]", value):
        return ""
    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    return value if parsed.scheme in ("http", "https") and parsed.hostname else ""


def _track_bg(coro: Any, pid: str | None = None) -> asyncio.Task[Any]:
    task = asyncio.get_running_loop().create_task(coro)
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)
    if pid is not None:
        bucket = _BG_BY_PLUGIN.setdefault(pid, set())
        bucket.add(task)

        def _drop(t: asyncio.Task[Any], key: str = pid) -> None:
            cur = _BG_BY_PLUGIN.get(key)
            if cur is not None:
                cur.discard(t)
                if not cur:
                    _BG_BY_PLUGIN.pop(key, None)

        task.add_done_callback(_drop)
    return task


def _resolve_server(pid: str, server_name: str | None = None) -> tuple[dict[str, Any], str, dict[str, Any]]:
    p = plugins.get_plugin(pid)
    if not p:
        raise ValueError(f"plugin not found: {pid}")
    if not p["enabled"]:
        raise ValueError(f"plugin is disabled: {pid}")
    servers = cast(dict[str, dict[str, Any]], p.get("_servers") or {})
    if not servers:
        raise ValueError(f"plugin has no MCP servers: {pid}")
    sname = server_name or next(iter(servers))
    if sname not in servers:
        raise ValueError(f"MCP server not found: {sname}")
    return p, sname, servers[sname]


def _lock_for(key: tuple[str, str]) -> asyncio.Lock:
    return _LOCKS.setdefault(key, asyncio.Lock())


async def ensure_server(pid: str, server_name: str | None = None,
                        *, expected_gen: int | None = None) -> tuple[plugin_process.McpProcess, dict[str, Any]]:
    p, sname, spec = _resolve_server(pid, server_name)
    key = (pid, sname)
    gen = _gen(pid) if expected_gen is None else expected_gen
    async with _lock_for(key):
        proc = plugin_process.RUNNING.get(key)
        if proc and proc.alive:
            if not _can_commit(pid, gen):
                raise ValueError(f"plugin stopped or disabled: {pid}")
            proc.last_used = time.monotonic()
            return proc, p
        if not _can_commit(pid, gen):
            raise ValueError(f"plugin stopped or disabled: {pid}")
        proc = plugin_process.McpProcess(pid, sname, Path(str(p["_dir"])), spec)
        _STARTING_PROCS[key] = proc
        try:
            await proc.start()
        except BaseException:
            with contextlib.suppress(Exception):
                await proc.stop()
            raise
        finally:
            if _STARTING_PROCS.get(key) is proc:
                _STARTING_PROCS.pop(key, None)
        if not _can_commit(pid, gen):
            await proc.stop()
            raise ValueError(f"plugin stopped or disabled: {pid}")
        plugins.invalidate_cache()
        plugin_process.RUNNING[key] = proc
        return proc, plugins.get_plugin(pid) or p


def _tool_ui_uri(tool: dict[str, Any]) -> str:
    meta = tool.get("_meta")
    if not isinstance(meta, dict):
        return ""
    md = cast(dict[str, Any], meta)
    ui = md.get("ui")
    if isinstance(ui, dict) and isinstance(cast(dict[str, Any], ui).get("resourceUri"), str):
        return str(cast(dict[str, Any], ui)["resourceUri"])
    return str(md["ui/resourceUri"]) if isinstance(md.get("ui/resourceUri"), str) else ""


def _pick_entrypoint(proc: plugin_process.McpProcess, tool_name: str | None = None) -> tuple[dict[str, Any] | None, str]:
    ui_tools = [(t, u) for t in proc.tools if (u := _tool_ui_uri(t)).startswith("ui://")]
    if tool_name and (found := next(((t, u) for t, u in ui_tools if t.get("name") == tool_name), None)):
        return found
    for t, u in ui_tools:
        meta = cast(dict[str, Any], t.get("_meta") or {})
        ag = meta.get("com.google.antigravity/ui")
        if isinstance(ag, dict) and cast(dict[str, Any], ag).get("entrypoints"):
            return t, u
    if ui_tools:
        return ui_tools[0]
    for r in proc.resources:
        if (uri := str(r.get("uri") or "")).startswith("ui://"):
            return None, uri
    return None, ""


def _web_app(tool_result: Any) -> str:
    """The web address a plugin's open tool asks Deck to show instead of its `ui://` page."""
    meta = cast(dict[str, Any], tool_result).get("_meta") if isinstance(tool_result, dict) else None
    app = cast(dict[str, Any], meta).get("deck/web-app") if isinstance(meta, dict) else None
    url = cast(dict[str, Any], app).get("url") if isinstance(app, dict) else None
    return _valid_web_app_url(url)


async def read_ui_html(pid: str, server_name: str | None = None, uri: str | None = None,
                       *, fresh: bool = False, is_default: bool = False,
                       expected_gen: int | None = None) -> tuple[str, str, str, str]:
    p, sname, spec = _resolve_server(pid, server_name)
    pdir = Path(str(p["_dir"]))
    default_slot = is_default or uri is None
    if not fresh and (cached := plugin_cache.get_ui(pid, sname, pdir, spec, uri)) is not None:
        return cached
    gen = _gen(pid) if expected_gen is None else expected_gen
    proc, _ = await ensure_server(pid, sname, expected_gen=gen)
    if not uri:
        _, uri = _pick_entrypoint(proc)
    if not uri:
        raise ValueError(f"plugin has no UI resource: {pid}")
    res = cast(dict[str, Any] | None, await proc.request("resources/read", {"uri": uri}, timeout=30.0))
    for item in cast(list[Any], res.get("contents") or []) if isinstance(res, dict) else []:
        if isinstance(item, dict) and isinstance(cast(dict[str, Any], item).get("text"), str):
            html_text = str(cast(dict[str, Any], item)["text"])
            if _can_commit(pid, gen):
                etag = plugin_cache.save_ui(pid, proc.server_name, pdir, spec, uri, html_text, is_default=default_slot)
            else:
                etag = plugin_cache.make_etag(html_text)
            return html_text, proc.server_name, uri, etag
    raise plugin_process.McpError(f"empty UI resource for {uri}")


async def _bg_ensure_server(pid: str, sname: str, expected_gen: int) -> None:
    try:
        await ensure_server(pid, sname, expected_gen=expected_gen)
    except (plugin_process.McpError, OSError, ValueError, TimeoutError):
        pass


async def _live_open_plugin_ui(pid: str, sname: str, tool_name: str | None,
                               arguments: dict[str, Any] | None, *, fresh: bool) -> dict[str, Any]:
    gen = _gen(pid)
    proc, p = await ensure_server(pid, sname, expected_gen=gen)
    tool, uri = _pick_entrypoint(proc, tool_name)
    if not uri:
        raise ValueError(f"plugin has no UI resource: {pid}")
    called_tool = tool.get("name") if tool else None
    pdir = Path(str(p["_dir"]))
    servers = cast(dict[str, dict[str, Any]], p.get("_servers") or {})
    spec = servers.get(proc.server_name) or servers.get(sname) or {}
    cached_ui = None if fresh else plugin_cache.get_ui(pid, proc.server_name, pdir, spec, uri)

    async def _call_tool() -> Any:
        if not tool:
            return None
        return await proc.request("tools/call", {"name": called_tool, "arguments": arguments or {}},
                                  timeout=plugin_process.RPC_TIMEOUT)

    async def _ensure_ui_etag() -> str:
        if cached_ui is not None:
            return cached_ui[3]
        if not _can_commit(pid, gen):
            return ""
        try:
            _, _, _, etag = await read_ui_html(
                pid, proc.server_name, uri, fresh=fresh, is_default=(tool_name is None), expected_gen=gen,
            )
            return etag
        except (plugin_process.McpError, OSError, ValueError):
            return ""

    tool_result, html_etag = await asyncio.gather(_call_tool(), _ensure_ui_etag())
    web_app = _web_app(tool_result)
    tools_meta = [{"name": t.get("name"), "title": t.get("title"), "description": t.get("description")} for t in proc.tools]
    if not arguments and _can_commit(pid, gen):
        plugin_cache.save_open(pid, proc.server_name, tool_name, {
            "server": proc.server_name, "tool": called_tool, "resourceUri": uri,
            "toolResult": tool_result, "webApp": web_app, "tools": tools_meta,
            "htmlEtag": html_etag, "cachedAt": time.time(),
        })
    return {
        "plugin": plugins.public_info(p), "server": proc.server_name, "tool": called_tool, "resourceUri": uri,
        "toolResult": tool_result, "webApp": web_app, "tools": tools_meta,
        "htmlEtag": html_etag, "cached": False, "stale": False,
    }


async def open_plugin_ui(pid: str, server_name: str | None = None, tool_name: str | None = None,
                         arguments: dict[str, Any] | None = None, *, fresh: bool = False,
                         fast: bool = False) -> dict[str, Any]:
    p, sname, _ = _resolve_server(pid, server_name)
    if fast and not fresh and not arguments:
        cached = plugin_cache.get_open(pid, sname, tool_name)
        if cached is not None:
            running = bool((pr := plugin_process.RUNNING.get((pid, sname))) and pr.alive)
            if not running:
                _track_bg(_bg_ensure_server(pid, sname, _gen(pid)), pid=pid)
            cached_at = plugin_cache.finite_timestamp(cached.get("cachedAt"))
            etag = cached.get("htmlEtag")
            return {
                "plugin": plugins.public_info(p),
                "server": cached.get("server") or sname,
                "tool": cached.get("tool"),
                "resourceUri": str(cached.get("resourceUri") or ""),
                "toolResult": cached.get("toolResult"),
                "webApp": _valid_web_app_url(cached.get("webApp")),
                "tools": cached.get("tools") or [],
                "htmlEtag": etag if isinstance(etag, str) else "",
                "cached": True,
                "stale": (not running) or cached_at is None or (time.time() - cached_at) > plugin_cache.OPEN_STALE_SECONDS,
            }
    if fresh or arguments:
        task = _track_bg(_live_open_plugin_ui(pid, sname, tool_name, arguments, fresh=fresh), pid=pid)
        return dict(await task)
    ikey = (str(config.DATA), pid, sname, tool_name or "")
    task = _OPEN_INFLIGHT.get(ikey)
    if task is None or task.done():
        task = asyncio.get_running_loop().create_task(_live_open_plugin_ui(pid, sname, tool_name, None, fresh=False))
        _OPEN_INFLIGHT[ikey] = task
        task.add_done_callback(lambda t, k=ikey: _OPEN_INFLIGHT.pop(k, None) if _OPEN_INFLIGHT.get(k) is t else None)
    return dict(await asyncio.shield(task))


def warm_targets(pids: list[str] | None = None) -> list[str]:
    want = set(pids) if pids is not None else None
    out: list[str] = []
    for p in plugins.discover():
        pid = str(p["id"])
        if want is not None and pid not in want:
            continue
        if p.get("builtin") or not p.get("enabled") or not p.get("hasUi") or not p.get("_servers"):
            continue
        out.append(pid)
    return out


async def warm_plugins(pids: list[str] | None = None) -> list[str]:
    targets = warm_targets(pids)
    sem = asyncio.Semaphore(2)
    warmed: list[str] = []

    async def _one(pid: str, expected_gen: int) -> None:
        wk = (str(config.DATA), pid)
        if wk in _WARMING:
            return
        _WARMING.add(wk)
        try:
            async with sem:
                if not _can_commit(pid, expected_gen):
                    return
                proc, _ = await ensure_server(pid, expected_gen=expected_gen)
                if not _can_commit(pid, expected_gen):
                    return
                await read_ui_html(pid, proc.server_name, expected_gen=expected_gen)
                warmed.append(pid)
        except (plugin_process.McpError, OSError, ValueError, TimeoutError):
            pass
        finally:
            _WARMING.discard(wk)

    tasks = [_track_bg(_one(pid, _gen(pid)), pid=pid) for pid in targets]
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    return warmed


async def rpc_call(pid: str, method: str, params: dict[str, Any] | None = None,
                   server_name: str | None = None) -> Any:
    if method not in ALLOWED_RPC_METHODS:
        raise ValueError(f"disallowed MCP method: {method}")
    proc, _ = await ensure_server(pid, server_name)
    return await proc.request(method, params if params is not None else {}, timeout=plugin_process.RPC_TIMEOUT)


async def _cancel_tasks(tasks: list[asyncio.Task[Any]]) -> None:
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _stop_starting(pid: str | None = None) -> int:
    skeys = [k for k in list(_STARTING_PROCS) if pid is None or k[0] == pid]
    stopped = 0
    for k in skeys:
        if sp := _STARTING_PROCS.pop(k, None):
            with contextlib.suppress(Exception):
                await sp.stop()
            stopped += 1
    return stopped


async def stop_plugin(pid: str, *, clear_cache: bool = False) -> int:
    if not plugins.VALID_ID.fullmatch(pid):
        return 0
    _bump_gen(pid)
    plugin_cache.clear(pid, clear_open=clear_cache)
    inflight = [_OPEN_INFLIGHT.pop(k) for k in [k for k in list(_OPEN_INFLIGHT) if k[1] == pid]]
    bg = list(_BG_BY_PLUGIN.pop(pid, set()))
    await _cancel_tasks([*inflight, *bg])
    stopped = await _stop_starting(pid)
    keys = [k for k in (set(plugin_process.RUNNING) | set(_STARTING_PROCS) | set(_LOCKS)) if k[0] == pid]
    for k in keys:
        async with _lock_for(k):
            if sp := _STARTING_PROCS.pop(k, None):
                await sp.stop()
                stopped += 1
            if proc := plugin_process.RUNNING.pop(k, None):
                await proc.stop()
                stopped += 1
    return stopped


async def stop_all() -> None:
    global _stopping_all
    _stopping_all = True
    try:
        pids = (
            {k[0] for k in set(plugin_process.RUNNING) | set(_STARTING_PROCS) | set(_LOCKS)}
            | {k[1] for k in _OPEN_INFLIGHT}
            | set(_BG_BY_PLUGIN)
        )
        for pid in pids:
            _bump_gen(pid)
        inflight = [_OPEN_INFLIGHT.pop(k) for k in list(_OPEN_INFLIGHT)]
        _BG_BY_PLUGIN.clear()
        bg = list(_BG_TASKS)
        await _cancel_tasks([*bg, *inflight])
        await _stop_starting()
        keys = list(set(plugin_process.RUNNING) | set(_STARTING_PROCS) | set(_LOCKS))
        for k in keys:
            async with _lock_for(k):
                if sp := _STARTING_PROCS.pop(k, None):
                    await sp.stop()
                if proc := plugin_process.RUNNING.pop(k, None):
                    await proc.stop()
    finally:
        _stopping_all = False


async def idle_loop(_app: Any) -> None:
    while True:
        await asyncio.sleep(60)
        now = time.monotonic()
        stale = [k for k, p in list(plugin_process.RUNNING.items()) if not p.alive or (now - p.last_used) > IDLE_TIMEOUT]
        for k in stale:
            async with _lock_for(k):
                proc = plugin_process.RUNNING.get(k)
                if proc and (not proc.alive or (time.monotonic() - proc.last_used) > IDLE_TIMEOUT):
                    plugin_process.RUNNING.pop(k, None)
                    await proc.stop()
