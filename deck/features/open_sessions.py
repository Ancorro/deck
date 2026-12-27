"""Remember which sessions are open, so they come back after a restart."""
import contextlib
import copy
import ctypes
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, cast

from ..agents import bridges
from ..core import config, store

_OPEN_CACHE: store.FileCache[dict[str, Any]] = store.FileCache()
_boot_id_val: str | None = None


lock = threading.Lock()
_shell_missing: dict[str, float] = {}
_SHELL_GRACE_S = 5.0


def _open_sessions_path() -> Path:
    return config.DATA / "open-sessions.json"


def _compute_boot_id() -> str:
    if sys.platform.startswith("linux"):
        with contextlib.suppress(OSError):
            bid = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
            if bid:
                return f"id:{bid}"
    if sys.platform == "win32":
        with contextlib.suppress(AttributeError, OSError):
            get_ticks = cast(Any, ctypes.windll).kernel32.GetTickCount64
            get_ticks.restype = ctypes.c_uint64
            return f"ts:{int(time.time() - int(get_ticks()) / 1000)}"
    if sys.platform == "darwin":
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=3).stdout
            if m := re.search(r"sec\s*=\s*(\d+)", out):
                return f"ts:{m.group(1)}"
    return ""


def boot_id() -> str:
    global _boot_id_val
    if _boot_id_val is None:
        _boot_id_val = _compute_boot_id()
    return _boot_id_val


def same_boot(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    if a.startswith("ts:") and b.startswith("ts:"):
        with contextlib.suppress(ValueError):
            return abs(int(a[3:]) - int(b[3:])) <= 120
    return False


def read() -> dict[str, Any]:
    return _OPEN_CACHE.get(_open_sessions_path(), store.read_dict, clone=copy.deepcopy)


def write(data: dict[str, Any]) -> None:
    p = _open_sessions_path()
    store.write_json(p, data, indent=None, trailing_newline=False)
    _OPEN_CACHE.set(p, data, clone=copy.deepcopy)


def _merge_open_shells(rows: list[dict[str, Any]], prev_shells: list[dict[str, Any]], now: float) -> list[dict[str, str]]:
    live: dict[str, dict[str, str]] = {}
    for row in rows:
        name = str(row.get("name") or "")
        if not row.get("chat") and row.get("type") == "terminal" and row.get("running") and name.startswith(config.PREFIX):
            _shell_missing.pop(name, None)
            live[name] = {
                "name": name, "label": str(row.get("label") or name),
                "cwd": str(row.get("folder") or ""), "title": str(row.get("title") or ""),
                "project": str(row.get("project") or ""),
            }
    for sh in prev_shells:
        name = str(sh.get("name") or "")
        if not name or name in live:
            continue
        since = _shell_missing.setdefault(name, now)
        if now - since < _SHELL_GRACE_S:
            live[name] = {k: str(sh.get(k) or "") for k in ("name", "label", "cwd", "title", "project")}
        else:
            _shell_missing.pop(name, None)
    return [live[k] for k in sorted(live)]


def record(rows: list[dict[str, Any]]) -> None:
    with lock:
        prev = read()
        cur_boot = boot_id() or str(prev.get("boot") or "")
        chats = {str(r["name"]) for r in rows if r.get("chat") and r.get("running") and r.get("name")}
        row_names = {str(r["name"]) for r in rows if r.get("name")}
        for n in cast(list[Any], prev.get("chats") or []):
            if isinstance(n, str) and n not in row_names and bridges.exists(n) and bridges.exit_code(n) is None:
                chats.add(n)
        prev_shells = store.dict_list(prev.get("shells"))
        shells = _merge_open_shells(rows, prev_shells, time.time())
        nxt = {"boot": cur_boot, "chats": sorted(chats), "shells": shells}
        if nxt != prev:
            write(nxt)


def forget(name: str) -> None:
    with lock:
        _shell_missing.pop(name, None)
        prev = read()
        if not prev:
            return
        prev_chats = cast(list[Any], prev.get("chats") or [])
        prev_shells = store.dict_list(prev.get("shells"))
        chats = [c for c in prev_chats if c != name]
        shells = [s for s in prev_shells if s.get("name") != name]
        if len(chats) != len(prev_chats) or len(shells) != len(prev_shells):
            write({**prev, "chats": chats, "shells": shells})
