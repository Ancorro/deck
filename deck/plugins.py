"""Antigravity-compatible plugin discovery and MCP (Model Context Protocol) Apps stdio host."""
from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import re
import time
from pathlib import Path
from typing import Any, cast

from . import config, settings, skills, store

MANIFEST_CANDIDATES = (
    "plugin.json", ".antigravity-plugin/plugin.json", ".gemini-plugin/plugin.json", ".claude-plugin/plugin.json",
)
IDLE_TIMEOUT = 600.0  # stop idle MCP plugin servers after 10 minutes
RPC_TIMEOUT = 90.0
STREAM_LIMIT = 16 * 1024 * 1024  # 16 MiB line limit for large HTML/JSON payloads
VALID_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
ALLOWED_RPC_METHODS = frozenset({
    "tools/list", "tools/call", "resources/list", "resources/templates/list", "resources/read",
    "prompts/list", "prompts/get", "ping",
})


def plugin_roots() -> list[Path]:
    """Return ordered plugin discovery roots (first match wins on directory-name collision)."""
    raw = os.environ.get("DECK_PLUGINS", "").strip() or config.PLUGINS_ENV
    parts = ([Path(os.path.expanduser(p.strip())) for p in raw.split(os.pathsep) if p.strip()]
             if raw else [config.DATA / "plugins", config.HOME / ".gemini" / "config" / "plugins"])
    seen: set[str] = set()
    out: list[Path] = []
    for p in parts:
        key = os.path.normcase(os.path.normpath(str(p)))
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _read_dict(path: Path) -> dict[str, Any] | None:
    data = store.read_json(path, None)
    return cast(dict[str, Any], data) if isinstance(data, dict) else None


def _find_manifest(pdir: Path) -> Path | None:
    return next((cand for rel in MANIFEST_CANDIDATES if (cand := pdir / rel).is_file()), None)


def _discover_md(pdir: Path, sub: str) -> list[str]:
    d = pdir / sub
    if not d.is_dir():
        return []
    try:
        return sorted(f.name for f in d.iterdir() if f.is_file() and f.suffix.lower() == ".md")
    except OSError:
        return []


def _parse_mcp_servers(pdir: Path) -> dict[str, dict[str, Any]]:
    cfg = _read_dict(pdir / "mcp_config.json")
    raw = cfg.get("mcpServers") if cfg else None
    if not isinstance(raw, dict):
        return {}
    return {name: cast(dict[str, Any], spec) for name, spec in cast(dict[Any, Any], raw).items()
            if isinstance(name, str) and isinstance(spec, dict) and cast(dict[str, Any], spec).get("command")}


def _looks_like_ui_plugin(pdir: Path, servers: dict[str, dict[str, Any]]) -> bool:
    if not servers:
        return False
    if (pdir / "ui" / "dist" / "app.html").is_file() or (pdir / "ui" / "app.html").is_file():
        return True
    return any("app.html" in str(arg) or "--html" in str(arg)
               for spec in servers.values() for arg in cast(list[Any], spec.get("args") or ()))


def _expand_vars(value: str, pdir: Path, data_dir: Path) -> str:
    return value.replace("${PLUGIN_ROOT}", str(pdir)).replace("${PLUGIN_DATA}", str(data_dir))


def _builtin_shelf(prefs_map: dict[str, Any]) -> dict[str, Any]:
    override = prefs_map.get("shelf")
    enabled = bool(cast(dict[str, Any], override)["enabled"]) if isinstance(override, dict) and "enabled" in override else True
    return {
        "id": "shelf", "name": "shelf", "displayName": "Review", "version": "",
        "description": "Document reader (Review) with saved turns, files, pinned links, and skill files (Shelf).",
        "author": "Deck", "homepage": "", "enabled": enabled, "builtin": True, "hasLogo": False, "hasMcp": False,
        "hasUi": True, "servers": [], "skills": [], "rules": [], "agents": [], "hasHooks": False,
        "suggestedPrompts": [], "running": False, "_dir": "", "_logo": "", "_servers": {},
    }


