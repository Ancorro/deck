import asyncio
import json
import mimetypes
import os
import re
import signal
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast

from aiohttp import WSMsgType, web

from ..agents import bridges
from ..core import config, store
from ..features import session_info, sessions, tmux
from . import bad_request, identity

if sys.platform == "win32":
    from winpty import PtyProcess  # type: ignore[import-not-found]
else:
    PtyProcess = None
    import fcntl
    import pty
    import termios

INLINE_MEDIA = re.compile(r"image/(png|jpeg|gif|webp|avif|bmp)|(audio|video)/[\w.+-]+")
PROMPT_LINE = re.compile(r"^\s*❯\s+\S")
DA_REPLY = re.compile(r"\x1b\[[?>][0-9;]*c")


def _same_log(stored: Any, asked: str) -> bool:
    """The page holds the nanosecond log id as a double, so it comes back rounded."""
    return isinstance(stored, int) and asked.isdigit() and float(stored) == float(asked)


def chat_resume_at(path: Path, log: str, seen: str) -> int:
    if not log or not seen.isdigit():
        return 0
    try:
        with open(path, "rb") as f:
            first = f.readline()
            if not first.endswith(b"\n") or not _same_log(json.loads(first).get("log"), log):
                return 0
            pos, n = len(first), 1
            while n < int(seen):
                line = f.readline()
                if not line.endswith(b"\n"):
                    return 0
                pos, n = pos + len(line), n + (1 if line.strip() else 0)
            return pos
    except (OSError, ValueError, AttributeError):
        return 0


def _read_chat_delta(path: Path, pos: int, buf: bytes,
                     prev_sig: tuple[int, int]) -> tuple[int, bytes, tuple[int, int], list[bytes]]:
    try:
        st = path.stat()
    except OSError:
        return pos, buf, prev_sig, []
    sig = (st.st_mtime_ns, st.st_size)
    if sig == prev_sig and st.st_size >= pos:
        return pos, buf, sig, []
    size = st.st_size
    if size < pos:
        pos, buf = 0, b""
    if size <= pos:
        return pos, buf, sig, []
    try:
        with open(path, "rb") as f:
            f.seek(pos)
            data = f.read(size - pos)
    except OSError:
        return pos, buf, prev_sig, []
    pos += len(data)
    *lines, buf = (buf + data).split(b"\n")
    return pos, buf, sig, lines


async def _handle_chat_ws_msg(request: web.Request, name: str, m: dict[str, Any]) -> None:
    match m.get("t"):
        case "say":
            if not str(m.get("d", "")).strip():
                return
            cmd: dict[str, Any] = {"t": "say", "text": str(m.get("d", "")),
                                   "from": await identity.asender(request, m.get("via"))}
            if "now" in m:
                cmd["now"] = bool(m.get("now"))
            await asyncio.to_thread(bridges.chat_command, name, cmd)
        case "in" if m.get("d") in ("\x1b", "\x03"):
            await asyncio.to_thread(bridges.chat_command, name, {"t": "abort"})
        case "abort" | "answer" | "sendnow" | "unhold" | "btw_abort" | "btw_dismiss":
            await asyncio.to_thread(bridges.chat_command, name, {k: m[k] for k in ("t", "id", "value") if k in m})
        case "menu":
            await asyncio.to_thread(bridges.chat_command, name,
                                    {"t": "menu", "text": str(m.get("text", "")), "rid": str(m.get("rid", ""))})
        case _:
            return


def _parse_chat_segment(raw: list[str]) -> list[tuple[str, dict[str, Any] | None]]:
    parsed: list[tuple[str, dict[str, Any] | None]] = []
    last_clear = 0
    for i, s in enumerate(raw):
        try:
            obj = json.loads(s)
        except ValueError:
            parsed.append((s, None))
            continue
        ev = cast(dict[str, Any], obj) if isinstance(obj, dict) else None
        parsed.append((s, ev))
        if ev is not None and ev.get("t") == "clear":
            last_clear = i
    return parsed[last_clear:]


