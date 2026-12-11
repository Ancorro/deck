"""Move host (Harness): an agent chat carries on on another Deck host. This host packs the session (what starts it
again, as session_trash keeps it, and the agent's own conversation file: agents.conversation_files) and posts it to the
other host's /api/move-in with the host key. That host puts the file where its agent looks, starts the chat on that
conversation as a new tab, and tells the agent it has moved (MOVE_PROMPT, its first message). Only then does this host
close its tab, not into the trash: the conversation runs in one place only (user); moving it back undoes a move.
Codex is resumed by its rollout's path since its own index hasn't seen it, Pi by its session file's path, and OpenCode,
whose sessions live in its database, through `opencode import` of the export its bridge writes after each turn."""
import asyncio
import io
import json
import os
import re
import subprocess
import tarfile
from datetime import datetime
from pathlib import Path
from typing import IO, Any, cast

import aiohttp

from . import agents, auth, buttons, config, sessions, settings, store

MAX = 30 * 1024 * 1024  # the other host takes at most 32 MB (server client_max_size)
MAX_EXTRACT = 64 * 1024 * 1024
MOVE_PROMPT = (
    "[Deck] This conversation was just moved from host {src} to host {dst} ({when}). You are now running on {dst}, "
    "in {folder}.{fallback} Files, processes, servers and tools from {src} are not here unless synced; check paths "
    "before relying on them, and use {dst}'s machine notes. Reply in one short line that you're on {dst}, then wait "
    "for the user.")


def item_of(name: str) -> dict[str, Any]:
    """What starts the chat `name` again on another host. ValueError: it can't move."""
    if not sessions.is_chat(name):
        raise ValueError("Move host works in chat sessions")
    st, meta = sessions.chat_state(name), sessions.session_meta(name)
    kind = meta.get("agent")
    if not (s := agents.spec(kind)) or not s.movable:
        raise ValueError("Move host works in agent chats")
    if st.get("state") == "working":  # its conversation file is still being written
        raise ValueError("Wait for the agent to finish (or Stop it), then move")
    if not (conv := st.get("resume")):
        raise ValueError("Nothing to move yet: say something first")
    return {"type": kind, "label": meta.get("label") or kind, "from": config.HOST_NAME,
            "folder": config.shorten_home(config.win_path(meta.get("folder", ""))), "yolo": sessions.yolo(name),
            "state": {"resume": conv, "prefs": st.get("prefs") or {}, "name": st.get("name", "")}}


