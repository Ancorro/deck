import copy
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, cast

from ..core import config, store

_lock = threading.RLock()
_META_CACHE: store.PathCache[dict[str, Any]] = store.PathCache()

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

LOCK_ENV = "DECK_BRIDGE_LOCK"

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


def valid_session_name(name: object) -> bool:
    return (isinstance(name, str) and bool(name) and len(name) <= 200 and not name.startswith(".")
            and not any(c in name for c in ("/", "\\", "..", "\x00")))


def chat_command(name: str, cmd: dict[str, Any]) -> None:
    if not valid_session_name(name):
        raise ValueError("invalid session name")
    config.CHAT_DIR.mkdir(parents=True, exist_ok=True)
    with open(config.CHAT_DIR / f"{name}.in.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(cmd, ensure_ascii=False) + "\n")


def folder() -> Path:
    return config.DATA / "bridges"


def _path(name: str, ext: str) -> Path:
    return folder() / f"{name}{ext}"


def exists(name: str) -> bool:
    return valid_session_name(name) and _path(name, ".json").is_file()


def names() -> list[str]:
    d = folder()
    try:
        return sorted(e.name[:-5] for e in os.scandir(d) if e.name.endswith(".json") and e.is_file())
    except FileNotFoundError:
        return []


def meta(name: str) -> dict[str, Any]:
    return _META_CACHE.get(_path(name, ".json"), store.read_dict, clone=copy.deepcopy)


def _save_meta(p: Path, m: dict[str, Any]) -> None:
    store.write_json(p, m, indent=None, trailing_newline=False)
    _META_CACHE.set(p, m, clone=copy.deepcopy)


def update(name: str, **fields: Any) -> None:
    p = _path(name, ".json")
    with _lock:
        m = meta(name)
        if not m:
            return
        for k, v in fields.items():
            if v is None:
                m.pop(k, None)
            else:
                m[k] = v
        _save_meta(p, m)


def alive(name: str) -> bool:
    p = _path(name, ".lock")
    if not p.is_file():
        return False
    try:
        f = open(p, "r+b")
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
    argv, extra = split_env(argv)
    folder().mkdir(parents=True, exist_ok=True)
    _path(name, ".exit").unlink(missing_ok=True)
    env = {**os.environ, **extra, "DECK_SESSION": "1", "DECK_SESSION_NAME": name, LOCK_ENV: str(_path(name, ".lock")),
           "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}
    for k in ("TMUX", "TMUX_PANE", "MSYS"):
        env.pop(k, None)
    log_path = _path(name, ".log")
    if sys.platform != "win32" and os.path.exists("/bin/sh"):
        r = subprocess.run(
            ["/bin/sh", "-c", 'log=$1; shift; "$@" </dev/null >>"$log" 2>&1 & echo $!', "_", str(log_path), *argv],
            cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
            timeout=30, start_new_session=True,
        )
    else:
        payload = json.dumps({"argv": argv, "log": str(log_path)})
        r = subprocess.run([base_python(), "-c", LAUNCHER], cwd=cwd, env=env, input=payload,
                           capture_output=True, text=True, encoding="utf-8", timeout=30, **config.OWN_CONSOLE)
    try:
        return int(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise OSError(f"couldn't start the chat: {(r.stderr or r.stdout).strip()[-500:]}") from None


def start(name: str, argv: list[str], cwd: str, **fields: Any) -> None:
    folder().mkdir(parents=True, exist_ok=True)
    p = _path(name, ".json")
    m = {"name": name, "cwd": cwd, "argv": argv, "created": int(time.time()), "starting": True, **fields}
    with _lock:
        _save_meta(p, m)
    try:
        update(name, pid=spawn(name, argv, cwd), starting=None)
    except OSError:
        with _lock:
            p.unlink(missing_ok=True)
            _META_CACHE.invalidate(p)
        raise


def starting(name: str) -> bool:
    m = meta(name)
    started = max(int(m.get("created") or 0), int(m.get("spawned") or 0))
    return bool(m.get("starting") or m.get("pid")) and exit_code(name) is None and time.time() - started < 15


def stop(name: str, wait: float = 5.0) -> None:
    end = time.time() + 15
    while not alive(name) and starting(name) and time.time() < end:
        time.sleep(0.1)
    if not alive(name):
        return
    m = meta(name)
    pid = int(m.get("pid") or 0)
    argv = cast(list[Any], m.get("argv") or [])
    is_wsl = bool(m.get("wsl")) or (len(argv) > 2 and str(argv[2]).lower() == "wsl")
    chat_command(name, {"t": "quit", **({"pid": pid} if pid and not is_wsl else {})})
    end = time.time() + wait
    while time.time() < end and alive(name):
        time.sleep(0.1)
    pid = int(meta(name).get("pid") or pid or 0)
    if alive(name) and pid:
        store.kill_tree(pid, still_alive=lambda: alive(name))


def remove(name: str) -> None:
    stop(name)
    _META_CACHE.invalidate(_path(name, ".json"))
    for ext in (".json", ".lock", ".exit", ".log", ".json.tmp"):
        for _ in range(50):
            try:
                with _lock:
                    _path(name, ext).unlink(missing_ok=True)
                break
            except PermissionError:
                time.sleep(0.1)


def log_tail(name: str, limit: int = 4000) -> str:
    return store.read_tail(_path(name, ".log"), limit) or ""


def base_python() -> str:
    base = str(getattr(sys, "_base_executable", "") or "")
    return base if base and os.path.isfile(base) else sys.executable or shutil.which("python3") or "python3"