def _index_chat_segment(seg: list[tuple[str, dict[str, Any] | None]]) -> dict[str, Any]:
    first_msg: dict[str, int] = {}
    last_msg: dict[str, int] = {}
    last_tool: dict[str, int] = {}
    unqueued: set[str] = set()
    last_of = {"status": -1, "steps": -1, "state": -1}
    for i, (_, ev) in enumerate(seg):
        if not ev:
            continue
        t = ev.get("t")
        if t in ("msg", "delta") and isinstance(ev.get("m"), str):
            first_msg.setdefault(ev["m"], i)
            if t == "msg":
                last_msg[ev["m"]] = i
        elif t == "tool_end" and isinstance(ev.get("id"), str):
            last_tool[ev["id"]] = i
        elif t in last_of:
            last_of[t] = i
        elif t == "unqueued" and isinstance(ev.get("id"), str):
            unqueued.add(ev["id"])
    place_msg = {first_msg[m]: seg[idx][0] for m, idx in last_msg.items()}
    return {"place_msg": place_msg, "last_msg": last_msg, "last_tool": last_tool,
            "last_of": last_of, "unqueued": unqueued}


def _drop_chat_event(i: int, ev: dict[str, Any], idx: dict[str, Any]) -> bool:
    t = ev.get("t")
    if t in ("msg", "delta") and isinstance(ev.get("m"), str):
        return ev["m"] in idx["last_msg"]
    if t == "tool_end" and isinstance(ev.get("id"), str):
        return idx["last_tool"].get(ev["id"]) != i
    if t in ("status", "steps"):
        return i != idx["last_of"][t]
    if t == "state":
        return i != idx["last_of"]["state"] and not ev.get("ts")
    if t in ("queued", "unqueued") and isinstance(ev.get("id"), str):
        return ev["id"] in idx["unqueued"]
    return False


def compact_chat_lines(lines: list[bytes]) -> list[str]:
    raw = [x.decode("utf-8", "replace") for x in lines if x.strip()]
    total = len(raw)
    if total <= 1:
        return raw
    seg = _parse_chat_segment(raw)
    idx = _index_chat_segment(seg)
    place_msg = idx["place_msg"]
    out: list[str] = []
    for i, (s, ev) in enumerate(seg):
        if i in place_msg:
            out.append(place_msg[i])
        elif not ev or not _drop_chat_event(i, ev, idx):
            out.append(s)
    if len(out) < total:
        out.append(json.dumps({"t": "sync", "seen": total}, separators=(",", ":")))
    return out


def _valid_json_lines(lines: list[bytes]) -> list[str]:
    out: list[str] = []
    for x in lines:
        s = x.decode("utf-8", "replace").strip()
        if not s:
            continue
        try:
            json.loads(s)
            out.append(s)
        except ValueError:
            continue
    return out


_COMPACT_CACHE: store.PathCache[tuple[int, str]] = store.PathCache(max_entries=32)


def _read_initial_compact(path: Path) -> tuple[int, tuple[int, int], str]:
    try:
        st = path.stat()
    except OSError:
        return 0, (-1, -1), ""
    sig = (st.st_mtime_ns, st.st_size)
    if st.st_size <= 0:
        return 0, sig, ""

    def _build(p: Path) -> tuple[int, str]:
        data = p.read_bytes()
        cut = data.rfind(b"\n")
        if cut < 0:
            return 0, ""
        pos_end = cut + 1
        items = compact_chat_lines(data[:pos_end].split(b"\n"))
        return pos_end, ("[" + ",".join(items) + "]") if items else ""

    try:
        pos_end, frame = _COMPACT_CACHE.get(path, _build)
        return pos_end, sig, frame
    except OSError:
        return 0, (-1, -1), ""


