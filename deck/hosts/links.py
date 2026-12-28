import asyncio
import contextlib
import ctypes
import json
import os
import re
import shutil
import sys
import time
from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from typing import Any, cast

import aiohttp

from ..core import auth, config, store

_fwd: dict[str, dict[str, Any]] = {}
_fwd_locks: dict[str, asyncio.Lock] = {}
_ephemeral_refs: dict[str, int] = {}
_IROH_ID_CACHE: store.FileCache[str] = store.FileCache()
_reap_tasks: set[asyncio.Task[Any]] = set()
_job: Any = None
_last_daemon_pid: int | None = None
ROUTE_POLL = 1.5
ROUTE_OK = 3
_route: dict[str, int] = {}
_KEY_RE = re.compile(r"[0-9a-f]{64}")


def preferred_port(key: str) -> int | None:
    clean = str(key or "").strip().lower()
    if not _KEY_RE.fullmatch(clean):
        return None
    raw = bytes.fromhex(clean)
    return 20000 + (int.from_bytes(raw[:2], "little") % 20000)


def iroh_id() -> str:
    def _read(p: Path) -> str:
        try:
            return p.read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    return _IROH_ID_CACHE.get(config.IROH_ID, _read)


def iroh_exe() -> str | None:
    found = [os.environ.get("DECK_IROH", ""), shutil.which("deck-iroh") or "", str(config.HOME / ".local/bin/deck-iroh")]
    if config.WINDOWS:
        found.insert(1, os.path.join(os.environ.get("LOCALAPPDATA", ""), "Deck", "deck-iroh.exe"))
    return next((p for p in found if p and os.path.isfile(p)), None)


def _read_ctl() -> dict[str, Any] | None:
    try:
        raw = json.loads(config.IROH_CTL.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    data = cast(dict[str, Any], raw)
    port = data.get("port")
    token = data.get("token")
    pid = data.get("pid")
    if isinstance(port, int) and 1 <= port <= 65535 and isinstance(token, str) and token and isinstance(pid, int):
        return data
    return None


async def _daemon_req(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    ctl: dict[str, Any] | None = None,
    timeout: float = 2.5,
) -> tuple[int, dict[str, Any]] | None:
    info = ctl or _read_ctl()
    if not info:
        return None
    url = f"http://127.0.0.1:{info['port']}{path}"
    headers = {"Authorization": f"Bearer {info['token']}"}
    try:
        async with (
            aiohttp.ClientSession(connector=aiohttp.TCPConnector(force_close=True)) as session,
            session.request(
                method, url, json=body, headers=headers, allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=timeout, sock_connect=1.0),
            ) as r,
        ):
            payload = await r.json(content_type=None)
            return r.status, cast(dict[str, Any], payload) if isinstance(payload, dict) else {}
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
        return None


async def daemon_info() -> dict[str, Any] | None:
    ctl = _read_ctl()
    if not ctl:
        return None
    res = await _daemon_req("GET", "/status", ctl=ctl, timeout=1.5)
    if not res or res[0] != 200:
        return None
    return {**res[1], "_ctl": ctl}


async def _daemon_ctl() -> dict[str, Any] | None:
    info = await daemon_info()
    return cast(dict[str, Any], info["_ctl"]) if info else None


async def _daemon_close(key: str) -> None:
    await _daemon_req("POST", "/close", {"key": key}, timeout=2.0)


def _job_handle() -> Any:
    global _job
    if _job is None and sys.platform == "win32":
        from ctypes import wintypes  # noqa: PLC0415
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", ctypes.c_size_t),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", ctypes.c_uint32),
                        ("SchedulingClass", ctypes.c_uint32)]

        class Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        job = k32.CreateJobObjectW(None, None)
        info = Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000
        if not job or not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise OSError(ctypes.get_last_error(), "job object")
        _job = job
    return _job


def _end_with_me(pid: int) -> None:
    if sys.platform != "win32":
        return
    from ctypes import wintypes  # noqa: PLC0415
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    try:
        h = k32.OpenProcess(0x0101, False, pid)
        if not h:
            raise OSError(ctypes.get_last_error(), "OpenProcess")
        ok = k32.AssignProcessToJobObject(_job_handle(), h)
        k32.CloseHandle(h)
        if not ok:
            raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject")
    except OSError as e:
        print(f"links: forwarder {pid} won't end with this server: {e!r}", flush=True)


