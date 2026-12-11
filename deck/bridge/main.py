"""The bridge's entry point: start the agent's adapter in this pane and run it until it exits; `hook` and
`statusline` are what Claude Code's hooks call."""
import os
import platform
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import IO

from . import util
from .acp import Acp
from .adapter import Adapter
from .agy import Agy
from .bridge import Bridge
from .claude import Claude
from .codex import Codex
from .hooks import hook_main, statusline_main
from .opencode import OpenCode
from .pi import Pi
from .protocol import Clear, Quit

LOCK_ENV = "DECK_BRIDGE_LOCK"  # deck/bridges.py: set when Deck runs the bridge detached

ADAPTERS: dict[str, type[Adapter]] = {
    "pi": Pi, "claude": Claude, "codex": Codex, "opencode": OpenCode, "agy": Agy, "acp": Acp,
}
_CONV_FLAGS = {"--deck-context", "--append-system-prompt-file", "--computer-mcp", "-e"}


def _win_to_wsl(path: str) -> str:
    """Convert a Windows drive path (C:\\foo\\bar or C:/foo/bar) to a WSL /mnt/<drive>/... path."""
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
    """Windows-side proxy for a WSL chat bridge: holds the Windows bridge lock and runs chat_bridge.py inside WSL."""
    lock_path = os.environ.get(LOCK_ENV)
    _lock = hold_lock() if lock_path else None
    if "--" not in argv:
        write_exit(2, lock_path)
        return 2
    sep = argv.index("--")
    chat_dir, session, wsl_cwd = argv[:3]
    rest = argv[sep + 1:]
    if len(rest) < 3:
        write_exit(2, lock_path)
        return 2
    agent, resume, first = rest[:3]
    extra = _convert_wsl_args(rest[rest.index("--") + 1:] if "--" in rest[3:] else [])
    wsl_bridge = _win_to_wsl(str(Path(__file__).resolve().parent.parent / "chat_bridge.py"))
    # Run the real chat_bridge.py inside WSL login bash so Linux tools, Docker, rv-claude, and WSL paths work natively.
    script = (
        'set -e; '
        'dir="$1"; bridge="$2"; agent="$3"; chat_dir="$4"; session="$5"; resume="$6"; first="$7"; shift 7; '
        'case "$dir" in "~") dir="$HOME" ;; "~/"*) dir="$HOME/${dir#~/}" ;; esac; '
        'cd "$dir"; '
        'for v in $(compgen -v DECK_ 2>/dev/null || true); do unset "$v"; done; '
        'exec python3 "$bridge" "$agent" "$chat_dir" "$session" "$resume" "$first" -- "$@"'
    )
    env = {k: v for k, v in os.environ.items() if k != "WSLENV" and not k.startswith("DECK_")}
    wsl_exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "wsl.exe")
    if not os.path.exists(wsl_exe):
        wsl_exe = "wsl.exe"
    r = subprocess.run(
        [wsl_exe, "-e", "bash", "-lc", script, "_", wsl_cwd, wsl_bridge, agent, _win_to_wsl(chat_dir),
         session, resume, first, *extra],
        env=env,
    )
    write_exit(r.returncode, lock_path)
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


def _start_adapter(agent: str, b: Bridge, args: list[str], resume: bool) -> Adapter | None:
    try:
        return ADAPTERS[agent](b, args, resume, os.getcwd())
    except SystemExit as e:  # the agent isn't installed
        b.note(str(e), err=True)
        b.state("failed")
        return None