async def _follow_chat_log(ws: web.WebSocketResponse, path: Path, log: str, seen: str, *, compact: bool) -> None:
    pos = await asyncio.to_thread(chat_resume_at, path, log, seen)
    buf, sig, last_active = b"", (-1, -1), time.monotonic()
    if compact and pos == 0:
        pos, sig, frame = await asyncio.to_thread(_read_initial_compact, path)
        if frame:
            last_active = time.monotonic()
            await ws.send_str(frame)
    while not ws.closed:
        pos_before = pos
        pos, buf, sig, lines = await asyncio.to_thread(_read_chat_delta, path, pos, buf, sig)
        if lines:
            last_active = time.monotonic()
            items = (await asyncio.to_thread(compact_chat_lines, lines)
                     if compact and (pos_before == 0 or pos < pos_before) else _valid_json_lines(lines))
            if items:
                await ws.send_str("[" + ",".join(items) + "]")
        await asyncio.sleep(0.06 if time.monotonic() - last_active < 3.0 else 0.2)


async def terminal_chat(ws: web.WebSocketResponse, request: web.Request, name: str,
                        log: str = "", seen: str = "", compact: bool = False) -> web.WebSocketResponse:
    path = config.CHAT_DIR / f"{name}.jsonl"
    task = asyncio.get_running_loop().create_task(_follow_chat_log(ws, path, log, seen, compact=compact))
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                m = json.loads(msg.data)
            except ValueError:
                continue
            if isinstance(m, dict):
                await _handle_chat_ws_msg(request, name, cast(dict[str, Any], m))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return ws


def chat_media_file(name: str, file: str) -> Path | None:
    if not bridges.valid_session_name(name) or not re.fullmatch(r"\w[\w-]{0,119}(\.[A-Za-z0-9]{1,8})?", file):
        return None
    f = config.CHAT_DIR / f"{name}.media" / file
    return f if f.is_file() else None


def chat_media_headers(file: str) -> dict[str, str]:
    kind = mimetypes.guess_type(file)[0] or "application/octet-stream"
    inline = bool(INLINE_MEDIA.fullmatch(kind))
    return {"Content-Type": kind if inline else "application/octet-stream", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'", "Cache-Control": "private, max-age=86400",
            "Content-Disposition": "inline" if inline else f'attachment; filename="{file}"'}


async def chat_media(request: web.Request) -> web.FileResponse:
    f = chat_media_file(request.match_info["name"], request.match_info["file"])
    if f is None:
        raise web.HTTPNotFound()
    return web.FileResponse(f, headers=chat_media_headers(f.name))


