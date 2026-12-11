"""Chat sessions without tmux: each agent chat's bridge (deck/chat_bridge.py) runs detached from the server so it
outlives a server restart or update, tracked in DATA/bridges/<session>.{json,lock,exit,log}."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, cast

from . import config, sessions, store

_lock = threading.RLock()

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

# A bridge started here: its lock, which it holds while it runs (deck/bridge/main.py hold_lock)
LOCK_ENV = "DECK_BRIDGE_LOCK"

# What spawn runs: read payload from stdin as JSON (avoids Windows's 32 KiB CreateProcess limit and hides prompts
# from process listings), start the bridge detached, and print its pid.
LAUNCHER = r'''
import json, subprocess, sys
a = json.load(sys.stdin)
with open(a["log"], "ab") as log:
    kw = dict(stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, close_fds=True)
    if sys.platform == "win32":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            p = subprocess.Popen(a["argv"], creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kw)
        except OSError:
            p = subprocess.Popen(a["argv"], creationflags=flags, **kw)
    else:
        p = subprocess.Popen(a["argv"], start_new_session=True, **kw)
print(p.pid)
'''


def folder() -> Path:
    return config.DATA / "bridges"


def _path(name: str, ext: str) -> Path:
    return folder() / f"{name}{ext}"


def exists(name: str) -> bool:
    return (bool(name) and len(name) <= 200 and not name.startswith(".")
            and not any(c in name for c in ("/", "\\", "..", "\x00"))
            and _path(name, ".json").exists())


def names() -> list[str]:
    d = folder()
    return sorted(p.name[:-len(".json")] for p in d.glob("*.json")) if d.exists() else []


def meta(name: str) -> dict[str, Any]:
    m = store.read_json(_path(name, ".json"), {})
    return cast(dict[str, Any], m) if isinstance(m, dict) else {}


def update(name: str, **fields: Any) -> None:
    """Set fields in its registry entry (None removes one)."""
    with _lock:
        m = meta(name)
        if not m:
            return
        for k, v in fields.items():
            if v is None:
                m.pop(k, None)
            else:
                m[k] = v
        store.write_json(_path(name, ".json"), m, indent=None, trailing_newline=False)


def alive(name: str) -> bool:
    """Its bridge is running: something holds its lock. Survives pid reuse (a pid alone would not, after a reboot)."""
    try:
        f = open(_path(name, ".lock"), "a+b")
    except OSError:
        return False
    try:
        if sys.platform == "win32":
            f.seek(0)
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return True
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            return False
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        return False
    finally:
        f.close()


def exit_code(name: str) -> int | None:
    try:
        return int(_path(name, ".exit").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def split_env(argv: list[str]) -> tuple[list[str], dict[str, str]]:
    """argv without a leading `env K=V ...` (agents.env_prefix), and those variables. Run natively, not through MSYS's
    env, which would rewrite /-looking arguments on Windows."""
    env: dict[str, str] = {}
    if argv[:1] == ["env"]:
        i = 1
        while i < len(argv) and "=" in argv[i] and not argv[i].startswith("-"):
            k, _, v = argv[i].partition("=")
            env[k] = v
            i += 1
        argv = argv[i:]
    return argv, env


def spawn(name: str, argv: list[str], cwd: str) -> int:
    """Start the bridge detached from this server; its pid. Its lock, exit code and log go in the registry folder."""
    argv, extra = split_env(argv)
    folder().mkdir(parents=True, exist_ok=True)
    _path(name, ".exit").unlink(missing_ok=True)
    env = {**os.environ, **extra, "DECK_SESSION": "1", "DECK_SESSION_NAME": name, LOCK_ENV: str(_path(name, ".lock")),
           "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}
    # TMUX*: would claim this bridge runs in a pane. MSYS=noglob breaks Claude's Git Bash hook quoting.
    for k in ("TMUX", "TMUX_PANE", "MSYS"):
        env.pop(k, None)
    # Launcher starts the bridge and exits at once so taskkill /T on the server leaves the bridge running.
    payload = json.dumps({"argv": argv, "log": str(_path(name, ".log"))})
    r = subprocess.run([python(), "-c", LAUNCHER], cwd=cwd, env=env, input=payload,
                       capture_output=True, text=True, encoding="utf-8", timeout=30, **config.OWN_CONSOLE)
    try:
        return int(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise OSError(f"couldn't start the chat: {(r.stderr or r.stdout).strip()[-500:]}") from None


def start(name: str, argv: list[str], cwd: str, **fields: Any) -> None:
    """Register a chat and start its bridge. fields: what the session list shows (label, type, button, computer...)."""
    folder().mkdir(parents=True, exist_ok=True)
    m = {"name": name, "cwd": cwd, "argv": argv, "created": int(time.time()), "starting": True, **fields}
    with _lock:
        store.write_json(_path(name, ".json"), m, indent=None, trailing_newline=False)
    try:
        update(name, pid=spawn(name, argv, cwd), starting=None)
    except OSError:
        with _lock:
            _path(name, ".json").unlink(missing_ok=True)
        raise


def starting(name: str, *, include_swapping: bool = True) -> bool:
    """Its bridge was started in the last 15 s and has neither taken its lock nor ended (no exit code)."""
    m = meta(name)
    if include_swapping and m.get("swapping"):
        return True
    started = max(int(m.get("created") or 0), int(m.get("spawned") or 0))
    return bool(m.get("starting") or m.get("pid")) and exit_code(name) is None and time.time() - started < 15


def stop(name: str, wait: float = 5.0) -> None:
    """End its bridge (and the agent under it): quit command first, then process tree. Returns once its lock is free."""
    end = time.time() + 15
    while not alive(name) and starting(name, include_swapping=False) and time.time() < end:
        time.sleep(0.1)
    if not alive(name):
        return
    m = meta(name)
    pid = int(m.get("pid") or 0)
    argv = cast(list[Any], m.get("argv") or [])
    is_wsl = bool(m.get("wsl")) or any("wsl" in str(a).lower() for a in argv[:1])
    sessions.chat_command(name, {"t": "quit", **({"pid": pid} if pid and not is_wsl else {})})
    end = time.time() + wait
    while time.time() < end and alive(name):
        time.sleep(0.1)
    pid = int(meta(name).get("pid") or pid or 0)
    if alive(name) and pid:  # the lock is held, so this pid is still the bridge's
        store.kill_tree(pid, still_alive=lambda: alive(name))


def remove(name: str) -> None:
    """Stop it and forget it (its chat files are sessions.kill_session's)."""
    stop(name)
    # Remove .json first so the chat leaves the list; dying processes on Windows may briefly hold lock/log handles.
    for ext in (".json", ".lock", ".exit", ".log", ".json.tmp"):
        for _ in range(50):
            try:
                with _lock:
                    _path(name, ext).unlink(missing_ok=True)
                break
            except PermissionError:
                time.sleep(0.1)


def log_tail(name: str, limit: int = 4000) -> str:
    try:
        with open(_path(name, ".log"), "rb") as f:
            f.seek(max(0, f.seek(0, 2) - limit))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def python() -> str:
    """The Python a bridge runs on: the server's own (it has pywinpty on Windows)."""
    return sys.executable or shutil.which("python3") or "python3"
