from __future__ import annotations

import http.client
import importlib
import os
import platform
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, cast

from .protocol import Clear, Quit

if TYPE_CHECKING:
    from .adapter import Adapter
    from .bridge import Bridge

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

LOCK_ENV = "DECK_BRIDGE_LOCK"
_ADAPTER_SPECS: dict[str, tuple[str, str]] = {
    "pi": (".pi", "Pi"),
    "claude": (".claude", "Claude"),
    "codex": (".codex", "Codex"),
    "opencode": (".opencode", "OpenCode"),
    "agy": (".agy", "Agy"),
    "acp": (".acp", "Acp"),
}
ADAPTERS: dict[str, type[Adapter]] = {}
_CONV_FLAGS = {"--deck-context", "--mcp-config", "--computer-mcp", "-e"}
_WSL_KEEP_ENV = {"DECK_PORT", "DECK_HOST_NAME", "DECK_SESSION_NAME", "DECK_ACP_CMD", "DECK_SAMPLING", "DECK_SAMPLING_SKIP"}
_WSL_PATH_ENV = {"DECK_SAMPLING", "DECK_SAMPLING_SKIP"}


def _resolve_adapter(agent: str) -> type[Adapter]:
    if cls := ADAPTERS.get(agent):
        return cls
    mod_name, cls_name = _ADAPTER_SPECS[agent]
    mod = importlib.import_module(mod_name, __package__)
    cls = cast(type["Adapter"], getattr(mod, cls_name))
    ADAPTERS[agent] = cls
    return cls


def _win_to_wsl(path: str) -> str:
    p = path.replace("\\", "/")
    m = re.match(r"^([A-Za-z]):/(.*)$", p)
    return f"/mnt/{m.group(1).lower()}/{m.group(2)}" if m else p


def _convert_wsl_args(extra: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(extra):
        tok = extra[i]
        out.append(tok)
        if tok in _CONV_FLAGS and i + 1 < len(extra):
            out.append(_win_to_wsl(extra[i + 1]))
            i += 2
        else:
            i += 1
    return out


def wsl_main(argv: list[str]) -> int:
    _lock = hold_lock() if LOCK_ENV in os.environ else None
    rest = argv[argv.index("--") + 1:] if "--" in argv else []
    if len(rest) < 3:
        write_exit(2)
        return 2
    chat_dir, session, wsl_cwd = argv[:3]
    agent, resume, first = rest[:3]
    extra = _convert_wsl_args(rest[rest.index("--") + 1:] if "--" in rest[3:] else [])
    wsl_bridge = _win_to_wsl(str(Path(__file__).resolve().parent.parent / "chat_bridge.py"))
    script = (
        'set -e; '
        'dir="$1"; bridge="$2"; agent="$3"; chat_dir="$4"; session="$5"; resume="$6"; first="$7"; shift 7; '
        'case "$dir" in "~") dir="$HOME" ;; "~/"*) dir="$HOME/${dir#??}" ;; esac; '
        'cd "$dir"; '
        'unset DECK_BRIDGE_LOCK; '
        'exec python3 "$bridge" "$agent" "$chat_dir" "$session" "$resume" "$first" -- "$@"'
    )
    env = {k: v for k, v in os.environ.items()
           if k != "WSLENV" and (not k.startswith("DECK_") or k in _WSL_KEEP_ENV)}
    if wslenv := [f"{k}/{'pu' if k in _WSL_PATH_ENV else 'u'}" for k in sorted(_WSL_KEEP_ENV) if k in env]:
        env["WSLENV"] = ":".join(wslenv)
    wsl_exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "wsl.exe")
    if not os.path.exists(wsl_exe):
        wsl_exe = "wsl.exe"
    r = subprocess.run(
        [wsl_exe, "-e", "bash", "-lc", script, "_", wsl_cwd, wsl_bridge, agent, _win_to_wsl(chat_dir),
         session, resume, first, *extra],
        env=env,
    )
    write_exit(r.returncode)
    return r.returncode