async def chat_upload(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    if (not bridges.valid_session_name(name)
            or not await asyncio.to_thread(session_info.session_exists, name)
            or not await asyncio.to_thread(session_info.is_chat, name)):
        raise web.HTTPNotFound(text="no such chat")
    data = await request.read()
    if not data:
        return bad_request("empty file")
    base = store.safe_filename(request.query.get("name", ""))

    def save() -> dict[str, Any]:
        d = config.CHAT_DIR / f"{name}.uploads"
        d.mkdir(parents=True, exist_ok=True)
        stem, dot, ext = base.rpartition(".") if "." in base else (base, "", "")
        f, n = d / base, 1
        while f.exists():
            n += 1
            f = d / (f"{stem} ({n}).{ext}" if dot else f"{base} ({n})")
        f.write_bytes(data)
        return {"path": str(f), "name": f.name, "size": len(data), "host": config.HOST_NAME}

    return web.json_response(await asyncio.to_thread(save))


def _cancel_copy_mode(name: str) -> None:
    target = f"={name}:"
    if tmux.run("display-message", "-p", "-t", target, "#{pane_in_mode}").stdout.strip() == "1":
        tmux.run("send-keys", "-t", target, "-X", "cancel")


async def terminal_input(name: str, m: dict[str, Any], write: Callable[[str], None],
                         scrolled: list[bool] | None = None) -> None:
    match m.get("t"):
        case "in":
            if scrolled is None or scrolled[0]:
                await asyncio.to_thread(_cancel_copy_mode, name)
                if scrolled is not None:
                    scrolled[0] = False
            write(str(m.get("d", "")))
        case "say":
            await asyncio.to_thread(_cancel_copy_mode, name)
            await sessions.type_line(name, str(m.get("d", "")))
        case "scroll":
            if scrolled is not None:
                scrolled[0] = True
            try:
                lines = int(m.get("lines", 0) or 0)
            except (TypeError, ValueError):
                lines = 0
            await asyncio.to_thread(scroll_terminal, name, lines)
        case "prevprompt":
            if scrolled is not None:
                scrolled[0] = True
            await asyncio.to_thread(prev_prompt, name)
        case _:
            return


def prev_prompt(name: str) -> None:
    target = f"={name}:"
    flags = tmux.run("display-message", "-p", "-t", target,
                          "#{alternate_on} #{mouse_any_flag} #{pane_height}").stdout.split()
    if flags[:2] == ["1", "1"]:
        height = int(flags[2])
        def _screen() -> list[str]:
            return tmux.run("capture-pane", "-p", "-t", target).stdout.splitlines()
        seen = {ln.strip() for ln in _screen() if PROMPT_LINE.match(ln)}
        for _ in range(60):
            tmux.run("send-keys", "-t", target, "-l", "\x1b[<64;1;1M" * 5)
            time.sleep(0.05)
            for line in _screen()[:max(3, height // 3)]:
                if PROMPT_LINE.match(line) and line.strip() not in seen:
                    return
        return
    if tmux.run("display-message", "-p", "-t", target, "#{pane_in_mode}").stdout.strip() != "1":
        tmux.run("copy-mode", "-t", target)
    tmux.run("set-option", "-w", "-t", target, "wrap-search", "off")
    tmux.run("send-keys", "-t", target, "-X", "cursor-up")
    tmux.run("send-keys", "-t", target, "-X", "search-backward", r"[$#❯>] ")


def scroll_terminal(name: str, lines: int) -> None:
    target = f"={name}:"
    lines = max(-100, min(100, lines))
    if not lines:
        return
    flags = tmux.run("display-message", "-p", "-t", target,
                          "#{alternate_on} #{mouse_any_flag} #{pane_in_mode}").stdout.split()
    if flags[:3] == ["1", "1", "0"]:
        wheel = f"\x1b[<{64 if lines < 0 else 65};1;1M"
        tmux.run("send-keys", "-t", target, "-l", wheel * abs(lines))
        return
    if lines < 0:
        tmux.run("copy-mode", "-t", target)
    elif tmux.run("display-message", "-p", "-t", target, "#{pane_in_mode}").stdout.strip() != "1":
        return
    tmux.run("send-keys", "-t", target, "-N", str(abs(lines)), "-X", "scroll-up" if lines < 0 else "scroll-down")
    if lines > 0 and tmux.run("display-message", "-p", "-t", target, "#{scroll_position}").stdout.strip() == "0":
        tmux.run("send-keys", "-t", target, "-X", "cancel")


async def _dispatch_ws_text(raw_text: str, name: str, on_resize: Callable[[int, int], Awaitable[None]],
                            on_write: Callable[[str], None], on_text: Callable[[dict[str, Any]], bool] | None,
                            scrolled: list[bool]) -> None:
    try:
        raw = json.loads(raw_text)
    except ValueError:
        return
    if not isinstance(raw, dict):
        return
    m = cast(dict[str, Any], raw)
    if m.get("t") == "resize":
        try:
            cols, rows = max(2, int(m["cols"])), max(2, int(m["rows"]))
        except (KeyError, TypeError, ValueError):
            return
        await on_resize(cols, rows)
    elif not on_text or on_text(m):
        await terminal_input(name, m, on_write, scrolled)


async def _ws_pty_loop(ws: web.WebSocketResponse, name: str, out_q: asyncio.Queue[bytes | None],
                       on_resize: Callable[[int, int], Awaitable[None]], on_write: Callable[[str], None],
                       on_text: Callable[[dict[str, Any]], bool] | None = None,
                       on_drain: Callable[[], None] | None = None) -> None:
    scrolled = [True]

    async def sender_loop() -> None:
        while not ws.closed:
            chunk = await out_q.get()
            if on_drain is not None:
                on_drain()
            if chunk is None:
                await ws.close()
                break
            await ws.send_bytes(chunk)

    sender_task = asyncio.ensure_future(sender_loop())
    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                await _dispatch_ws_text(msg.data, name, on_resize, on_write, on_text, scrolled)
    finally:
        sender_task.cancel()
        await asyncio.gather(sender_task, return_exceptions=True)


async def terminal(request: web.Request) -> web.WebSocketResponse:
    name = request.match_info["name"]
    if not bridges.valid_session_name(name) or not await asyncio.to_thread(session_info.session_exists, name):
        raise web.HTTPNotFound()
    ws = web.WebSocketResponse(heartbeat=25, max_msg_size=0)
    await ws.prepare(request)
    if request.query.get("mode") == "chat":
        return await terminal_chat(
            ws, request, name, request.query.get("log", ""), request.query.get("from", ""),
            compact=request.query.get("compact") == "1",
        )
    if await asyncio.to_thread(sessions.bridges.exists, name):
        await ws.close(code=4004, message=b"chat session: no terminal")
        return ws
    return await (_terminal_windows(ws, name) if sys.platform == "win32" else _terminal_unix(ws, name))


class _UnixTerminal:
    def __init__(self, ws: web.WebSocketResponse, fd: int, proc: subprocess.Popen[bytes]) -> None:
        self.ws = ws
        self.fd = fd
        self.proc = proc
        self.loop = asyncio.get_running_loop()
        self.out_q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=256)
        self.reading = True
        self.eof_sent = False

    def stop_reading(self) -> None:
        if self.reading:
            self.reading = False
            self.loop.remove_reader(self.fd)

    def on_drain(self) -> None:
        if not self.reading and not self.eof_sent and not self.out_q.full() and not self.ws.closed:
            self.reading = True
            self.loop.add_reader(self.fd, self.on_output)

    def on_output(self) -> None:
        if self.out_q.full():
            self.stop_reading()
            return
        try:
            data = os.read(self.fd, 65536)
        except OSError:
            data = b""
        if data:
            self.out_q.put_nowait(data)
            if self.out_q.full():
                self.stop_reading()
            return
        self.eof_sent = True
        self.stop_reading()
        if self.out_q.full():
            self.loop.create_task(self.out_q.put(None))
        else:
            self.out_q.put_nowait(None)

    async def resize(self, cols: int, rows: int) -> None:
        if sys.platform != "win32":
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def write(self, d: str) -> None:
        buf = memoryview(d.encode("utf-8"))
        while buf:
            buf = buf[os.write(self.fd, buf):]

    async def close(self) -> None:
        self.stop_reading()
        if sys.platform != "win32":
            try:
                os.killpg(self.proc.pid, signal.SIGHUP)
            except OSError:
                try:
                    self.proc.send_signal(signal.SIGHUP)
                except OSError:
                    pass
        os.close(self.fd)
        await self.loop.run_in_executor(None, self.proc.wait)


async def _terminal_unix(ws: web.WebSocketResponse, name: str) -> web.WebSocketResponse:
    if sys.platform == "win32":
        raise RuntimeError("unix terminal unavailable on Windows")
    fd, slave_fd = pty.openpty()
    try:
        proc = subprocess.Popen(
            ["tmux", "attach-session", "-t", f"={name}"], stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
            env={**os.environ, "TERM": "xterm-256color"}, start_new_session=True, close_fds=True,
        )
    except OSError:
        os.close(slave_fd)
        os.close(fd)
        raise
    os.close(slave_fd)
    term = _UnixTerminal(ws, fd, proc)
    term.loop.add_reader(fd, term.on_output)
    try:
        await _ws_pty_loop(ws, name, term.out_q, term.resize, term.write, on_drain=term.on_drain)
    finally:
        await term.close()
    return ws


class _WinTerminal:
    def __init__(self, ws: web.WebSocketResponse, name: str, loop: asyncio.AbstractEventLoop) -> None:
        self.ws, self.name, self.loop = ws, name, loop
        self.out_q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=256)
        self.client: Any = None
        self.size: tuple[int, int] | None = None
        self.resize_task: asyncio.Task[None] | None = None
        self.closed = False
        self.lock = threading.Lock()

    def detach(self, p: Any) -> None:
        try:
            p.terminate(force=True)
        except (OSError, RuntimeError):
            return

    def attach(self, rows: int, cols: int) -> Any:
        with self.lock:
            if self.closed:
                return None
        p = cast(Any, PtyProcess).spawn([config.TMUX, "attach-session", "-t", f"={self.name}"],
                                        dimensions=(rows, cols), env=dict(os.environ, TERM="xterm-256color"))
        with self.lock:
            if self.closed:
                self.detach(p)
                return None
            old, self.client = self.client, p
        threading.Thread(target=self._pump, args=(p,), daemon=True).start()
        return old

    def _pump(self, p: Any) -> None:
        asked = True
        while True:
            try:
                data = p.read(65536)
                if asked and "\x1b[c" in data:
                    asked = False
                    data = data.replace("\x1b[c", "", 1)
                    p.write("\x1b[?1;2c")
            except (EOFError, OSError, RuntimeError):
                break
            if data and self.client is p:
                try:
                    asyncio.run_coroutine_threadsafe(self.out_q.put(data.encode("utf-8")), self.loop).result(timeout=30)
                except (TimeoutError, RuntimeError):
                    break
        if self.client is p:
            try:
                asyncio.run_coroutine_threadsafe(self.out_q.put(None), self.loop)
            except RuntimeError:
                return

    def write(self, data: str) -> None:
        try:
            if self.client:
                self.client.write(data)
        except EOFError:
            return

    async def apply_resize(self, new: tuple[int, int]) -> None:
        old = await self.loop.run_in_executor(None, self.attach, *new)
        if old:
            self.loop.call_later(1.5, lambda: self.loop.run_in_executor(None, self.detach, old))

    async def on_resize(self, cols: int, rows: int) -> None:
        new = (rows, cols)
        if new == self.size:
            return
        self.size = new
        if self.resize_task and not self.resize_task.done():
            self.resize_task.cancel()

        async def delayed() -> None:
            await asyncio.sleep(0.15)
            if not self.ws.closed and self.size == new:
                await self.apply_resize(new)

        self.resize_task = self.loop.create_task(delayed())

    def on_text(self, m: dict[str, Any]) -> bool:
        if m.get("t") != "in":
            return True
        if not self.client:
            return False
        m["d"] = DA_REPLY.sub("", str(m.get("d", "")))
        return bool(m["d"])


async def _terminal_windows(ws: web.WebSocketResponse, name: str) -> web.WebSocketResponse:
    loop = asyncio.get_running_loop()
    ctl = _WinTerminal(ws, name, loop)

    def first_attach() -> None:
        if ctl.client is None and not ws.closed:
            ctl.size = (40, 120)
            loop.create_task(ctl.apply_resize(ctl.size))

    first_timer = loop.call_later(2, first_attach)
    try:
        await _ws_pty_loop(ws, name, ctl.out_q, ctl.on_resize, ctl.write, ctl.on_text)
    finally:
        with ctl.lock:
            ctl.closed = True
            old, ctl.client = ctl.client, None
        first_timer.cancel()
        if ctl.resize_task and not ctl.resize_task.done():
            ctl.resize_task.cancel()
        if old:
            await loop.run_in_executor(None, ctl.detach, old)
    return ws


def routes() -> list[web.RouteDef]:
    return [
        web.get("/api/sessions/{name}/media/{file}", chat_media),
        web.post("/api/sessions/{name}/upload", chat_upload),
        web.get("/ws/{name}", terminal),
    ]
