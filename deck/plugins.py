"""Antigravity-compatible plugin discovery and MCP (Model Context Protocol) Apps stdio host.

Discovers plugin directories containing ``plugin.json`` (or ``.antigravity-plugin/plugin.json``,
``.gemini-plugin/plugin.json``, ``.claude-plugin/plugin.json``) from ``DECK_PLUGINS`` or the
default roots (``DATA/plugins`` and ``~/.gemini/config/plugins``). Manages lazy-started stdio
MCP servers with idle shutdown so MCP App plugins render interactively inside Deck.
"""
from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import re
import time
from pathlib import Path
from typing import Any

from . import config, settings

MANIFEST_CANDIDATES = (
    "plugin.json",
    ".antigravity-plugin/plugin.json",
    ".gemini-plugin/plugin.json",
    ".claude-plugin/plugin.json",
)
IDLE_TIMEOUT = 600.0  # stop idle MCP plugin servers after 10 minutes
RPC_TIMEOUT = 90.0
STREAM_LIMIT = 16 * 1024 * 1024  # 16 MiB line limit for large HTML/JSON payloads
VALID_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
ALLOWED_RPC_METHODS = frozenset({
    "tools/list",
    "tools/call",
    "resources/list",
    "resources/templates/list",
    "resources/read",
    "prompts/list",
    "prompts/get",
    "ping",
})


def plugin_roots() -> list[Path]:
    """Return ordered plugin discovery roots (first match wins on directory-name collision)."""
    raw = os.environ.get("DECK_PLUGINS", "").strip() or config.PLUGINS_ENV
    if raw:
        parts = [Path(os.path.expanduser(p.strip())) for p in raw.split(os.pathsep) if p.strip()]
    else:
        parts = [config.DATA / "plugins", config.HOME / ".gemini" / "config" / "plugins"]
    seen: set[str] = set()
    out: list[Path] = []
    for p in parts:
        key = os.path.normcase(os.path.normpath(str(p)))
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _find_manifest(pdir: Path) -> Path | None:
    for rel in MANIFEST_CANDIDATES:
        cand = pdir / rel
        if cand.is_file():
            return cand
    return None


def _safe_subpath(root: Path, rel: str) -> Path | None:
    if not rel or not isinstance(rel, str):
        return None
    try:
        root_res = root.resolve()
        cand = (root / rel).resolve()
        if cand == root_res or root_res in cand.parents:
            return cand
    except OSError:
        return None
    return None


def _discover_skills(pdir: Path) -> list[str]:
    sdir = pdir / "skills"
    if not sdir.is_dir():
        return []
    found: list[str] = []
    if (sdir / "SKILL.md").is_file():
        found.append(pdir.name)
    try:
        for child in sorted(sdir.iterdir()):
            if child.is_dir() and (child / "SKILL.md").is_file():
                found.append(child.name)
    except OSError:
        pass
    return found


def _discover_md(pdir: Path, sub: str) -> list[str]:
    d = pdir / sub
    if not d.is_dir():
        return []
    try:
        return sorted(f.name for f in d.iterdir() if f.is_file() and f.suffix.lower() == ".md")
    except OSError:
        return []


def _parse_mcp_servers(pdir: Path) -> dict[str, dict[str, Any]]:
    cfg = _read_json(pdir / "mcp_config.json")
    if not cfg:
        return {}
    raw = cfg.get("mcpServers")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for name, spec in raw.items():
        if isinstance(name, str) and isinstance(spec, dict) and spec.get("command"):
            out[name] = spec
    return out


def _looks_like_ui_plugin(pdir: Path, servers: dict[str, dict[str, Any]]) -> bool:
    if not servers:
        return False
    if (pdir / "ui" / "dist" / "app.html").is_file() or (pdir / "ui" / "app.html").is_file():
        return True
    for spec in servers.values():
        for arg in spec.get("args") or ():
            if "app.html" in str(arg) or "--html" in str(arg):
                return True
    return False


def _expand_vars(value: str, pdir: Path, data_dir: Path) -> str:
    return (
        value.replace("${PLUGIN_ROOT}", str(pdir))
        .replace("${PLUGIN_DATA}", str(data_dir))
    )


