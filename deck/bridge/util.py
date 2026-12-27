from __future__ import annotations

import contextlib
import importlib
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
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, cast

from .protocol import Json

WINDOWS = sys.platform == "win32"
OUT_LIMIT = 4000


_CMD_TARGET_RE = re.compile(r'%~?dp0%?\\?([^"%\r\n]+?\.(js|cjs|mjs|exe))\b', re.I)
_PY_SHIM_RE = re.compile(r'^\s*(python(?:3)?(?:\.exe)?)\s+"%~dp0([^"\r\n]+\.py)"([^\r\n]*)', re.I | re.M)


def resolve_cmd_shim(path: str) -> list[str]:
    text = Path(path).read_text(errors="replace")
    base = Path(path).parent
    if pm := _PY_SHIM_RE.search(text):
        script = (base / pm.group(2).replace("\\", "/")).resolve()
        if script.is_file():
            tail = [t for t in pm.group(3).replace("%*", "").split() if t]
            return [shutil.which(pm.group(1)) or sys.executable, str(script), *tail]
    fallback: list[str] | None = None
    for m in _CMD_TARGET_RE.finditer(text):
        rel, ext = m.group(1).replace("\\", "/"), m.group(2).lower()
        if Path(rel).name.lower() == "node.exe":
            continue
        target = base / rel
        cand = [shutil.which("node") or "node", str(target)] if ext in ("js", "cjs", "mjs") else [str(target)]
        if target.is_file():
            return cand
        fallback = cand
    return fallback or [path]


def resolve(cmd: str) -> list[str]:
    path = importlib.import_module("..agents.agent_programs", __package__).find_binary(cmd)
    if not path:
        raise SystemExit(f"{cmd} not found")
    if WINDOWS and path.lower().endswith(".cmd"):
        return resolve_cmd_shim(path)
    return [path]


def project_slug(cwd: str, style: str = "claude") -> str:
    if style == "pi":
        return "--" + re.sub(r"[/\\:]", "-", re.sub(r"^[/\\]", "", cwd)) + "--"
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def popen(argv: list[str], cwd: str, *, stdin: int | None = subprocess.PIPE, stdout: int | None = subprocess.PIPE,
          stderr: int | None = subprocess.PIPE, env: dict[str, str] | None = None) -> subprocess.Popen[bytes]:
    kw: dict[str, Any] = ({"creationflags": subprocess.CREATE_NO_WINDOW}
                          if sys.platform == "win32" else {"start_new_session": True})
    env = {k: v for k, v in (os.environ if env is None else env).items() if k != "MSYS"}
    return cast("subprocess.Popen[bytes]",
                subprocess.Popen(argv, stdin=stdin, stdout=stdout, stderr=stderr, cwd=cwd, env=env, **kw))


def run_text(argv: list[str], *, cwd: str | None = None, timeout: float = 30, check: bool = False) -> str:
    kw: dict[str, Any] = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          cwd=cwd, timeout=timeout, check=check, **kw).stdout


_VERSION_RE = re.compile(r"(\d+(?:\.\d+)+)")


def parse_version(text: str) -> tuple[int, ...] | None:
    m = _VERSION_RE.search(text)
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def cli_version(argv: list[str], timeout: float = 3) -> tuple[int, ...] | None:
    try:
        out = run_text([*argv, "--version"], timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_version(out)


def exe_argv(path: str) -> list[str]:
    """argv that runs `path` directly from Python: Windows npm .cmd shims become node + script."""
    return resolve_cmd_shim(path) if WINDOWS and path.lower().endswith(".cmd") else [path]


def show(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()


def text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(str(c.get("text", "")) for c in map(obj, arr(content)) if c.get("type") == "text")


def obj(x: Any) -> Json:
    return cast(Json, x) if isinstance(x, dict) else {}


def arr(x: Any) -> list[Any]:
    return cast(list[Any], x) if isinstance(x, list) else []


def clip(out: str) -> str:
    return out if len(out) <= OUT_LIMIT else out[:OUT_LIMIT // 2] + "\n…\n" + out[-OUT_LIMIT // 2:]


def jsonl(stream: IO[bytes]) -> Iterator[Any]:
    read = cast(Callable[[int], bytes], getattr(stream, "read1", stream.read))
    buf = b""
    while chunk := read(65536):
        buf += chunk
        *lines, buf = buf.split(b"\n")
        yield from loads(lines)
    yield from loads([buf])


def loads(lines: list[bytes]) -> Iterator[Any]:
    for line in lines:
        if line.strip():
            try:
                yield json.loads(line)
            except ValueError:
                continue


def tail_jsonl(path: Path, pos: int) -> tuple[list[Json], int]:
    try:
        if path.stat().st_size <= pos:
            return [], pos
        with open(path, "rb") as f:
            f.seek(pos)
            data = f.read()
    except OSError:
        return [], pos
    if b"\n" not in data:
        return [], pos
    chunk = data[:data.rindex(b"\n") + 1]
    return [obj(r) for r in loads(chunk.splitlines()) if isinstance(r, dict)], pos + len(chunk)


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_atomic(path: Path, text: str) -> None:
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
    if p is None or p.poll() is not None:
        return
    if sys.platform == "win32":
        kill_pid(p.pid)
        return
    try:
        group = os.getpgid(p.pid)
    except OSError:
        group = 0
    own = group == os.getpgid(0)
    for sig, wait in ((signal.SIGTERM, 3), (signal.SIGKILL, 2)):
        try:
            p.send_signal(sig) if own or not group else os.killpg(group, sig)
            p.wait(timeout=wait)
            return
        except (OSError, subprocess.TimeoutExpired):
            continue


def drain(stream: IO[bytes] | None) -> Callable[[], str]:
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


def limit_chip(text: str, resets_at: Any) -> str:
    try:
        when = datetime.fromisoformat(str(resets_at or ""))
    except ValueError:
        return text
    if when.tzinfo is None:
        return text
    return f"{text}, resets {when.astimezone(UTC):%Y-%m-%dT%H:%MZ}"


class JsonCache:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.mtime = 0.0
        self.data: Json = {}

    def load(self) -> Json:
        try:
            mt = self.path.stat().st_mtime
        except OSError:
            return self.data
        if (mt != self.mtime or not self.data) and (loaded := obj(read_json(self.path))):
            self.mtime, self.data = mt, loaded
        return self.data

    def save(self, data: Json) -> None:
        with contextlib.suppress(OSError):
            write_atomic(self.path, json.dumps(data))
            self.data = data
            self.mtime = self.path.stat().st_mtime


def windows_env() -> None:
    home = os.environ.get("HOME", "")
    if not WINDOWS or not re.match(r"^[A-Za-z]:", home):
        return
    os.environ.setdefault("USERPROFILE", home)
    os.environ.setdefault("HOMEDRIVE", home[:2])
    os.environ.setdefault("HOMEPATH", home[2:])
    os.environ.setdefault("APPDATA", os.path.join(home, "AppData", "Roaming"))
    os.environ.setdefault("LOCALAPPDATA", os.path.join(home, "AppData", "Local"))