def _tar(item: dict[str, Any], files: dict[str, Path]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = json.dumps(item).encode()
        info = tarfile.TarInfo("item.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
        for rel, f in files.items():
            tar.add(str(f), arcname=f"files/{rel}", recursive=False)
    return buf.getvalue()


def pack(name: str) -> tuple[dict[str, Any], bytes]:
    """The session as its item and a gzipped tar of item.json and files/<path>. ValueError: it can't move."""
    item = item_of(name)
    files = agents.conversation_files(item["type"], name, item["state"]["resume"])
    first = next(iter(files))  # the conversation itself; Claude's sidecar is dropped if it won't fit
    for keep in (files, {first: files[first]}):
        if len(body := _tar(item, keep)) <= MAX:
            return item, body
    raise ValueError("This conversation is too big to move")


def _read(f: IO[bytes] | None, limit: int) -> bytes:
    if f is None:
        raise ValueError("missing item.json")
    data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError("package too big")
    return data


def _conversation_id(item: dict[str, Any]) -> tuple[str, str]:
    raw_state = item.get("state")
    state = cast(dict[str, Any], raw_state) if isinstance(raw_state, dict) else {}
    kind, conv = item.get("type"), str(state.get("resume") or "")
    if kind == "pi":  # its session file's path on the other host: here it goes under this folder's
        conv = conv.replace("\\", "/").rsplit("/", 1)[-1]
    s = agents.spec(kind)
    if not s or not s.movable or conv in (".", "..") or not re.fullmatch(r"[\w.-]+" if kind == "pi" else r"[\w-]+", conv):
        raise ValueError("not an agent chat")
    return s.id, conv


def _arrival_folder(given: str) -> tuple[str, str]:
    """The folder it runs in here, and a warning when its own isn't on this host."""
    expanded = (str(config.HOME) + given[1:]) if (given == "~" or given.startswith(("~/", "~\\"))) else given
    if os.path.isdir(folder := os.path.normpath(expanded)):
        return folder, ""
    return (os.path.normpath(settings.default_folder()),
            f"{given} isn't on {config.HOST_NAME}, so it runs in {settings.default_folder()}")


def _extract(tar: tarfile.TarFile, root: Path, budget: int) -> list[Path]:
    placed: list[Path] = []
    for m in tar.getmembers():
        rel = m.name.removeprefix("files/")
        if not (m.isfile() and m.name.startswith("files/") and (dest := store.safe_join(root, rel))):
            continue
        data = _read(tar.extractfile(m), budget)
        budget -= len(data)
        store.write_bytes(dest, data)
        placed.append(dest)
    return placed


def receive(body: bytes) -> dict[str, Any]:
    """On the host a chat moves to: its files placed, the chat started on its conversation. {session, folder,
    warning}; ValueError for a bad package."""
    try:
        with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as tar:
            raw = _read(tar.extractfile("item.json"), MAX_EXTRACT)
            item = json.loads(raw)
            kind, conv = _conversation_id(item)
            folder, warning = _arrival_folder(str(item.get("folder") or "~"))
            root = agents.conversation_root(kind, folder)
            placed = _extract(tar, root, MAX_EXTRACT - len(raw))
    except (tarfile.TarError, KeyError, AttributeError, ValueError) as e:
        raise ValueError(f"not a moved session ({e})") from e
    want = {"pi": conv, "opencode": f"{conv}.json"}.get(kind)
    conv_file = next((p for p in placed if (p.name == want if want else p.name.endswith(f"{conv}.jsonl"))
                      and (kind == "codex" or p.parent == root)), None)
    if not conv_file:
        raise ValueError("the package had no conversation file")
    state: dict[str, Any] = {"resume": conv, "prefs": item["state"].get("prefs") or {},
                             "name": str(item["state"].get("name") or "")}
    match kind:
        case "codex":
            state["moved"] = {"id": conv, "path": str(conv_file)}
        case "pi":
            state["resume"] = str(conv_file)
            refolder_pi(conv_file, folder)
        case "opencode":
            import_opencode(conv_file, folder)
        case _:
            pass
    src = str(item.get("from") or "another host")
    fallback = f" Its folder on {src}, {item.get('folder')}, isn't on this host." if warning else ""
    note = MOVE_PROMPT.format(src=src, dst=config.HOST_NAME, folder=folder,
                              when=f"{datetime.now().astimezone():%a %Y-%m-%d %H:%M %z}", fallback=fallback)
    name = sessions.start_run(buttons.new_agent_button(kind, note, folder, bool(item.get("yolo"))), state=state)
    return {"session": name, "folder": folder, "warning": warning}


def refolder_pi(f: Path, folder: str) -> None:
    """A moved Pi session file: its header names the folder it now runs in."""
    lines = f.read_text(encoding="utf-8").split("\n")
    try:
        head = json.loads(lines[0])
    except ValueError:
        return
    if isinstance(head, dict) and cast(dict[str, Any], head).get("type") == "session":
        lines[0] = json.dumps({**head, "cwd": folder}, separators=(",", ":"))
        store.write_bytes(f, "\n".join(lines).encode("utf-8"))


def import_opencode(f: Path, folder: str) -> None:
    """A moved OpenCode export into this host's OpenCode, its session now in `folder` (OpenCode lists sessions by it)."""
    d = json.loads(f.read_text(encoding="utf-8"))
    d["info"] = {**d.get("info", {}), "directory": folder, "path": folder.lstrip("/\\")}
    store.write_bytes(f, json.dumps(d).encode("utf-8"))
    exe = agents.find_binary("opencode")
    if not exe:
        raise ValueError(f"OpenCode isn't installed on {config.HOST_NAME}")
    r = subprocess.run([exe, "import", str(f)], cwd=folder, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120, **config.OWN_CONSOLE)
    if r.returncode != 0:
        raise ValueError(f"opencode import failed: {(r.stderr or r.stdout).strip()[-300:]}")
    f.unlink(missing_ok=True)


async def _post(url: str, body: bytes, key: str, host: str) -> dict[str, Any]:
    async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120), cookie_jar=aiohttp.DummyCookieJar()) as s,
                s.post(url, data=body, headers={"Authorization": f"Bearer {key}",
                                                "Content-Type": "application/octet-stream"}) as r):
        if r.status == 404:
            raise ValueError(f"{host}'s Deck is too old for Move host: update it first")
        try:
            raw_res = await r.json(content_type=None)
        except ValueError:
            raw_res = {}
        res: dict[str, Any] = cast(dict[str, Any], raw_res) if isinstance(raw_res, dict) else {}
        if r.status != 200:
            raise ValueError(f"{host}: {res.get('error') or r.status}")
        return res


async def send(name: str, host: str) -> dict[str, Any]:
    """Move this host's session `name` to `host`: {host, session, warning}. ValueError: why it didn't move."""
    peer = next((h for h in settings.hosts()["hosts"] if h["name"] == host), None)
    if not peer:
        raise ValueError(f"No Deck host named {host}")
    if not (key := auth.host_key()):
        raise ValueError("This host has no host key")
    _, body = await asyncio.to_thread(pack, name)
    try:
        res = await _post(peer["url"].rstrip("/") + "/api/move-in", body, key, host)
    except (TimeoutError, aiohttp.ClientError, OSError) as e:
        raise ValueError(f"Couldn't reach {host} ({e.__class__.__name__}): is it online?") from e
    # It runs there now: this tab closes, and not into the trash: restoring it would run the conversation twice
    # (user). Moving it back undoes a move.
    await asyncio.to_thread(sessions.kill_session, name)
    return {"host": host, "session": res.get("session", ""), "warning": res.get("warning", "")}
