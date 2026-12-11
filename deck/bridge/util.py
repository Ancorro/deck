"""What every adapter needs: the platform, finding an agent's program, reading its JSONL, writing files safely,
ending its process tree, the pane's own transcript, and shared ACP helpers."""
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import IO, Any, cast

from .. import agents  # a module import: agents imports the bridge adapters for their model lists
from .protocol import Json

WINDOWS = sys.platform == "win32"
REPO = Path(__file__).resolve().parents[2]  # the checkout: deck/bridge/util.py -> deck -> repo
SCRIPT = REPO / "deck" / "chat_bridge.py"  # what panes and Claude's hooks run, by path
OUT_LIMIT = 4000  # characters of tool output kept per call


def resolve(cmd: str) -> list[str]:
    """argv for a CLI. Windows: npm-style .cmd shims run via node/exe directly."""
    path = agents.find_binary(cmd)
    if not path:
        raise SystemExit(f"{cmd} not found")
    if WINDOWS and path.lower().endswith(".cmd"):
        m = re.search(r'%~?dp0%?\\?([^"%\r\n]+?\.(js|exe))\b', Path(path).read_text(errors="replace"))
        if m:
            target = str(Path(path).parent / m.group(1))
            return [shutil.which("node") or "node", target] if m.group(2) == "js" else [target]
    return [path]


def popen(argv: list[str], cwd: str, *, stdin: int | None = subprocess.PIPE, stdout: int | None = subprocess.PIPE,
          stderr: int | None = subprocess.PIPE, env: dict[str, str] | None = None) -> subprocess.Popen[bytes]:
    """An agent's process in its own process group (kill_tree ends it with its children)."""
    if sys.platform == "win32":
        return subprocess.Popen(argv, stdin=stdin, stdout=stdout, stderr=stderr, cwd=cwd, env=env,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    return subprocess.Popen(argv, stdin=stdin, stdout=stdout, stderr=stderr, cwd=cwd, env=env, start_new_session=True)


def run_text(argv: list[str], *, cwd: str | None = None, timeout: float = 30, check: bool = False) -> str:
    """Run a short CLI command and return its UTF-8 stdout without popping a Windows console."""
    if sys.platform == "win32":
        return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              cwd=cwd, timeout=timeout, check=check, creationflags=subprocess.CREATE_NO_WINDOW).stdout
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          cwd=cwd, timeout=timeout, check=check).stdout


def show(text: str) -> None:
    """The pane's own view: a plain transcript."""
    sys.stdout.write(text)
    sys.stdout.flush()


def text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(str(c.get("text", "")) for c in map(obj, arr(content)) if c.get("type") == "text")


def obj(x: Any) -> Json:
    """x when it is a JSON object, else an empty one: agent records are read without trusting their shape."""
    return cast(Json, x) if isinstance(x, dict) else {}


def arr(x: Any) -> list[Any]:
    return cast(list[Any], x) if isinstance(x, list) else []


