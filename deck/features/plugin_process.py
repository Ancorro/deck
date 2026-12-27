"""One plugin's tool server: a child process that speaks the Model Context Protocol over its pipes."""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, cast

from ..core import config

RPC_TIMEOUT = 90.0
STREAM_LIMIT = 16 * 1024 * 1024


def expand_vars(value: str, pdir: Path, data_dir: Path) -> str:
    return value.replace("${PLUGIN_ROOT}", str(pdir)).replace("${PLUGIN_DATA}", str(data_dir))


class McpError(RuntimeError):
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
        cmd = expand_vars(str(self.spec["command"]), self.pdir, data_dir)
        args = [expand_vars(str(a), self.pdir, data_dir) for a in cast(list[Any], self.spec.get("args") or ())]
        env = {**os.environ, "PLUGIN_ROOT": str(self.pdir), "PLUGIN_DATA": str(data_dir)}
        env.setdefault("PYTHONUNBUFFERED", "1")
        env.setdefault("PYTHONUTF8", "1")
        for k, v in cast(dict[Any, Any], self.spec.get("env") or {}).items():
            if isinstance(k, str) and v is not None:
                env[k] = expand_vars(str(v), self.pdir, data_dir)
        cwd = expand_vars(str(self.spec.get("cwd") or self.pdir), self.pdir, data_dir)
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
        async def _fetch(method: str, key: str) -> list[dict[str, Any]]:
            try:
                res = cast(dict[str, Any] | None, await self.request(method, {}, timeout=20.0))
                return list(cast(list[Any], res.get(key) or [])) if isinstance(res, dict) else []
            except McpError:
                return []

        self.tools, self.resources = await asyncio.gather(
            _fetch("tools/list", "tools"),
            _fetch("resources/list", "resources"),
        )

    async def stop(self) -> None:
        proc, self.proc = self.proc, None
        tasks = [t for t in (self._reader_task, self._stderr_task) if t is not None]
        self._reader_task = self._stderr_task = None
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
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


RUNNING: dict[tuple[str, str], McpProcess] = {}