def main(argv: list[str]) -> int:
    match argv[:1]:
        case ["hook"]:
            return hook_main(*argv[1:3])
        case ["statusline"]:
            return statusline_main(*argv[1:3])
        case ["wsl"]:
            return wsl_main(argv[1:])
        case _:
            pass
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    lock_path = os.environ.get(LOCK_ENV)
    _lock = hold_lock() if lock_path else None  # held till this process ends
    util.windows_env()
    # Importing deck.config (claude.py, pi.py) sets the server's MSYS=noglob in this process again, after
    # bridges.spawn removed it; the agent's Git Bash then splits quoted arguments wrong and Bash tool calls fail
    os.environ.pop("MSYS", None)
    agent, folder, session, resume, first = argv[:5]
    raw_args = list(argv[argv.index("--") + 1:]) if "--" in argv else []
    clean, custom_bin, args = _parse_bridge_flags(raw_args)
    b = Bridge(folder, session)
    b.clean, b.custom_bin = clean, custom_bin
    host = os.environ.get("DECK_HOST_NAME") or platform.node()  # as deck.config names this node (the bridge runs on its own)
    if clean:
        for k in [k for k in os.environ if k.startswith("DECK_")]:
            os.environ.pop(k, None)
    b.save(agent=agent, folder=os.getcwd(), host=host)  # a takeover from the state copy when this node is down (deck/site.py)
    b.emit(Clear(time.time_ns()))  # this log's id: a page reconnecting to it carries on (api/terminal.py)
    # Restart continues this chat's own conversation; the folder's newest only for a chat with no state yet
    # (one /new left empty has none to continue, and "newest" could be another live session's)
    first_adapter = _start_adapter(agent, b, args, resume == "1" and (bool(b.prev_resume) or not b.started_before))
    if first_adapter is None:
        write_exit(1, lock_path)
        return 1
    code = _run_loop(agent, b, args, first_adapter, first, lock_path)
    write_exit(code, lock_path)
    return code


def _pump_commands(b: Bridge, cur: list[Adapter], cur_lock: threading.RLock, lock_path: str | None) -> None:
    for c in b.commands():
        if isinstance(c, Quit):  # deck/bridges.py stop: Kill, Restart, Move host
            if c.pid is None or c.pid == os.getpid():
                with b.lock:
                    b.closed = True
                with cur_lock:
                    a = cur[-1]
                a.kill()
                write_exit(0, lock_path)
                os._exit(0)
            continue
        try:
            with cur_lock:
                a = cur[-1]
            a.handle(c)
        except (OSError, ValueError) as e:
            b.note(f"Couldn't send that: {e}", err=True)


def _run_loop(agent: str, b: Bridge, args: list[str], adapter: Adapter, first: str, lock_path: str | None) -> int:
    cur = [adapter]  # the running adapter (replaced by /resume and /new)
    cur_lock = threading.RLock()
    threading.Thread(target=_pump_commands, args=(b, cur, cur_lock, lock_path), daemon=True).start()
    while True:
        with cur_lock:
            a = cur[-1]
        try:
            code = a.run(first)
        except SystemExit as e:
            b.note(str(e), err=True)
            b.state("failed")
            return 1
        target = b.switch_to
        if target is None:
            break
        # /resume or /new: the same agent again, on the chosen conversation (the page starts over at "clear")
        a.kill()
        b.prev_resume, b.switch_to, first = target, None, ""
        b.save(resume=b.prev_resume, preview="", name="")
        b.new_log()
        nxt = ADAPTERS[agent](b, args, bool(b.prev_resume), os.getcwd())
        with cur_lock:
            cur[0] = nxt
    b.note(f"{agent} exited ({code})", err=bool(code))
    b.state("done" if code == 0 else "failed")
    return code


def hold_lock() -> IO[bytes]:
    """Hold this chat's lock while the bridge runs: Deck lists it as running while the lock is held (deck/bridges.py
    alive), and the OS frees it when this process ends, however it ends. The open file is kept for that."""
    f = open(os.environ[LOCK_ENV], "a+b")
    if sys.platform == "win32":
        import msvcrt  # noqa: PLC0415
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)  # raises if another bridge holds it: two would share the log
    else:
        import fcntl  # noqa: PLC0415
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    return f


def write_exit(code: int, lock_path: str | None = None) -> None:
    """A detached bridge's exit code, beside its lock (deck/bridges.py exit_code): done or failed in the tab."""
    if path := (lock_path or os.environ.get(LOCK_ENV)):
        try:
            Path(path).with_suffix(".exit").write_text(str(code))
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
