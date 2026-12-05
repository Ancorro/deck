"""Chat log WebSocket, chat media/uploads, and PTY/ConPTY terminal WebSocket."""
import asyncio
import json
import mimetypes
import os
import re
import signal
import struct
import subprocess
import threading
import time

from aiohttp import WSMsgType, web

from .. import config, sessions
from . import access, bad_request

if config.WINDOWS:
    from winpty import PtyProcess
else:
    import fcntl
    import pty
    import termios


def chat_resume_at(path, log: str, seen: str) -> int:
    if not log or not seen.isdigit():
        return 0
    try:
        with open(path, "rb") as f:
            first = f.readline()
            if not first.endswith(b"\n") or str(json.loads(first).get("log")) != log:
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


def _read_chat_delta(path, pos: int, buf: bytes) -> tuple[int, bytes, list[bytes]]:
    try:
        size = path.stat().st_size
    except OSError:
        return pos, buf, []
    if size < pos:
        pos, buf = 0, b""
    if size <= pos:
        return pos, buf, []
    try:
        with open(path, "rb") as f:
            f.seek(pos)
            data = f.read(size - pos)
    except OSError:
        return pos, buf, []
    pos += len(data)
    *lines, buf = (buf + data).split(b"\n")
    return pos, buf, lines


async def terminal_chat(ws, request, name: str, log: str = "", seen: str = ""):
    path = config.CHAT_DIR / f"{name}.jsonl"

    async def follow():
        pos = await asyncio.to_thread(chat_resume_at, path, log, seen)
        buf = b""
        while not ws.closed:
            pos, buf, lines = await asyncio.to_thread(_read_chat_delta, path, pos, buf)
            if lines:
                await ws.send_str("[" + ",".join(x.decode("utf-8", "replace") for x in lines if x.strip()) + "]")
            await asyncio.sleep(0.1)

    task = asyncio.get_running_loop().create_task(follow())
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                m = json.loads(msg.data)
            except (ValueError, json.JSONDecodeError):
                continue
            if not isinstance(m, dict):
                continue
            if m.get("t") == "say":
                if not str(m.get("d", "")).strip():
                    continue
                frm = await access.asender(request, m.get("via"))
                cmd = {"t": "say", "text": str(m.get("d", "")), "from": frm}
                if "now" in m:
                    cmd["now"] = bool(m.get("now"))
                await asyncio.to_thread(sessions.chat_command, name, cmd)
            elif m.get("t") == "in" and m.get("d") in ("\x1b", "\x03"):
                await asyncio.to_thread(sessions.chat_command, name, {"t": "abort"})
            elif m.get("t") in ("abort", "answer", "sendnow", "unhold", "btw_abort", "btw_dismiss"):
                await asyncio.to_thread(sessions.chat_command, name, {k: m[k] for k in ("t", "id", "value") if k in m})
            elif m.get("t") == "menu":
                await asyncio.to_thread(
                    sessions.chat_command,
                    name,
                    {"t": "menu", "text": str(m.get("text", "")), "rid": str(m.get("rid", ""))},
                )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return ws


INLINE_MEDIA = re.compile(r"image/(png|jpeg|gif|webp|avif|bmp)|(audio|video)/[\w.+-]+")


def chat_media_file(name: str, file: str):
    if not sessions.valid_session_name(name):
        return None
    if not re.fullmatch(r"\w[\w-]{0,119}(\.[A-Za-z0-9]{1,8})?", file):
        return None
    f = config.CHAT_DIR / f"{name}.media" / file
    return f if f.is_file() else None


def chat_media_headers(file: str) -> dict:
    kind = mimetypes.guess_type(file)[0] or "application/octet-stream"
    inline = bool(INLINE_MEDIA.fullmatch(kind))
    return {"Content-Type": kind if inline else "application/octet-stream", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'", "Cache-Control": "private, max-age=86400",
            "Content-Disposition": "inline" if inline else f'attachment; filename="{file}"'}


async def chat_media(request):
    f = chat_media_file(request.match_info["name"], request.match_info["file"])
    if f is None:
        raise web.HTTPNotFound()
    return web.FileResponse(f, headers=chat_media_headers(f.name))


async def chat_upload(request):
    name = request.match_info["name"]
    if (not sessions.valid_session_name(name)
            or not await asyncio.to_thread(sessions.session_exists, name)
            or not await asyncio.to_thread(sessions.is_chat, name)):
        raise web.HTTPNotFound(text="no such chat")
    data = await request.read()
    if not data:
        return bad_request("empty file")
    base = re.sub(r"[^\w .,()+-]", "_", request.query.get("name", ""))[:150].strip(" .") or "file"

    def save():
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


PROMPT_LINE = re.compile(r"^\s*❯\s+\S")
DA_REPLY = re.compile(r"\x1b\[[?>][0-9;]*c")


def _cancel_copy_mode(name: str) -> None:
    target = f"={name}:"
    if sessions.tmux("display-message", "-p", "-t", target, "#{pane_in_mode}").stdout.strip() == "1":
        sessions.tmux("send-keys", "-t", target, "-X", "cancel")