def _builtin_shelf(prefs_map: dict[str, Any]) -> dict[str, Any]:
    override = prefs_map.get("shelf")
    enabled = bool(override["enabled"]) if isinstance(override, dict) and "enabled" in override else True
    return {
        "id": "shelf",
        "name": "shelf",
        "displayName": "Review",
        "version": "",
        "description": "Document reader (Review) with saved turns, files, pinned links, and skill files (Shelf).",
        "author": "Deck",
        "homepage": "",
        "enabled": enabled,
        "builtin": True,
        "hasLogo": False,
        "hasMcp": False,
        "hasUi": True,
        "servers": [],
        "skills": [],
        "rules": [],
        "agents": [],
        "hasHooks": False,
        "suggestedPrompts": [],
        "running": False,
        "_dir": "",
        "_logo": "",
        "_servers": {},
    }


def discover(roots: list[Path] | None = None) -> list[dict[str, Any]]:
    """Discover all plugins across roots, applying settings['plugins'] enabled overrides."""
    prefs_map = settings.settings().get("plugins") or {}
    if not isinstance(prefs_map, dict):
        prefs_map = {}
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
            if not pdir.is_dir() or pdir.name.startswith(".") or not VALID_ID.fullmatch(pdir.name):
                continue
            pid = pdir.name
            if pid in seen:
                continue
            mpath = _find_manifest(pdir)
            if not mpath:
                continue
            manifest = _read_json(mpath)
            if manifest is None:
                continue
            seen.add(pid)
            servers = _parse_mcp_servers(pdir)
            override = prefs_map.get(pid)
            if isinstance(override, dict) and "enabled" in override:
                enabled = bool(override["enabled"])
            else:
                enabled = not bool(manifest.get("disabled", False))
            logo_rel = manifest.get("logo") if isinstance(manifest.get("logo"), str) else ""
            logo_path = _safe_subpath(pdir, logo_rel) if logo_rel else None
            if logo_path and not logo_path.is_file():
                logo_path = None
            author = manifest.get("author")
            if isinstance(author, dict):
                author = str(author.get("name") or "")
            elif not isinstance(author, str):
                author = ""
            prompts = manifest.get("suggestedPrompts")
            if not isinstance(prompts, list):
                prompts = []
            plugins.append({
                "id": pid,
                "name": str(manifest.get("name") or pid),
                "displayName": str(manifest.get("displayName") or manifest.get("name") or pid),
                "version": str(manifest.get("version") or ""),
                "description": str(manifest.get("description") or ""),
                "author": author,
                "homepage": str(manifest.get("homepage") or ""),
                "enabled": enabled,
                "hasLogo": logo_path is not None,
                "hasMcp": bool(servers),
                "hasUi": _looks_like_ui_plugin(pdir, servers),
                "servers": list(servers.keys()),
                "skills": _discover_skills(pdir),
                "rules": _discover_md(pdir, "rules"),
                "agents": _discover_md(pdir, "agents"),
                "hasHooks": (pdir / "hooks.json").is_file(),
                "suggestedPrompts": [str(x) for x in prompts[:6] if isinstance(x, str) and x.strip()],
                "running": any(k[0] == pid and p.alive for k, p in _PROCS.items()),
                "_dir": str(pdir),
                "_logo": str(logo_path) if logo_path else "",
                "_servers": servers,
            })
    return plugins


def public_info(p: dict[str, Any]) -> dict[str, Any]:
    """Strip internal filesystem paths before returning plugin metadata to the client."""
    return {k: v for k, v in p.items() if not k.startswith("_")}


def get_plugin(pid: str, roots: list[Path] | None = None) -> dict[str, Any] | None:
    if not VALID_ID.fullmatch(pid):
        return None
    for p in discover(roots):
        if p["id"] == pid:
            return p
    return None


def logo_file(pid: str, roots: list[Path] | None = None) -> tuple[Path, str] | None:
    p = get_plugin(pid, roots)
    if not p or not p.get("_logo"):
        return None
    path = Path(p["_logo"])
    if not path.is_file():
        return None
    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return path, ctype


# ---- MCP stdio client pool ----

class McpError(RuntimeError):
    """Error returned by a plugin MCP server or stdio transport."""

    def __init__(self, message: str, code: int = -32000):
        super().__init__(message)
        self.code = code