def _parse_bridge_flags(args: list[str]) -> tuple[bool, str, list[str]]:
    clean, custom_bin, filtered = False, "", list[str]()
    i = 0
    while i < len(args):
        if args[i] == "--clean":
            clean = True
            i += 1
        elif args[i] == "--bin" and i + 1 < len(args):
            custom_bin = args[i + 1]
            i += 2
        else:
            filtered.append(args[i])
            i += 1
    return clean, custom_bin, filtered


def main(argv: list[str], take_checkpoint: Callable[[str, str], Any] | None = None) -> int:
    match argv[:1]:
        case ["wsl"]:
            return wsl_main(argv[1:])
        case _:
            pass
    bridge_mod = importlib.import_module(".bridge", __package__)
    util_mod = importlib.import_module(".util", __package__)
    if reconfigure := getattr(sys.stdout, "reconfigure", None):
        reconfigure(encoding="utf-8", errors="replace")
    _lock = hold_lock() if LOCK_ENV in os.environ else None
    util_mod.windows_env()
    os.environ.pop("MSYS", None)
    agent, folder, session, resume, first = argv[:5]
    raw_args = list(argv[argv.index("--") + 1:]) if "--" in argv else []
    clean, custom_bin, args = _parse_bridge_flags(raw_args)
    b: Bridge = bridge_mod.Bridge(folder, session)
    b.clean, b.custom_bin, b.take_checkpoint = clean, custom_bin, take_checkpoint
    host = os.environ.get("DECK_HOST_NAME") or platform.node()
    if clean:
        for k in [k for k in os.environ if k.startswith("DECK_")]:
            os.environ.pop(k, None)
    b.save(agent=agent, folder=os.getcwd(), host=host)
    b.emit(Clear(time.time_ns()))
    if b.swap_note:
        b.note(b.swap_note)
        b.swap_note = ""
    code = _run_loop(agent, b, args, resume == "1" and (bool(b.prev_resume) or not b.started_before), first)
    write_exit(code)
    return code


def _pump_commands(b: Bridge, cur: list[Adapter]) -> None:
    for c in b.commands():
        if isinstance(c, Quit):
            if c.pid is None or c.pid == os.getpid():
                with b.lock:
                    b.closed = True
                cur[0].kill()
                write_exit(0)
                os._exit(0)
            continue
        try:
            cur[0].handle(c)
        except (OSError, ValueError, RuntimeError, LookupError, TypeError, http.client.HTTPException) as e:
            b.note(f"Couldn't send that: {e}", err=True)


def _install_shutdown_handler(b: Bridge, cur: list[Adapter]) -> None:
    sig = getattr(signal, "SIGTERM", None)
    if sig is None or threading.current_thread() is not threading.main_thread():
        return

    def _on_term(_signum: int, _frame: Any) -> None:
        with b.lock:
            b.closed = True
        if cur:
            cur[0].kill()
        os._exit(0)

    signal.signal(sig, _on_term)


def _run_loop(agent: str, b: Bridge, args: list[str], resume: bool, first: str) -> int:
    cur: list[Adapter] = []
    _install_shutdown_handler(b, cur)
    while True:
        try:
            cls = _resolve_adapter(agent)
            a = cls(b, args, resume, os.getcwd())
            if not cur:
                cur.append(a)
                threading.Thread(target=_pump_commands, args=(b, cur), daemon=True).start()
            cur[0] = a
            code = a.run(first)
        except SystemExit as e:
            b.note(str(e), err=True)
            b.state("failed")
            return 1
        if b.switch_to is None:
            break
        a.kill()
        b.prev_resume, b.switch_to, first = b.switch_to, None, ""
        resume = bool(b.prev_resume)
        b.save(resume=b.prev_resume, preview="", name="")
        b.new_log()
    b.note(f"{agent} exited ({code})", err=bool(code))
    b.state("done" if code == 0 else "failed")
    return code


def hold_lock() -> IO[bytes]:
    f = open(os.environ[LOCK_ENV], "a+b")
    if sys.platform == "win32":
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    return f


def write_exit(code: int) -> None:
    if path := os.environ.get(LOCK_ENV):
        try:
            Path(path).with_suffix(".exit").write_text(str(code))
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