def clip(out: str) -> str:
    """Tool output kept to OUT_LIMIT characters: its start and its end."""
    return out if len(out) <= OUT_LIMIT else out[:OUT_LIMIT // 2] + "\n…\n" + out[-OUT_LIMIT // 2:]


def jsonl(stream: IO[bytes]) -> Iterator[Any]:
    """Records from a JSONL pipe, split on LF only (JSON strings may hold U+2028)."""
    read = cast(Callable[[int], bytes], getattr(stream, "read1", stream.read))
    buf = b""
    while chunk := read(65536):
        buf += chunk
        *lines, buf = buf.split(b"\n")
        yield from loads(lines)
    yield from loads([buf])


def loads(lines: list[bytes]) -> Iterator[Any]:
    """The lines that are JSON, decoded; the rest (blank, cut off, a program's own chatter) skipped."""
    for line in lines:
        if line.strip():
            try:
                yield json.loads(line)
            except ValueError:
                continue


def tail_jsonl(path: Path, pos: int) -> tuple[list[Json], int]:
    """Complete JSON object lines appended to path since pos: (records, new pos)."""
    try:
        with open(path, "rb") as f:
            f.seek(pos)
            data = f.read()
    except FileNotFoundError:
        return [], pos
    if b"\n" not in data:
        return [], pos
    chunk = data[:data.rindex(b"\n") + 1]
    return [obj(r) for r in loads(chunk.splitlines()) if isinstance(r, dict)], pos + len(chunk)


def read_json(path: Path) -> Any:
    """A JSON file's content; None when it is missing or unreadable."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_atomic(path: Path, text: str) -> None:
    """Write through a temporary file beside it, so a reader never sees half a file. Windows: a reader holding the
    old file open makes the swap fail for a moment, so it retries."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        for i in range(25):
            try:
                tmp.replace(path)
                return
            except PermissionError:
                if i == 24:
                    raise
                time.sleep(0.02)
    finally:
        tmp.unlink(missing_ok=True)


def kill_pid(pid: int) -> None:
    """End a process tree by pid: taskkill on Windows; elsewhere SIGTERM to its process group (falling back to pid)."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)


def kill_tree(p: subprocess.Popen[bytes] | None) -> None:
    """End a process and its children: taskkill on Windows; elsewhere its process group, TERM then KILL."""
    if p is None or p.poll() is not None:
        return
    if sys.platform == "win32":
        kill_pid(p.pid)
        return
    try:
        group = os.getpgid(p.pid)
    except OSError:
        group = 0
    own = group == os.getpgid(0)  # started without a group of its own: only it, never this bridge's group
    for sig, wait in ((signal.SIGTERM, 3), (signal.SIGKILL, 2)):
        try:
            p.send_signal(sig) if own or not group else os.killpg(group, sig)
            p.wait(timeout=wait)
            return
        except (OSError, subprocess.TimeoutExpired):
            continue


def drain(stream: IO[bytes] | None) -> Callable[[], str]:
    """Read a pipe to its end on a thread (a full stderr pipe would stall the program); the call returned gives its
    text once the program has ended."""
    chunks: list[bytes] = []

    def run() -> None:
        try:
            while stream and (chunk := stream.read(4096)):
                chunks.append(chunk)
        except (OSError, ValueError):
            return

    t = threading.Thread(target=run, daemon=True)
    t.start()

    def text() -> str:
        t.join(timeout=2)
        return b"".join(chunks).decode("utf-8", "replace").strip()
    return text


def load_mcp_servers(path: str) -> list[Json]:
    """Read a Deck mcpServers JSON file (computer-mcp.json) into ACP's mcpServers list."""
    raw = obj(read_json(Path(path))) if path else {}
    out: list[Json] = []
    for name, cfg in obj(raw.get("mcpServers")).items():
        c = obj(cfg)
        if not c.get("command"):
            continue
        env = [{"name": str(k), "value": str(v)} for k, v in obj(c.get("env")).items()]
        out.append({"name": str(name), "command": str(c["command"]),
                    "args": [str(a) for a in arr(c.get("args"))], "env": env})
    return out


def extract_text(content: Any) -> str:
    """Plain text from an ACP content payload (str, text block, nested content block, or list of them)."""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        d = obj(content)
        if d.get("type") == "text":
            return str(d.get("text") or "")
        if isinstance(d.get("content"), dict):
            return extract_text(d["content"])
        return str(d.get("text") or d.get("output") or "")
    if isinstance(content, list):
        return "\n".join(p for item in arr(content) if (p := extract_text(item)))
    return ""


def acp_tool_output(u: Json, *, strip_headers: bool = False) -> str:
    """Readable output from an ACP tool_call / tool_call_update payload."""
    text = extract_text(u.get("content"))
    raw = u.get("rawOutput")
    if not text and raw not in (None, "", {}):
        if isinstance(raw, str):
            text = raw
        elif isinstance(raw, dict):
            d = obj(raw)
            val = d.get("output") or d.get("stdout") or d.get("content") or d.get("error") or d.get("message")
            text = val if isinstance(val, str) else json.dumps(d, ensure_ascii=False)
        else:
            text = json.dumps(raw, ensure_ascii=False)
    text = text.replace("\r\n", "\n")
    if strip_headers:
        text = re.sub(r"^(?:Created At:[^\n]*\n)?(?:Completed At:[^\n]*\n)?", "", text)
        text = re.sub(r"^Command exited with code 0\.(?:\n+(?:Command output:\n)?)?", "", text)
    return text.strip("\n")


def put_bounded[K, V](d: dict[K, V], key: K, val: V, limit: int = 1000) -> V | None:
    """Insert key->val, evicting the oldest entry (and returning its value) when d reaches limit."""
    evicted = d.pop(next(iter(d))) if key not in d and len(d) >= limit else None
    d[key] = val
    return evicted


class JsonCache:
    """An mtime-cached JSON object file shared across sessions (rate limits, usage quotas, settings)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.mtime = 0.0
        self.data: Json = {}

    def load(self) -> tuple[bool, Json]:
        """(changed, data): re-reads only when the file's mtime changed."""
        try:
            mt = self.path.stat().st_mtime
        except OSError:
            return False, self.data
        if mt == self.mtime and self.data:
            return False, self.data
        if loaded := obj(read_json(self.path)):
            self.mtime, self.data = mt, loaded
            return True, loaded
        return False, self.data

    def save(self, data: Json) -> None:
        with contextlib.suppress(OSError):
            write_atomic(self.path, json.dumps(data))
            self.data = data
            self.mtime = self.path.stat().st_mtime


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
