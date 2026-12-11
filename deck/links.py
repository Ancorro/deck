"""Iroh tunnel routing for inventory.toml hosts with an `iroh` key."""
import asyncio
import ctypes
import os
import re
import shutil
import sys
import time
from collections.abc import Callable
from typing import Any

import aiohttp

from . import auth, config, settings

_fwd: dict[str, dict[str, Any]] = {}  # iroh key -> {"url": str | None, "proc": Process, "task": Task | None}
_reap_tasks: set[asyncio.Task[int]] = set()
_job: Any = None
ROUTE_POLL = 1.5
ROUTE_OK = 3
_route: dict[str, int] = {}


def iroh_id() -> str:
    try:
        return config.IROH_ID.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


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
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not job or not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise OSError(ctypes.get_last_error(), "job object")
        _job = job
    return _job


def _end_with_me(pid: int) -> None:
    """Windows: put the forwarder in this process's kill-on-close job."""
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
    """Linux: preexec_fn requesting SIGTERM when this server dies (PR_SET_PDEATHSIG)."""
    if not sys.platform.startswith("linux"):
        return None
    libc, parent = ctypes.CDLL(None, use_errno=True), os.getpid()

    def preexec() -> None:
        libc.prctl(1, 15)  # PR_SET_PDEATHSIG, SIGTERM
        if os.getppid() != parent:
            os._exit(0)
    return preexec


async def forward(key: str, wait: float = 0) -> str | None:
    """Start (or keep) the forwarder to this iroh key; optionally wait for its loopback address."""
    f = _fwd.get(key)
    if not f or f["proc"].returncode is not None:
        exe = iroh_exe()
        if not exe:
            raise RuntimeError("deck-iroh not found: install Deck's iroh tunnel on this PC")
        proc = await asyncio.create_subprocess_exec(exe, "connect", key, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL, preexec_fn=_die_with_parent(),
                                                    env={**os.environ, "HOME": str(config.HOME)}, **config.OWN_CONSOLE)
        if config.WINDOWS:
            _end_with_me(proc.pid)
        f = _fwd[key] = {"url": None, "proc": proc, "task": None}

        async def read_url() -> None:
            if proc.stdout is None:
                return
            line = (await proc.stdout.readline()).decode("utf-8", "replace").strip()
            if re.fullmatch(r"http://127\.0\.0\.1:\d+/?", line):
                f["url"] = line.rstrip("/")
            while await proc.stdout.read(4096):
                pass

        f["task"] = asyncio.ensure_future(read_url())
    end = time.time() + wait
    while not f["url"] and time.time() < end and f["proc"].returncode is None:
        await asyncio.sleep(0.2)
    return str(f["url"]) if f["url"] else None


def inventory_keys(inv: dict[str, dict[str, Any]] | None = None) -> dict[str, str]:
    """{name: iroh key} for the other inventory hosts that list one."""
    src = settings.inventory() if inv is None else inv
    return {n: str(h["iroh"]) for n, h in src.items()
            if n != config.HOST_NAME and re.fullmatch(r"[0-9a-f]{64}", str(h.get("iroh", "")))}


def route(key: str) -> str | None:
    """The forwarder's address while the host answers through it, else None (use its deck_url)."""
    url = (_fwd.get(key) or {}).get("url")
    return str(url) if url and _route.get(key, 0) >= ROUTE_OK else None


def record(key: str, ok: bool, name: str = "") -> None:
    was = _route.get(key, 0) >= ROUTE_OK
    _route[key] = _route.get(key, 0) + 1 if ok else 0
    if was != (_route[key] >= ROUTE_OK):
        print(f"links: {name or key[:8]} {'over its address (iroh not answering)' if was else 'over iroh'}", flush=True)


async def check(http: aiohttp.ClientSession, name: str, key: str) -> None:
    url, ok = (_fwd.get(key) or {}).get("url"), False
    if url and auth.host_key():
        try:
            async with http.get(f"{url}/api/site/role", headers={"Authorization": f"Bearer {auth.host_key()}"},
                                timeout=aiohttp.ClientTimeout(total=ROUTE_POLL)) as r:
                ok = r.status == 200
        except (TimeoutError, aiohttp.ClientError, OSError):
            pass
    record(key, ok, name)


async def loop(_app: Any) -> None:
    """Maintain forwarders and probe health for inventory hosts with an iroh key."""
    warned = False
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(force_close=True)) as probe:
        while True:
            try:
                routed = inventory_keys()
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
            except (OSError, aiohttp.ClientError, TimeoutError, RuntimeError, ValueError) as e:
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


def stop_all() -> None:
    for key in list(_fwd):
        stop(key)
