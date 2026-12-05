"""What every adapter needs: the platform, finding an agent's program, reading its JSONL, the pane's own transcript."""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path

WINDOWS = sys.platform == "win32"
SUBPROCESS_KW = {"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {}
REPO = Path(__file__).resolve().parents[2]  # the checkout: deck/bridge/util.py -> deck -> repo
SCRIPT = REPO / "deck" / "chat_bridge.py"  # what panes and Claude's hooks run, by path
OUT_LIMIT = 4000  # characters of tool output kept per call


def resolve(cmd: str) -> list[str]:
    """argv for a CLI. Windows: npm-style .cmd shims run via node/exe directly."""
    from deck.agents import find_binary
    path = find_binary(cmd)
    if not path:
        raise SystemExit(f"{cmd} not found")
    if WINDOWS and path.lower().endswith(".cmd"):
        m = re.search(r'%~?dp0%?\\?([^"%\r\n]+?\.(js|exe))\b', Path(path).read_text(errors="replace"))
        if m:
            target = str(Path(path).parent / m.group(1))
            return [shutil.which("node") or "node", target] if m.group(2) == "js" else [target]
    return [path]


def show(text: str) -> None:
    """The pane's own view: a plain transcript."""
    sys.stdout.write(text)
    sys.stdout.flush()


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text")


def jsonl(stream):
    """Records from a JSONL pipe, split on LF only (JSON strings may hold U+2028)."""
    buf = b""
    while chunk := stream.read1(65536):
        buf += chunk
        *lines, buf = buf.split(b"\n")
        for line in lines:
            try:
                yield json.loads(line)
            except ValueError:
                pass
    if buf.strip():
        try:
            yield json.loads(buf)
        except ValueError:
            pass


def kill_tree(p) -> None:
    if p is None or p.poll() is not None:
        return
    if WINDOWS:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, **SUBPROCESS_KW)
        return
    pgid = None
    try:
        cand = os.getpgid(p.pid)
        if cand != os.getpgid(0):
            pgid = cand
    except OSError:
        pgid = None
    try:
        os.killpg(pgid, signal.SIGTERM) if pgid else p.terminate()
    except OSError:
        return
    try:
        p.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(pgid, signal.SIGKILL) if pgid else p.kill()
        except OSError:
            pass
        try:
            p.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass


def start_stderr_collector(stream) -> tuple[list[bytes], threading.Thread | None]:
    """Drain a subprocess stderr pipe on a daemon thread so OS pipe buffers never deadlock stdout reads."""
    chunks: list[bytes] = []
    if stream is None:
        return chunks, None

    def drain() -> None:
        try:
            while chunk := stream.read(4096):
                chunks.append(chunk)
        except (OSError, ValueError):
            pass

    t = threading.Thread(target=drain, daemon=True)
    t.start()
    return chunks, t


def finish_stderr_collector(chunks: list[bytes], thread: threading.Thread | None) -> str:
    if thread is not None:
        thread.join(timeout=2)
    return b"".join(chunks).decode("utf-8", "replace").strip()


def windows_env() -> None:
    """A native program in an MSYS tmux pane gets HOME but not USERPROFILE or APPDATA."""
    home = os.environ.get("HOME", "")
    if not WINDOWS or not re.match(r"^[A-Za-z]:", home):
        return
    os.environ.setdefault("USERPROFILE", home)
    os.environ.setdefault("HOMEDRIVE", home[:2])
    os.environ.setdefault("HOMEPATH", home[2:])
    os.environ.setdefault("APPDATA", os.path.join(home, "AppData", "Roaming"))
    os.environ.setdefault("LOCALAPPDATA", os.path.join(home, "AppData", "Local"))