class McpProcess:
    """One running stdio MCP server subprocess with JSON-RPC 2.0 request/response framing."""

    def __init__(self, plugin_id: str, server_name: str, pdir: Path, spec: dict[str, Any]):
        self.plugin_id = plugin_id
        self.server_name = server_name
        self.pdir = pdir
        self.spec = spec
        self.proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task | None = None
        self._stderr_task: asyncio.Task | None = None
        self._pending: dict[int, asyncio.Future] = {}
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
        args = [_expand_vars(str(a), self.pdir, data_dir) for a in (self.spec.get("args") or ())]
        env = dict(os.environ)
        env["PLUGIN_ROOT"] = str(self.pdir)
        env["PLUGIN_DATA"] = str(data_dir)
        env.setdefault("PYTHONUNBUFFERED", "1")
        env.setdefault("PYTHONUTF8", "1")
        for k, v in (self.spec.get("env") or {}).items():
            if isinstance(k, str) and v is not None:
                env[k] = _expand_vars(str(v), self.pdir, data_dir)
        cwd = _expand_vars(str(self.spec.get("cwd") or self.pdir), self.pdir, data_dir)
        self.proc = await asyncio.create_subprocess_exec(
            cmd,
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=env,
            limit=STREAM_LIMIT,
            **config.OWN_CONSOLE,
        )
        self.last_used = time.monotonic()
        self._reader_task = asyncio.create_task(self._read_loop())
        self._stderr_task = asyncio.create_task(self._stderr_loop())
        try:
            await self.request("initialize", {
                "protocolVersion": "2025-03-26",
                "capabilities": {
                    "extensions": {
                        "io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]},
                    },
                },
                "clientInfo": {"name": "deck", "version": "1.0"},
            }, timeout=30.0)
            await self._notify("notifications/initialized", {})
            await self.inspect()
        except Exception:
            await self.stop()
            raise

    async def _stderr_loop(self) -> None:
        assert self.proc and self.proc.stderr
        try:
            while True:
                line = await self.proc.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip()
                if text:
                    self.stderr_tail.append(text)
                    if len(self.stderr_tail) > 40:
                        self.stderr_tail.pop(0)
        except asyncio.CancelledError:
            pass

    async def _read_loop(self) -> None:
        assert self.proc and self.proc.stdout
        try:
            while True:
                raw = await self.proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict) or "id" not in msg:
                    continue
                req_id = msg["id"]
                fut = self._pending.pop(req_id, None)
                if fut and not fut.done():
                    if "error" in msg and msg["error"] is not None:
                        err = msg["error"]
                        if isinstance(err, dict):
                            raw_code = err.get("code", -32000)
                            try:
                                code = int(raw_code) if raw_code is not None else -32000
                            except (TypeError, ValueError):
                                code = -32000
                            fut.set_exception(McpError(str(err.get("message") or err), code))
                        else:
                            fut.set_exception(McpError(str(err)))
                    else:
                        fut.set_result(msg.get("result"))
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self.stderr_tail.append(str(exc))
        finally:
            proc = self.proc
            self.proc = None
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
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        await self._send(msg)

    async def request(self, method: str, params: dict[str, Any] | None = None, timeout: float = RPC_TIMEOUT) -> Any:
        self.last_used = time.monotonic()
        self._next_id += 1
        req_id = self._next_id
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending[req_id] = fut
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        try:
            await self._send(msg)
            res = await asyncio.wait_for(fut, timeout=timeout)
            self.last_used = time.monotonic()
            return res
        except TimeoutError:
            self._pending.pop(req_id, None)
            raise McpError(f"plugin timed out on {method}", -32001) from None
        except Exception:
            self._pending.pop(req_id, None)
            raise

    async def inspect(self) -> None:
        try:
            tres = await self.request("tools/list", {}, timeout=20.0)
            self.tools = list((tres or {}).get("tools") or [])
        except McpError:
            self.tools = []
        try:
            rres = await self.request("resources/list", {}, timeout=20.0)
            self.resources = list((rres or {}).get("resources") or [])
        except McpError:
            self.resources = []

    async def stop(self) -> None:
        proc = self.proc
        self.proc = None
        for task in (self._reader_task, self._stderr_task):
            if task and not task.done():
                task.cancel()
        self._reader_task = None
        self._stderr_task = None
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
    lock = _LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _LOCKS[key] = lock
    return lock