def _die_with_parent() -> Callable[[], None] | None:
    if not sys.platform.startswith("linux"):
        return None
    libc, parent = ctypes.CDLL(None, use_errno=True), os.getpid()

    def preexec() -> None:
        libc.prctl(1, 15)
        if os.getppid() != parent:
            os._exit(0)
    return preexec


async def _connect(exe: str, key: str) -> dict[str, Any]:
    """Start a legacy forwarder subprocess; its `url` is filled in once it prints one."""
    proc = await asyncio.create_subprocess_exec(exe, "connect", key, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL, preexec_fn=_die_with_parent(),
                                                env={**os.environ, "HOME": str(config.HOME)}, **config.OWN_CONSOLE)
    if config.WINDOWS:
        _end_with_me(proc.pid)
    f: dict[str, Any] = {"url": None, "proc": proc, "task": None, "daemon": False}

    async def read_url() -> None:
        if proc.stdout is None:
            return
        line = (await proc.stdout.readline()).decode("utf-8", "replace").strip()
        if re.fullmatch(r"http://127\.0\.0\.1:\d+/?", line):
            f["url"] = line.rstrip("/")
        while await proc.stdout.read(4096):
            pass

    f["task"] = asyncio.ensure_future(read_url())
    return f


async def _wait_url(f: dict[str, Any], wait: float) -> str | None:
    if f.get("daemon"):
        return str(f["url"]) if f.get("url") else None
    end = time.time() + wait
    while not f["url"] and time.time() < end and f["proc"].returncode is None:
        await asyncio.sleep(0.1)
    return str(f["url"]) if f["url"] else None


async def _open_via_daemon(ctl: dict[str, Any], key: str) -> dict[str, Any] | None:
    res = await _daemon_req("POST", "/open", {"key": key}, ctl=ctl, timeout=5.0)
    if not res:
        return None
    status, data = res
    if status != 200:
        return None
    port = data.get("port")
    if not isinstance(port, int) or not 1 <= port <= 65535:
        return None
    return {"url": f"http://127.0.0.1:{port}", "proc": None, "task": None, "daemon": True, "ctl_pid": ctl["pid"]}


async def forward(key: str, wait: float = 0) -> str | None:
    async with _fwd_locks.setdefault(key, asyncio.Lock()):
        f = _fwd.get(key)
        ctl = await _daemon_ctl()
        if ctl is not None:
            if f and f.get("daemon") and f.get("ctl_pid") == ctl["pid"] and f.get("url"):
                return str(f["url"])
            if f and not f.get("daemon"):
                await _stop_proc(f.get("proc"), f.get("task"))
            opened = await _open_via_daemon(ctl, key)
            if opened is not None:
                _fwd[key] = opened
                return str(opened["url"])
        if f and f.get("daemon"):
            _fwd.pop(key, None)
            f = None
        if not f or f["proc"].returncode is not None:
            exe = iroh_exe()
            if not exe:
                raise RuntimeError("deck-iroh not found: install Deck's iroh tunnel on this PC")
            f = _fwd[key] = await _connect(exe, key)
    return await _wait_url(f, wait)


def inventory_keys(inv: dict[str, dict[str, Any]]) -> dict[str, str]:
    return {n: str(h["iroh"]) for n, h in inv.items()
            if n != config.HOST_NAME and _KEY_RE.fullmatch(str(h.get("iroh", "")))}


def open_url(key: str) -> str | None:
    url = (_fwd.get(key) or {}).get("url")
    return str(url) if url else None


def route(key: str) -> str | None:
    url = (_fwd.get(key) or {}).get("url")
    return str(url) if url and _route.get(key, 0) >= ROUTE_OK else None


def record(key: str, ok: bool, name: str = "") -> None:
    was = _route.get(key, 0) >= ROUTE_OK
    _route[key] = _route.get(key, 0) + 1 if ok else 0
    if was != (_route[key] >= ROUTE_OK):
        safe_name = re.sub(r"[\r\n\x00-\x1f\x7f]", "", str(name))[:64]
        print(f"links: {safe_name or key[:8]} {'over its address (iroh not answering)' if was else 'over iroh'}", flush=True)


async def _stop_proc(proc: asyncio.subprocess.Process | None, task: asyncio.Task[Any] | None) -> None:
    if task is not None:
        task.cancel()
        with contextlib.suppress(BaseException):
            await task
    if proc is not None and proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except (TimeoutError, ProcessLookupError):
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
                await proc.wait()


def _live_forward_url(running: dict[str, Any] | None, ctl: dict[str, Any] | None) -> str | None:
    if not running or not running.get("url"):
        return None
    if running.get("daemon"):
        return str(running["url"]) if ctl is not None and running.get("ctl_pid") == ctl["pid"] else None
    proc = running.get("proc")
    return str(running["url"]) if proc and proc.returncode is None else None


