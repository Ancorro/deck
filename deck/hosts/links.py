import asyncio
import contextlib
import ctypes
import os
import re
import shutil
import sys
import time
from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from typing import Any

import aiohttp

from ..core import auth, config, store

_fwd: dict[str, dict[str, Any]] = {}
_fwd_locks: dict[str, asyncio.Lock] = {}
_IROH_ID_CACHE: store.FileCache[str] = store.FileCache()
_reap_tasks: set[asyncio.Task[int]] = set()
_job: Any = None
ROUTE_POLL = 1.5
ROUTE_OK = 3
_route: dict[str, int] = {}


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
    """Start a forwarder; its `url` is filled in once it prints one."""
    proc = await asyncio.create_subprocess_exec(exe, "connect", key, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL, preexec_fn=_die_with_parent(),
                                                env={**os.environ, "HOME": str(config.HOME)}, **config.OWN_CONSOLE)
    if config.WINDOWS:
        _end_with_me(proc.pid)
    f: dict[str, Any] = {"url": None, "proc": proc, "task": None}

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
    end = time.time() + wait
    while not f["url"] and time.time() < end and f["proc"].returncode is None:
        await asyncio.sleep(0.1)
    return str(f["url"]) if f["url"] else None


async def forward(key: str, wait: float = 0) -> str | None:
    async with _fwd_locks.setdefault(key, asyncio.Lock()):
        f = _fwd.get(key)
        if not f or f["proc"].returncode is not None:
            exe = iroh_exe()
            if not exe:
                raise RuntimeError("deck-iroh not found: install Deck's iroh tunnel on this PC")
            f = _fwd[key] = await _connect(exe, key)
    return await _wait_url(f, wait)


def inventory_keys(inv: dict[str, dict[str, Any]]) -> dict[str, str]:
    return {n: str(h["iroh"]) for n, h in inv.items()
            if n != config.HOST_NAME and re.fullmatch(r"[0-9a-f]{64}", str(h.get("iroh", "")))}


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


@contextlib.asynccontextmanager
async def ephemeral_forward(key: str, wait: float = 6.0) -> AsyncGenerator[str | None]:
    running = _fwd.get(key)
    if running and running["proc"].returncode is None and running.get("url"):
        yield str(running["url"])
        return
    exe = iroh_exe()
    if not exe:
        yield None
        return
    f = await _connect(exe, key)
    try:
        yield await _wait_url(f, wait)
    finally:
        await _stop_proc(f["proc"], f["task"])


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


async def loop(_app: Any, inventory: Callable[[], dict[str, dict[str, Any]]]) -> None:
    warned = False
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(force_close=True)) as probe:
        while True:
            try:
                routed = inventory_keys(inventory())
                if routed and not iroh_exe():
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
    if task := f.get("task"):
        task.cancel()
    proc = f.get("proc")
    if proc and proc.returncode is None:
        proc.kill()
        try:
            t = asyncio.get_running_loop().create_task(proc.wait())
            _reap_tasks.add(t)
            t.add_done_callback(_reap_tasks.discard)
        except RuntimeError:
            return


async def stop_all() -> None:
    """Wait for every forwarder to end: one still open when the event loop closes prints a traceback for each pipe."""
    ending = list(_fwd.values())
    _fwd.clear()
    await asyncio.gather(*(_stop_proc(f.get("proc"), f.get("task")) for f in ending), *_reap_tasks)
