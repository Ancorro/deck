"""The bridge's entry point: start the agent's adapter in this pane and run it until it exits; `hook` and
`statusline` are what Claude Code's hooks call."""
import os
import sys
import threading
import time
from pathlib import Path

from . import util
from .acp import Acp
from .agy import Agy
from .bridge import Bridge
from .claude import Claude
from .codex import Codex
from .hooks import hook_main, statusline_main
from .opencode import OpenCode
from .pi import Pi
from .util import WINDOWS

LOCK_ENV = "DECK_BRIDGE_LOCK"  # deck/bridges.py: set when Deck runs the bridge detached

ADAPTERS = {"pi": Pi, "claude": Claude, "codex": Codex, "opencode": OpenCode, "agy": Agy, "acp": Acp}


def main(argv: list[str]) -> int:
    if argv[:1] == ["hook"]:
        return hook_main(*argv[1:3])
    if argv[:1] == ["statusline"]:
        return statusline_main(*argv[1:3])
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    _lock = hold_lock() if os.environ.get(LOCK_ENV) else None  # held till this process ends
    util.windows_env()
    agent, folder, session, resume, first = argv[:5]
    args = argv[argv.index("--") + 1:] if "--" in argv else []
    b = Bridge(folder, session)
    import platform
    host = os.environ.get("DECK_HOST_NAME") or platform.node()  # as deck.config names this node (the bridge runs on its own)
    b.save(agent=agent, folder=os.getcwd(), host=host)  # a takeover from the state copy when this node is down (deck/site.py)
    b.emit({"t": "clear", "log": time.time_ns()})  # this log's id: a page reconnecting to it carries on (api/chat.py)
    cur = []  # the running adapter (replaced by /resume and /new)
    cur_lock = threading.RLock()
    try:
        # Restart continues this chat's own conversation; the folder's newest only for a chat with no state yet
        # (one /new left empty has none to continue, and "newest" could be another live session's)
        cur.append(ADAPTERS[agent](b, args, resume == "1" and (bool(b.prev_resume) or not b.started_before), os.getcwd()))
    except SystemExit as e:  # the agent isn't installed
        b.note(str(e), err=True)
        b.state("failed")
        write_exit(1)
        return 1

    def end() -> None:
        """This bridge goes (its pane closed, or Deck asked it to): with its agent, and before it writes another line
        to a log that a restart's new bridge may already own."""
        with b.lock:
            b.closed = True
        with cur_lock:
            adapter = cur[-1]
        adapter.kill()
        write_exit(0)
        os._exit(0)

    def pump():
        for c in b.commands():
            if c.get("t") == "quit":  # deck/bridges.py stop: Kill, Restart, Move host
                end()
            try:
                with cur_lock:
                    adapter = cur[-1]
                adapter.handle(c)
            except (OSError, ValueError) as e:
                b.note(f"Couldn't send that: {e}", err=True)

    threading.Thread(target=pump, daemon=True).start()
    while True:
        with cur_lock:
            adapter = cur[-1]
        code = adapter.run(first)
        if b.switch_to is None:
            break
        # /resume or /new: the same agent again, on the chosen conversation (the page starts over at "clear")
        adapter.kill()
        b.prev_resume, b.switch_to, first = b.switch_to, None, getattr(b, "next_first", "")
        b.next_first = ""
        with b.lock:
            b.waiting.clear()
            b.out.flush()
            b.out.close()
            b.out = open(b.out_path, "w", encoding="utf-8")
        b.save(resume=b.prev_resume, preview="", name="")
        b.emit({"t": "clear", "log": time.time_ns()})
        nxt = ADAPTERS[agent](b, args, bool(b.prev_resume), os.getcwd())
        with cur_lock:
            cur[0] = nxt
    b.note(f"{agent} exited ({code})", err=bool(code))
    b.state("done" if code == 0 else "failed")
    write_exit(code)
    return code


def hold_lock():
    """Hold this chat's lock while the bridge runs: Deck lists it as running while the lock is held (deck/bridges.py
    alive), and the OS frees it when this process ends, however it ends. The open file is kept for that."""
    f = open(os.environ[LOCK_ENV], "a+b")
    if WINDOWS:
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)  # raises if another bridge holds it: two would share the log
    else:
        import fcntl
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    return f


def write_exit(code: int) -> None:
    """A detached bridge's exit code, beside its lock (deck/bridges.py exit_code): done or failed in the tab."""
    if path := os.environ.get(LOCK_ENV):
        try:
            Path(path).with_suffix(".exit").write_text(str(code))
        except OSError:
            pass

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