async def _acquire_ephemeral(
    key: str, wait: float,
) -> tuple[str | None, dict[str, Any] | None, dict[str, Any] | None]:
    ctl = await _daemon_ctl()
    if reused := _live_forward_url(_fwd.get(key), ctl):
        return reused, None, None
    if ctl is not None and (opened := await _open_via_daemon(ctl, key)) is not None:
        _ephemeral_refs[key] = _ephemeral_refs.get(key, 0) + 1
        return str(opened["url"]), ctl, None
    exe = iroh_exe()
    if not exe:
        return None, None, None
    legacy_proc = await _connect(exe, key)
    return await _wait_url(legacy_proc, wait), None, legacy_proc


async def _release_ephemeral(
    key: str, lock: asyncio.Lock, ctl: dict[str, Any] | None, legacy_proc: dict[str, Any] | None,
) -> None:
    if ctl is not None:
        async with lock:
            rem = _ephemeral_refs.get(key, 1) - 1
            if rem <= 0:
                _ephemeral_refs.pop(key, None)
                if key not in _fwd:
                    await _daemon_req("POST", "/close", {"key": key}, ctl=ctl, timeout=2.0)
            else:
                _ephemeral_refs[key] = rem
    elif legacy_proc is not None:
        await _stop_proc(legacy_proc["proc"], legacy_proc["task"])


@contextlib.asynccontextmanager
async def ephemeral_forward(key: str, wait: float = 6.0) -> AsyncGenerator[str | None]:
    lock = _fwd_locks.setdefault(key, asyncio.Lock())
    async with lock:
        url, used_daemon_ctl, legacy_proc = await _acquire_ephemeral(key, wait)
    try:
        yield url
    finally:
        await _release_ephemeral(key, lock, used_daemon_ctl, legacy_proc)


async def check(http: aiohttp.ClientSession, name: str, key: str) -> None:
    url, ok = (_fwd.get(key) or {}).get("url"), False
    if url and auth.host_key():
        try:
            async with http.get(f"{url}/api/site/role", headers=auth.host_headers(),
                                allow_redirects=False,
                                timeout=aiohttp.ClientTimeout(total=ROUTE_POLL)) as r:
                ok = r.status == 200
        except (TimeoutError, aiohttp.ClientError, OSError):
            pass
    record(key, ok, name)


def _track_task(coro: Any) -> None:
    try:
        t = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()
        return
    _reap_tasks.add(t)
    t.add_done_callback(_reap_tasks.discard)


async def loop(_app: Any, inventory: Callable[[], dict[str, dict[str, Any]]]) -> None:
    global _last_daemon_pid
    warned = False
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(force_close=True)) as probe:
        while True:
            try:
                ctl = await _daemon_ctl()
                cur_pid = int(ctl["pid"]) if ctl else None
                if cur_pid != _last_daemon_pid:
                    for k in [k for k, v in _fwd.items() if v.get("daemon")]:
                        _fwd.pop(k, None)
                    _last_daemon_pid = cur_pid
                routed = inventory_keys(inventory())
                if routed and cur_pid is None and not iroh_exe():
                    if not warned:
                        print("links: the inventory lists iroh keys but deck-iroh isn't here: addresses only", flush=True)
                    warned, routed = True, {}
                want = set(routed.values())
                for key in want:
                    await forward(key)
                for key in set(_fwd) - want:
                    stop(key)
                for key in set(_route) - want:
                    del _route[key]
                await asyncio.gather(*(check(probe, n, k) for n, k in routed.items()))
            except (OSError, aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, KeyError, TypeError) as e:
                print(f"links: {e!r}", flush=True)
            await asyncio.sleep(ROUTE_POLL)


def stop(key: str) -> None:
    f = _fwd.pop(key, None)
    if not f:
        return
    if f.get("daemon"):
        _track_task(_daemon_close(key))
        return
    if task := f.get("task"):
        task.cancel()
    proc = f.get("proc")
    if proc and proc.returncode is None:
        proc.kill()
        _track_task(proc.wait())


async def stop_all() -> None:
    """Wait for every legacy forwarder to end; leave an independent deck-iroh daemon running."""
    ending = list(_fwd.values())
    _fwd.clear()
    await asyncio.gather(
        *(_stop_proc(f.get("proc"), f.get("task")) for f in ending if not f.get("daemon")),
        *_reap_tasks,
    )
