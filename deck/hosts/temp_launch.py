"""Starts and deletes temporary hosts with this host's own command (DECK_TEMP_HOST_CMD), one background job at a time."""
import asyncio
import json
import math
import os
import subprocess
import threading
import time
from collections import deque
from typing import Any, cast

from ..agents import agent_programs
from ..core import config, store
from . import temp_hosts

MAX_HOURS = 24
KEEP_FAILED = 600
REAP_EVERY = 3600
_lock = threading.Lock()
_kept_lock = threading.Lock()
_jobs: dict[str, dict[str, Any]] = {}
_queue: deque[tuple[str, str, list[str]]] = deque()
_running = False
_kept: list[dict[str, Any]] = []
_kept_gen = 0


def ready() -> bool:
    return bool(config.TEMP_HOST_CMD) and not config.TEMP


def jobs() -> list[dict[str, Any]]:
    """Hosts being started or deleted, and recent failures."""
    with _lock:
        for n in [n for n, j in _jobs.items() if j["state"] == "failed" and time.time() - j["at"] > KEEP_FAILED]:
            del _jobs[n]
        return [{"name": n, **j} for n, j in _jobs.items()]


def _command(*args: str) -> list[str]:
    return [os.path.expanduser(p) for p in agent_programs.split_command(config.TEMP_HOST_CMD)] + list(args)


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(_command(*args), stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=600, **config.OWN_CONSOLE)


def refresh_kept() -> None:
    """Ask the command which stopped hosts still have a disk. Concurrent calls share one run; an error keeps the last answer."""
    global _kept, _kept_gen
    gen = _kept_gen
    with _kept_lock:
        if _kept_gen != gen:
            return
        try:
            r = _run("kept")
            rows = json.loads(r.stdout) if r.returncode == 0 else None
        except (OSError, ValueError, subprocess.SubprocessError):
            return
        if isinstance(rows, list):
            _kept = [x for x in store.dict_list(cast(list[Any], rows)) if x.get("name")]
            _kept_gen += 1


def overview(fresh: bool = False) -> dict[str, Any]:
    with _lock:
        busy = _running
    if fresh and ready() and not busy:
        refresh_kept()
    return {"jobs": jobs(), "kept": list(_kept)}


def _work(name: str, state: str, args: list[str]) -> None:
    try:
        log = config.DATA / "logs" / f"temp-host-{name}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "wb") as out:  # a file, not a pipe: the command outlives a Deck restart
            code = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                  **config.OWN_CONSOLE).returncode
        text = log.read_text(encoding="utf-8", errors="replace").strip()
        error = "" if code == 0 else (text or f"exit {code}")[-600:]
    except OSError as e:
        error = str(e)
    if state != "starting":
        refresh_kept()
    with _lock:
        if error:
            _jobs[name] = {**_jobs.get(name, {}), "state": "failed", "error": error, "at": time.time()}
        else:
            _jobs.pop(name, None)


def _drain(name: str, state: str, args: list[str]) -> None:
    global _running
    cur: tuple[str, str, list[str]] | None = (name, state, args)
    try:
        while cur is not None:
            n, st, cmd_args = cur
            _work(n, st, cmd_args)
            with _lock:
                if _queue:
                    cur = _queue.popleft()
                    _jobs[cur[0]] = {"state": cur[1], "at": time.time()}
                else:
                    _running = False
                    cur = None
    finally:
        with _lock:
            if cur is not None:
                _running = False


def _enqueue_locked(name: str, state: str, args: list[str]) -> None:
    global _running
    if name in _jobs and _jobs[name]["state"] != "failed":
        raise ValueError(f"{name} is already {_jobs[name]['state']}")
    if _running:
        _jobs[name] = {"state": "queued", "next": state, "at": time.time()}
        _queue.append((name, state, args))
    else:
        _running = True
        _jobs[name] = {"state": state, "at": time.time()}
        threading.Thread(target=_drain, args=(name, state, args), daemon=True).start()


def _begin(name: str, state: str, args: list[str]) -> dict[str, Any]:
    if not ready():
        raise ValueError("this host cannot start temporary hosts (DECK_TEMP_HOST_CMD is not set)")
    with _lock:
        _enqueue_locked(name, state, args)
    return {"ok": True, "name": name}


def _hours(hours: Any) -> str:
    if isinstance(hours, bool) or not isinstance(hours, (int, float)) or not math.isfinite(hours) or not 0 < hours <= MAX_HOURS:
        raise ValueError(f"hours must be above 0 and at most {MAX_HOURS}")
    return f"{hours:g}"


def start(hours: Any, *, keep: bool = False) -> dict[str, Any]:
    if not ready():
        raise ValueError("this host cannot start temporary hosts (DECK_TEMP_HOST_CMD is not set)")
    span = _hours(hours)
    live = set(temp_hosts.live())
    with _lock:
        base = time.strftime("spot-%m%d-%H%M%S")
        name, n = base, 2
        taken = live | {k for k, j in _jobs.items() if j["state"] != "failed"}
        while name in taken:
            name = f"{base}-{n}"
            n += 1
        _enqueue_locked(name, "starting", _command("up", name, "--hours", span, *(["--keep"] if keep else [])))
    return {"ok": True, "name": name}


def resume(name: str, hours: Any) -> dict[str, Any]:
    span = _hours(hours)
    if name not in {k["name"] for k in _kept}:
        raise ValueError(f"{name} is not a stopped temporary host")
    return _begin(name, "resuming", _command("resume", name, "--hours", span))


def power_off(name: str, known: set[str]) -> dict[str, Any]:
    """Stop a running temporary host and keep its disk. The page has asked about open chats, hence --force."""
    if name not in known:
        raise ValueError(f"{name} is not a running temporary host")
    return _begin(name, "stopping", _command("stop", name, "--force"))


def stop(name: str, known: set[str]) -> dict[str, Any]:
    """Delete a temporary host, running or stopped, with its disk. The page has asked about open chats, hence --force."""
    if name not in known and name not in {k["name"] for k in _kept}:
        raise ValueError(f"{name} is not a temporary host")
    return _begin(name, "deleting", _command("down", name, "--force"))


def ended(seen: dict[str, int], now: float) -> list[str]:
    """Names whose last known end time has passed. `seen` is updated from the live list, so an extension counts."""
    seen.update({n: h["expires"] for n, h in temp_hosts.live().items()})
    over = [n for n, end in seen.items() if end <= now]
    for n in over:
        del seen[n]
    return over


async def reap_loop(_app: Any) -> None:
    """A temporary host stops itself at its end time; this checks that it did, hourly and soon after each end."""
    if not ready():
        return
    seen: dict[str, int] = {}
    over: list[str] = []
    due = time.monotonic() + 60
    while True:
        await asyncio.sleep(30)
        try:
            if new := ended(seen, time.time() - 120):
                over += new
                due = 0.0
            if time.monotonic() < due:
                continue
            due = time.monotonic() + REAP_EVERY
            busy = {j["name"] for j in jobs() if j["state"] != "failed"}
            pending = [n for n in over if n in busy]
            r = await asyncio.to_thread(_run, "reap", *(n for n in over if n not in busy))
            await asyncio.to_thread(refresh_kept)
            if out := (r.stdout + r.stderr).strip():
                print(f"temporary hosts: {out[-600:]}", flush=True)
            if r.returncode == 0:
                over = pending
            if over or r.returncode:
                due = time.monotonic() + 300
        except (OSError, subprocess.SubprocessError) as e:
            due = time.monotonic() + 300
            print(f"temporary hosts: {e}", flush=True)