async def terminal_input(name: str, m: dict, write, scrolled: list[bool] | None = None) -> None:
    if m.get("t") in ("in", "say"):
        if m["t"] == "in":
            if scrolled is None or scrolled[0]:
                await asyncio.to_thread(_cancel_copy_mode, name)
                if scrolled is not None:
                    scrolled[0] = False
            write(str(m.get("d", "")))
        else:
            await asyncio.to_thread(_cancel_copy_mode, name)
            await sessions.type_line(name, str(m.get("d", "")))
    elif m.get("t") == "scroll":
        if scrolled is not None:
            scrolled[0] = True
        try:
            lines = int(m.get("lines", 0) or 0)
        except (TypeError, ValueError):
            lines = 0
        await asyncio.to_thread(scroll_terminal, name, lines)
    elif m.get("t") == "prevprompt":
        if scrolled is not None:
            scrolled[0] = True
        await asyncio.to_thread(prev_prompt, name)


def prev_prompt(name: str) -> None:
    target = f"={name}:"
    flags = sessions.tmux("display-message", "-p", "-t", target,
                          "#{alternate_on} #{mouse_any_flag} #{pane_height}").stdout.split()
    if flags[:2] == ["1", "1"]:
        height = int(flags[2])
        screen = lambda: sessions.tmux("capture-pane", "-p", "-t", target).stdout.splitlines()
        seen = {ln.strip() for ln in screen() if PROMPT_LINE.match(ln)}
        for _ in range(60):
            sessions.tmux("send-keys", "-t", target, "-l", "\x1b[<64;1;1M" * 5)
            time.sleep(0.05)
            for line in screen()[:max(3, height // 3)]:
                if PROMPT_LINE.match(line) and line.strip() not in seen:
                    return
        return
    if sessions.tmux("display-message", "-p", "-t", target, "#{pane_in_mode}").stdout.strip() != "1":
        sessions.tmux("copy-mode", "-t", target)
    sessions.tmux("set-option", "-w", "-t", target, "wrap-search", "off")
    sessions.tmux("send-keys", "-t", target, "-X", "cursor-up")
    sessions.tmux("send-keys", "-t", target, "-X", "search-backward", r"[$#❯>] ")


def scroll_terminal(name: str, lines: int) -> None:
    target = f"={name}:"
    lines = max(-100, min(100, lines))
    if not lines:
        return
    flags = sessions.tmux("display-message", "-p", "-t", target,
                          "#{alternate_on} #{mouse_any_flag} #{pane_in_mode}").stdout.split()
    if flags[:3] == ["1", "1", "0"]:
        wheel = f"\x1b[<{64 if lines < 0 else 65};1;1M"
        sessions.tmux("send-keys", "-t", target, "-l", wheel * abs(lines))
        return
    if lines < 0:
        sessions.tmux("copy-mode", "-t", target)
    elif sessions.tmux("display-message", "-p", "-t", target, "#{pane_in_mode}").stdout.strip() != "1":
        return
    sessions.tmux("send-keys", "-t", target, "-N", str(abs(lines)), "-X", "scroll-up" if lines < 0 else "scroll-down")
    if lines > 0 and sessions.tmux("display-message", "-p", "-t", target, "#{scroll_position}").stdout.strip() == "0":
        sessions.tmux("send-keys", "-t", target, "-X", "cancel")


async def _ws_pty_loop(ws, name: str, out_q: asyncio.Queue, on_resize, on_write, on_text=None, on_drain=None):
    scrolled = [True]

    async def sender_loop():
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
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                m = json.loads(msg.data)
            except (ValueError, json.JSONDecodeError):
                continue
            if not isinstance(m, dict):
                continue
            if m.get("t") == "resize":
                try:
                    cols, rows = max(2, int(m["cols"])), max(2, int(m["rows"]))
                except (KeyError, TypeError, ValueError):
                    continue
                await on_resize(cols, rows)
            else:
                if on_text and not on_text(m):
                    continue
                await terminal_input(name, m, on_write, scrolled)
    finally:
        sender_task.cancel()
        await asyncio.gather(sender_task, return_exceptions=True)


async def terminal(request):
    name = request.match_info["name"]
    if not sessions.valid_session_name(name) or not await asyncio.to_thread(sessions.session_exists, name):
        raise web.HTTPNotFound()
    ws = web.WebSocketResponse(heartbeat=25)
    await ws.prepare(request)
    if request.query.get("mode") == "chat":
        return await terminal_chat(ws, request, name, request.query.get("log", ""), request.query.get("from", ""))
    if sessions.bridges.exists(name):
        await ws.close(code=4004, message=b"chat session: no terminal")
        return ws
    if config.WINDOWS:
        return await _terminal_windows(ws, name)
    return await _terminal_unix(ws, name)


async def _terminal_unix(ws, name: str):
    fd, slave_fd = pty.openpty()
    try:
        proc = subprocess.Popen(
            ["tmux", "attach-session", "-t", f"={name}"],
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            env={**os.environ, "TERM": "xterm-256color"},
            start_new_session=True,
            close_fds=True,
        )
    except Exception:
        os.close(slave_fd)
        os.close(fd)
        raise
    os.close(slave_fd)
    loop = asyncio.get_running_loop()
    out_q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=256)
    reading = True
    eof_sent = False

    def stop_reading():
        nonlocal reading
        if reading:
            reading = False
            loop.remove_reader(fd)

    def on_drain():
        nonlocal reading
        if not reading and not eof_sent and not out_q.full() and not ws.closed:
            reading = True
            loop.add_reader(fd, on_output)

    def on_output():
        nonlocal eof_sent
        if out_q.full():
            stop_reading()
            return
        try:
            data = os.read(fd, 65536)
        except OSError:
            data = b""
        if data:
            out_q.put_nowait(data)
            if out_q.full():
                stop_reading()
        else:
            eof_sent = True
            stop_reading()
            if out_q.full():
                loop.create_task(out_q.put(None))
            else:
                out_q.put_nowait(None)

    async def on_resize(cols: int, rows: int) -> None:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def write_all(d: str) -> None:
        buf = memoryview(d.encode("utf-8"))
        while buf:
            n = os.write(fd, buf)
            buf = buf[n:]

    loop.add_reader(fd, on_output)
    try:
        await _ws_pty_loop(ws, name, out_q, on_resize, write_all, on_drain=on_drain)
    finally:
        stop_reading()
        try:
            os.killpg(proc.pid, signal.SIGHUP)
        except (OSError, ProcessLookupError):
            try:
                proc.send_signal(signal.SIGHUP)
            except OSError:
                pass
        os.close(fd)
        await loop.run_in_executor(None, proc.wait)
    return ws


async def _terminal_windows(ws, name: str):
    loop = asyncio.get_running_loop()
    out_q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=256)
    client = None
    size = None
    resize_task = None
    first_timer = None
    closed = False
    pty_lock = threading.Lock()

    def attach(rows: int, cols: int):
        nonlocal client
        with pty_lock:
            if closed:
                return None
        p = PtyProcess.spawn([config.TMUX, "attach-session", "-t", f"={name}"], dimensions=(rows, cols),
                             env=dict(os.environ, TERM="xterm-256color"))
        with pty_lock:
            if closed:
                detach(p)
                return None
            old = client
            client = p

        def pump():
            asked = True
            while True:
                try:
                    data = p.read(65536)
                    if asked and "\x1b[c" in data:
                        asked = False
                        data = data.replace("\x1b[c", "", 1)
                        p.write("\x1b[?1;2c")
                except Exception:
                    break
                if data and client is p:
                    try:
                        asyncio.run_coroutine_threadsafe(out_q.put(data.encode("utf-8")), loop).result(timeout=30)
                    except Exception:
                        break
            if client is p:
                try:
                    asyncio.run_coroutine_threadsafe(out_q.put(None), loop)
                except Exception:
                    pass

        threading.Thread(target=pump, daemon=True).start()
        return old

    def write(data: str) -> None:
        try:
            if client:
                client.write(data)
        except EOFError:
            pass

    def detach(p) -> None:
        try:
            p.terminate(force=True)
        except Exception:
            pass

    async def apply_resize(new: tuple[int, int]) -> None:
        old = await loop.run_in_executor(None, attach, *new)
        if old:
            loop.call_later(1.5, lambda o=old: loop.run_in_executor(None, detach, o))

    def first_attach():
        if client is None and not ws.closed:
            nonlocal size
            size = (40, 120)
            loop.create_task(apply_resize(size))

    first_timer = loop.call_later(2, first_attach)

    async def on_resize(cols: int, rows: int) -> None:
        nonlocal size, resize_task
        new = (rows, cols)
        if new != size:
            size = new
            if resize_task and not resize_task.done():
                resize_task.cancel()

            async def delayed():
                await asyncio.sleep(0.15)
                if not ws.closed and size == new:
                    await apply_resize(new)

            resize_task = loop.create_task(delayed())

    def on_text(m: dict) -> bool:
        if not client and m.get("t") == "in":
            return False
        if m.get("t") == "in":
            m["d"] = DA_REPLY.sub("", str(m.get("d", "")))
            return bool(m["d"])
        return True

    try:
        await _ws_pty_loop(ws, name, out_q, on_resize, write, on_text)
    finally:
        with pty_lock:
            closed = True
            old, client = client, None
        if first_timer:
            first_timer.cancel()
        if resize_task and not resize_task.done():
            resize_task.cancel()
        if old:
            await loop.run_in_executor(None, detach, old)
    return ws


def routes() -> list:
    return [
        web.get("/api/sessions/{name}/media/{file}", chat_media),
        web.post("/api/sessions/{name}/upload", chat_upload),
        web.get("/ws/{name}", terminal),
    ]