async def ensure_server(
    pid: str, server_name: str | None = None, roots: list[Path] | None = None,
) -> tuple[McpProcess, dict[str, Any]]:
    p = get_plugin(pid, roots)
    if not p:
        raise ValueError(f"plugin not found: {pid}")
    if not p["enabled"]:
        raise ValueError(f"plugin is disabled: {pid}")
    servers = p.get("_servers") or {}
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
        proc = McpProcess(pid, sname, Path(p["_dir"]), servers[sname])
        await proc.start()
        latest = get_plugin(pid, roots)
        if latest is not None and not latest["enabled"]:
            await proc.stop()
            raise ValueError(f"plugin is disabled: {pid}")
        _PROCS[key] = proc
        return proc, latest or p


def _tool_ui_uri(tool: dict[str, Any]) -> str:
    meta = tool.get("_meta") or {}
    if not isinstance(meta, dict):
        return ""
    ui = meta.get("ui")
    if isinstance(ui, dict) and isinstance(ui.get("resourceUri"), str):
        return ui["resourceUri"]
    if isinstance(meta.get("ui/resourceUri"), str):
        return meta["ui/resourceUri"]
    return ""


def _pick_entrypoint(proc: McpProcess, tool_name: str | None = None) -> tuple[dict[str, Any] | None, str]:
    ui_tools = [(t, u) for t in proc.tools if (u := _tool_ui_uri(t)).startswith("ui://")]
    if tool_name:
        for t, u in ui_tools:
            if t.get("name") == tool_name:
                return t, u
    # Prefer tools declaring Antigravity UI entrypoints (aux_pane / global)
    for t, u in ui_tools:
        ag = (t.get("_meta") or {}).get("com.google.antigravity/ui") or {}
        if isinstance(ag, dict) and ag.get("entrypoints"):
            return t, u
    if ui_tools:
        return ui_tools[0]
    for r in proc.resources:
        uri = str(r.get("uri") or "")
        if uri.startswith("ui://"):
            return None, uri
    return None, ""


async def read_ui_html(pid: str, server_name: str | None = None, uri: str | None = None,
                       roots: list[Path] | None = None) -> tuple[str, str, str]:
    """Fetch the plugin's MCP App HTML via resources/read. Returns (html, server_name, uri)."""
    proc, _ = await ensure_server(pid, server_name, roots)
    if not uri:
        _, uri = _pick_entrypoint(proc)
    if not uri:
        raise ValueError(f"plugin has no UI resource: {pid}")
    res = await proc.request("resources/read", {"uri": uri}, timeout=30.0)
    contents = (res or {}).get("contents") or []
    for item in contents:
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            return item["text"], proc.server_name, uri
    raise McpError(f"empty UI resource for {uri}")


async def open_plugin_ui(pid: str, server_name: str | None = None, tool_name: str | None = None,
                         arguments: dict[str, Any] | None = None, roots: list[Path] | None = None) -> dict[str, Any]:
    """Start the plugin server, call its UI entrypoint tool, and return metadata + initial toolResult."""
    proc, p = await ensure_server(pid, server_name, roots)
    tool, uri = _pick_entrypoint(proc, tool_name)
    if not uri:
        raise ValueError(f"plugin has no UI resource: {pid}")
    tool_result = None
    called_tool = None
    if tool:
        called_tool = tool.get("name")
        tool_result = await proc.request("tools/call", {"name": called_tool, "arguments": arguments or {}}, timeout=RPC_TIMEOUT)
    return {
        "plugin": public_info(p),
        "server": proc.server_name,
        "tool": called_tool,
        "resourceUri": uri,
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
            proc = _PROCS.pop(k, None)
            if proc:
                await proc.stop()
    return len(keys)


async def stop_all() -> None:
    procs = list(_PROCS.values())
    _PROCS.clear()
    await asyncio.gather(*(p.stop() for p in procs), return_exceptions=True)


async def idle_loop(_app) -> None:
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