def _load_plugin_dir(pdir: Path, prefs_map: dict[str, Any]) -> dict[str, Any] | None:
    mpath = _find_manifest(pdir)
    manifest = _read_dict(mpath) if mpath else None
    if manifest is None:
        return None
    pid = pdir.name
    servers = _parse_mcp_servers(pdir)
    override = prefs_map.get(pid)
    enabled = (bool(cast(dict[str, Any], override)["enabled"])
               if isinstance(override, dict) and "enabled" in override else not bool(manifest.get("disabled", False)))
    logo_rel = manifest.get("logo") if isinstance(manifest.get("logo"), str) else ""
    logo_path = store.under_root(pdir, logo_rel) if logo_rel else None
    if logo_path and not logo_path.is_file():
        logo_path = None
    raw_author = manifest.get("author")
    author = (str(cast(dict[str, Any], raw_author).get("name") or "") if isinstance(raw_author, dict)
              else (raw_author if isinstance(raw_author, str) else ""))
    prompts = cast(list[Any], manifest.get("suggestedPrompts")) if isinstance(manifest.get("suggestedPrompts"), list) else []
    return {
        "id": pid, "name": str(manifest.get("name") or pid),
        "displayName": str(manifest.get("displayName") or manifest.get("name") or pid),
        "version": str(manifest.get("version") or ""), "description": str(manifest.get("description") or ""),
        "author": author, "homepage": str(manifest.get("homepage") or ""), "enabled": enabled,
        "hasLogo": logo_path is not None, "hasMcp": bool(servers), "hasUi": _looks_like_ui_plugin(pdir, servers),
        "servers": list(servers.keys()), "skills": [n for n, _ in skills.plugin_skill_dirs(pdir)],
        "rules": _discover_md(pdir, "rules"), "agents": _discover_md(pdir, "agents"),
        "hasHooks": (pdir / "hooks.json").is_file(),
        "suggestedPrompts": [str(x) for x in prompts[:6] if isinstance(x, str) and x.strip()],
        "running": any(k[0] == pid and p.alive for k, p in _PROCS.items()),
        "_dir": str(pdir), "_logo": str(logo_path) if logo_path else "", "_servers": servers,
    }


def discover(roots: list[Path] | None = None) -> list[dict[str, Any]]:
    """Discover all plugins across roots, applying settings['plugins'] enabled overrides."""
    raw_prefs = settings.settings().get("plugins")
    prefs_map: dict[str, Any] = cast(dict[str, Any], raw_prefs) if isinstance(raw_prefs, dict) else {}
    seen: set[str] = {"shelf"}
    plugins: list[dict[str, Any]] = [_builtin_shelf(prefs_map)]
    for root in (roots if roots is not None else plugin_roots()):
        if not root.is_dir():
            continue
        try:
            children = sorted(root.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for pdir in children:
            if not pdir.is_dir() or pdir.name.startswith(".") or not VALID_ID.fullmatch(pdir.name) or pdir.name in seen:
                continue
            if (info := _load_plugin_dir(pdir, prefs_map)) is not None:
                seen.add(pdir.name)
                plugins.append(info)
    return plugins


def public_info(p: dict[str, Any]) -> dict[str, Any]:
    """Strip internal filesystem paths before returning plugin metadata to the client."""
    return {k: v for k, v in p.items() if not k.startswith("_")}


def get_plugin(pid: str, roots: list[Path] | None = None) -> dict[str, Any] | None:
    if not VALID_ID.fullmatch(pid):
        return None
    return next((p for p in discover(roots) if p["id"] == pid), None)


def logo_file(pid: str, roots: list[Path] | None = None) -> tuple[Path, str] | None:
    p = get_plugin(pid, roots)
    if not p or not p.get("_logo"):
        return None
    path = Path(str(p["_logo"]))
    if not path.is_file():
        return None
    return path, mimetypes.guess_type(path.name)[0] or "application/octet-stream"


# ---- MCP stdio client pool ----

class McpError(RuntimeError):
    """Error returned by a plugin MCP server or stdio transport."""

    def __init__(self, message: str, code: int = -32000) -> None:
        super().__init__(message)
        self.code = code


def _parse_rpc_error(err: Any) -> McpError:
    if not isinstance(err, dict):
        return McpError(str(err))
    ed = cast(dict[str, Any], err)
    raw_code = ed.get("code", -32000)
    try:
        code = int(raw_code) if raw_code is not None else -32000
    except (TypeError, ValueError):
        code = -32000
    return McpError(str(ed.get("message") or ed), code)


class McpProcess:
    """One running stdio MCP server subprocess with JSON-RPC 2.0 request/response framing."""

    def __init__(self, plugin_id: str, server_name: str, pdir: Path, spec: dict[str, Any]) -> None:
        self.plugin_id, self.server_name, self.pdir, self.spec = plugin_id, server_name, pdir, spec
        self.proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._next_id = 0
        self._write_lock = asyncio.Lock()
        self.last_used = time.monotonic()
        self.tools: list[dict[str, Any]] = []
        self.resources: list[dict[str, Any]] = []
        self.stderr_tail: list[str] = []

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def start(self) -> None:
        if self.alive:
            return
        data_dir = self.pdir / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        cmd = _expand_vars(str(self.spec["command"]), self.pdir, data_dir)
        args = [_expand_vars(str(a), self.pdir, data_dir) for a in cast(list[Any], self.spec.get("args") or ())]
        env = {**os.environ, "PLUGIN_ROOT": str(self.pdir), "PLUGIN_DATA": str(data_dir)}
        env.setdefault("PYTHONUNBUFFERED", "1")
        env.setdefault("PYTHONUTF8", "1")
        for k, v in cast(dict[Any, Any], self.spec.get("env") or {}).items():
            if isinstance(k, str) and v is not None:
                env[k] = _expand_vars(str(v), self.pdir, data_dir)
        cwd = _expand_vars(str(self.spec.get("cwd") or self.pdir), self.pdir, data_dir)
        self.proc = await asyncio.create_subprocess_exec(
            cmd, *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            cwd=cwd, env=env, limit=STREAM_LIMIT, **config.OWN_CONSOLE,
        )
        self.last_used = time.monotonic()
        self._reader_task = asyncio.create_task(self._read_loop())
        self._stderr_task = asyncio.create_task(self._stderr_loop())
        try:
            await self.request("initialize", {
                "protocolVersion": "2025-03-26",
                "capabilities": {"extensions": {"io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}}},
                "clientInfo": {"name": "deck", "version": "1.0"},
            }, timeout=30.0)
            await self._notify("notifications/initialized", {})
            await self.inspect()
        except (McpError, OSError, TimeoutError):
            await self.stop()
            raise

    async def _stderr_loop(self) -> None:
        assert self.proc and self.proc.stderr
        try:
            while line := await self.proc.stderr.readline():
                if text := line.decode("utf-8", errors="replace").rstrip():
                    self.stderr_tail = [*self.stderr_tail[-39:], text]
        except asyncio.CancelledError:
            return

    def _dispatch_reply(self, line: str) -> None:
        try:
            msg = json.loads(line)
        except ValueError:
            return
        if not isinstance(msg, dict) or "id" not in msg:
            return
        md = cast(dict[str, Any], msg)
        fut = self._pending.pop(md["id"], None)
        if not fut or fut.done():
            return
        if md.get("error") is not None:
            fut.set_exception(_parse_rpc_error(md["error"]))
        else:
            fut.set_result(md.get("result"))

    async def _read_loop(self) -> None:
        assert self.proc and self.proc.stdout
        try:
            while raw := await self.proc.stdout.readline():
                if line := raw.decode("utf-8", errors="replace").strip():
                    self._dispatch_reply(line)
        except asyncio.CancelledError:
            pass
        except (OSError, ValueError) as exc:
            self.stderr_tail.append(str(exc))
        finally:
            proc, self.proc = self.proc, None
            if proc and proc.returncode is None:
                try:
                    proc.terminate()
                except ProcessLookupError:
                    pass
            tail = " | ".join(self.stderr_tail[-3:])
            err = McpError(f"plugin server exited{': ' + tail if tail else ''}")
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(err)
            self._pending.clear()

    async def _send(self, payload: dict[str, Any]) -> None:
        if not self.alive or not self.proc or not self.proc.stdin:
            raise McpError("plugin server is not running")
        data = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        async with self._write_lock:
            self.proc.stdin.write(data)
            await self.proc.stdin.drain()

    async def _notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})})

    async def request(self, method: str, params: dict[str, Any] | None = None, timeout: float = RPC_TIMEOUT) -> Any:
        self.last_used = time.monotonic()
        self._next_id += 1
        req_id = self._next_id
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method,
                               **({"params": params} if params is not None else {})}
        try:
            await self._send(msg)
            res = await asyncio.wait_for(fut, timeout=timeout)
            self.last_used = time.monotonic()
            return res
        except TimeoutError:
            self._pending.pop(req_id, None)
            raise McpError(f"plugin timed out on {method}", -32001) from None
        except (McpError, OSError, asyncio.CancelledError):
            self._pending.pop(req_id, None)
            raise

    async def inspect(self) -> None:
        for method, attr, key in (("tools/list", "tools", "tools"), ("resources/list", "resources", "resources")):
            try:
                res = cast(dict[str, Any] | None, await self.request(method, {}, timeout=20.0))
                setattr(self, attr, list(cast(list[Any], res.get(key) or [])) if isinstance(res, dict) else [])
            except McpError:
                setattr(self, attr, [])

    async def stop(self) -> None:
        proc, self.proc = self.proc, None
        for task in (self._reader_task, self._stderr_task):
            if task and not task.done():
                task.cancel()
        self._reader_task = self._stderr_task = None
        if proc and proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except (ProcessLookupError, TimeoutError):
                try:
                    proc.kill()
                    await proc.wait()
                except ProcessLookupError:
                    pass


_PROCS: dict[tuple[str, str], McpProcess] = {}
_LOCKS: dict[tuple[str, str], asyncio.Lock] = {}


def _lock_for(key: tuple[str, str]) -> asyncio.Lock:
    return _LOCKS.setdefault(key, asyncio.Lock())


async def ensure_server(pid: str, server_name: str | None = None,
                        roots: list[Path] | None = None) -> tuple[McpProcess, dict[str, Any]]:
    p = get_plugin(pid, roots)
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
    key = (pid, sname)
    async with _lock_for(key):
        proc = _PROCS.get(key)
        if proc and proc.alive:
            proc.last_used = time.monotonic()
            return proc, p
        proc = McpProcess(pid, sname, Path(str(p["_dir"])), servers[sname])
        await proc.start()
        latest = get_plugin(pid, roots)
        if latest is not None and not latest["enabled"]:
            await proc.stop()
            raise ValueError(f"plugin is disabled: {pid}")
        _PROCS[key] = proc
        return proc, latest or p


def _tool_ui_uri(tool: dict[str, Any]) -> str:
    meta = tool.get("_meta")
    if not isinstance(meta, dict):
        return ""
    md = cast(dict[str, Any], meta)
    ui = md.get("ui")
    if isinstance(ui, dict) and isinstance(cast(dict[str, Any], ui).get("resourceUri"), str):
        return str(cast(dict[str, Any], ui)["resourceUri"])
    return str(md["ui/resourceUri"]) if isinstance(md.get("ui/resourceUri"), str) else ""


def _pick_entrypoint(proc: McpProcess, tool_name: str | None = None) -> tuple[dict[str, Any] | None, str]:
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


async def read_ui_html(pid: str, server_name: str | None = None, uri: str | None = None,
                       roots: list[Path] | None = None) -> tuple[str, str, str]:
    proc, _ = await ensure_server(pid, server_name, roots)
    if not uri:
        _, uri = _pick_entrypoint(proc)
    if not uri:
        raise ValueError(f"plugin has no UI resource: {pid}")
    res = cast(dict[str, Any] | None, await proc.request("resources/read", {"uri": uri}, timeout=30.0))
    for item in cast(list[Any], res.get("contents") or []) if isinstance(res, dict) else []:
        if isinstance(item, dict) and isinstance(cast(dict[str, Any], item).get("text"), str):
            return str(cast(dict[str, Any], item)["text"]), proc.server_name, uri
    raise McpError(f"empty UI resource for {uri}")


async def open_plugin_ui(pid: str, server_name: str | None = None, tool_name: str | None = None,
                         arguments: dict[str, Any] | None = None, roots: list[Path] | None = None) -> dict[str, Any]:
    proc, p = await ensure_server(pid, server_name, roots)
    tool, uri = _pick_entrypoint(proc, tool_name)
    if not uri:
        raise ValueError(f"plugin has no UI resource: {pid}")
    called_tool = tool.get("name") if tool else None
    tool_result = (await proc.request("tools/call", {"name": called_tool, "arguments": arguments or {}}, timeout=RPC_TIMEOUT)
                   if tool else None)
    return {
        "plugin": public_info(p), "server": proc.server_name, "tool": called_tool, "resourceUri": uri,
        "toolResult": tool_result,
        "tools": [{"name": t.get("name"), "title": t.get("title"), "description": t.get("description")} for t in proc.tools],
    }


async def rpc_call(pid: str, method: str, params: dict[str, Any] | None = None,
                   server_name: str | None = None, roots: list[Path] | None = None) -> Any:
    if method not in ALLOWED_RPC_METHODS:
        raise ValueError(f"disallowed MCP method: {method}")
    proc, _ = await ensure_server(pid, server_name, roots)
    return await proc.request(method, params if params is not None else {}, timeout=RPC_TIMEOUT)


async def stop_plugin(pid: str) -> int:
    keys = [k for k in list(_PROCS) if k[0] == pid]
    for k in keys:
        async with _lock_for(k):
            if proc := _PROCS.pop(k, None):
                await proc.stop()
    return len(keys)


async def stop_all() -> None:
    procs = list(_PROCS.values())
    _PROCS.clear()
    await asyncio.gather(*(p.stop() for p in procs), return_exceptions=True)


async def idle_loop(_app: Any) -> None:
    """Reap idle plugin MCP servers so background processes don't linger."""
    while True:
        await asyncio.sleep(60)
        now = time.monotonic()
        stale = [k for k, p in list(_PROCS.items()) if not p.alive or (now - p.last_used) > IDLE_TIMEOUT]
        for k in stale:
            async with _lock_for(k):
                proc = _PROCS.get(k)
                if proc and (not proc.alive or (time.monotonic() - proc.last_used) > IDLE_TIMEOUT):
                    _PROCS.pop(k, None)
                    await proc.stop()
