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

from ..agents import agent_catalog, agent_context, agent_programs, chat_files
from ..core import auth, config, folders, prompts, store
from ..hosts import host_list, linked_hosts, site
from . import buttons, session_info, session_trash, sessions

MAX = 30 * 1024 * 1024
MAX_EXTRACT = 64 * 1024 * 1024


def item_of(name: str, *, busy_ok: bool = False) -> dict[str, Any]:
    found = session_info.resumable_chat(name)
    if found is None:
        raise ValueError("Move host works in chat sessions")
    st, meta, bmeta = found
    kind = meta.get("agent")
    if not (s := agent_catalog.spec(kind)) or not s.movable:
        raise ValueError("Move host works in agent chats")
    if st.get("state") == "working" and not busy_ok:
        raise ValueError("Wait for the agent to finish (or Stop it), then move")
    if not (conv := st.get("resume")):
        raise ValueError("Nothing to move yet: say something first")
    return {"type": kind, "label": meta.get("label") or kind, "from": config.HOST_NAME,
            "folder": config.shorten_home(config.win_path(meta.get("folder", ""))), "yolo": session_info.yolo(name),
            **({"brain": bmeta["brain"]} if isinstance(bmeta.get("brain"), bool) else {}),
            **({"system_prompt": bmeta["system_prompt"]} if bmeta.get("system_prompt") else {}),
            "title": st.get("name") or meta.get("title", ""),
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


def pack(name: str, *, busy_ok: bool = False) -> tuple[dict[str, Any], bytes]:
    item = item_of(name, busy_ok=busy_ok)
    files = chat_files.conversation_files(item["type"], name, item["state"]["resume"])
    first = next(iter(files))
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
    if kind == "pi":
        conv = conv.replace("\\", "/").rsplit("/", 1)[-1]
    s = agent_catalog.spec(kind)
    if not s or not s.movable or conv in (".", "..") or not re.fullmatch(r"[\w.-]+" if kind == "pi" else r"[\w-]+", conv):
        raise ValueError("not an agent chat")
    return s.id, conv


def _arrival_folder(given: str) -> tuple[str, str]:
    expanded = (str(config.HOME) + given[1:]) if (given == "~" or given.startswith(("~/", "~\\"))) else given
    if os.path.isdir(folder := os.path.normpath(expanded)):
        return folder, ""
    return (os.path.normpath(folders.default_folder()),
            f"{given} isn't on {config.HOST_NAME}, so it runs in {folders.default_folder()}")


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


def _unpack(body: bytes) -> tuple[dict[str, Any], dict[str, Any], str, str, str]:
    """Place a packed chat's files on this host: its item, its state here, its folder, a warning, and the note for its agent."""
    try:
        with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as tar:
            raw = _read(tar.extractfile("item.json"), MAX_EXTRACT)
            item = json.loads(raw)
            kind, conv = _conversation_id(item)
            folder, warning = _arrival_folder(str(item.get("folder") or "~"))
            root = chat_files.conversation_root(kind, folder)
            placed = _extract(tar, root, MAX_EXTRACT - len(raw))
    except (tarfile.TarError, KeyError, AttributeError, ValueError) as e:
        raise ValueError(f"not a moved session ({e})") from e
    if kind == "codex":
        conv_file = (next((p for p in placed if p.name.endswith(f"{conv}.jsonl")), None)
                     or next((p for p in placed if p.name.endswith(f"{conv}.jsonl.zst")), None))
    else:
        want = {"pi": conv, "opencode": f"{conv}.json"}.get(kind)
        conv_file = next((p for p in placed if (p.name == want if want else p.name.endswith(f"{conv}.jsonl"))
                          and p.parent == root), None)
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
    fallback = (" " + prompts.prompt("move_fallback").format(src=src, orig_folder=item.get("folder"))) if warning else ""
    note = prompts.prompt("move_prompt").format(
        src=src, dst=config.HOST_NAME, folder=folder,
        when=f"{datetime.now().astimezone():%a %Y-%m-%d %H:%M %z}", fallback=fallback,
    )
    return item, state, folder, warning, note


def receive(body: bytes) -> dict[str, Any]:
    item, state, folder, warning, note = _unpack(body)
    b = buttons.new_agent_button(item["type"], note, folder, bool(item.get("yolo")))
    if isinstance(item.get("brain"), bool):
        b["brain"] = item["brain"] and agent_context.brain_ready()
    if item.get("system_prompt"):
        b["system_prompt"] = str(item["system_prompt"])
    name = sessions.start_run(b, state=state)
    return {"session": name, "folder": folder, "warning": warning}


def archive(body: bytes) -> dict[str, Any]:
    """Put a packed chat in this host's Archive without starting it. A later copy of the same chat replaces the earlier one."""
    item, state, folder, _warning, note = _unpack(body)
    src = str(item.get("from") or "another host")
    kept = session_trash.add({
        "id": store.new_id(), "host": config.HOST_NAME, "from": src, "src": f"{src}/{item['state']['resume']}",
        "type": item["type"], "label": str(item.get("label") or item["type"]),
        "title": str(item.get("title") or state["name"]), "folder": folder, "yolo": bool(item.get("yolo")), "computer": False,
        **({"brain": item["brain"] and agent_context.brain_ready()} if isinstance(item.get("brain"), bool) else {}),
        **({"system_prompt": str(item["system_prompt"])} if item.get("system_prompt") else {}),
        "note": note, "state": state,
    })
    return {"id": kept["id"]}


async def archive_all() -> dict[str, list[str]]:
    """Copy every chat on this temporary host to a permanent host's Archive. The chats stay open here."""
    if not config.TEMP:
        raise ValueError("only a temporary host archives its chats elsewhere")
    peers = [h for h in await asyncio.to_thread(host_list.peers) if not h.get("temp") and h.get("url")]
    main = (await asyncio.to_thread(site.writer) or {}).get("name")
    peers.sort(key=lambda h: h["name"] != main)
    out: dict[str, list[str]] = {"saved": [], "failed": [], "skipped": []}

    async def one(name: str) -> None:
        meta = await asyncio.to_thread(session_info.session_meta, name)
        spec = agent_catalog.spec(meta.get("agent"))
        if not (await asyncio.to_thread(session_info.chat_state, name)).get("resume"):
            return
        if not spec or not spec.movable:
            out["skipped"].append(f"{name} cannot be archived ({meta.get('agent') or 'unknown'} chats stay on the machine)")
            return
        why = "no permanent host is reachable"
        try:
            _, body = await asyncio.to_thread(pack, name, busy_ok=True)
            for h in peers:
                try:
                    await _post(host_list.peer_url(h, "/api/archive-in"), body, h["name"])
                    out["saved"].append(name)
                    return
                except (TimeoutError, aiohttp.ClientError, OSError, ValueError) as e:
                    why = str(e) or e.__class__.__name__
        except (OSError, ValueError) as e:
            why = str(e)
        out["failed"].append(f"{name}: {why}")

    await asyncio.gather(*(one(n) for n in await asyncio.to_thread(sessions.bridges.names)))
    return out


def refolder_pi(f: Path, folder: str) -> None:
    lines = f.read_text(encoding="utf-8").split("\n")
    try:
        head = json.loads(lines[0])
    except ValueError:
        return
    if isinstance(head, dict) and cast(dict[str, Any], head).get("type") == "session":
        lines[0] = json.dumps({**head, "cwd": folder}, separators=(",", ":"))
        store.write_bytes(f, "\n".join(lines).encode("utf-8"))


def import_opencode(f: Path, folder: str) -> None:
    d = json.loads(f.read_text(encoding="utf-8"))
    d["info"] = {**d.get("info", {}), "directory": folder, "path": folder.lstrip("/\\")}
    store.write_bytes(f, json.dumps(d).encode("utf-8"))
    exe = agent_programs.find_binary("opencode")
    if not exe:
        raise ValueError(f"OpenCode isn't installed on {config.HOST_NAME}")
    r = subprocess.run([exe, "import", str(f)], cwd=folder, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120, **config.OWN_CONSOLE)
    if r.returncode != 0:
        raise ValueError(f"opencode import failed: {(r.stderr or r.stdout).strip()[-300:]}")
    f.unlink(missing_ok=True)


async def _post(url: str, body: bytes, host: str) -> dict[str, Any]:
    async with (aiohttp.ClientSession(
                    connector=aiohttp.TCPConnector(resolver=linked_hosts.SafePeerResolver()),
                    timeout=aiohttp.ClientTimeout(total=120),
                    cookie_jar=aiohttp.DummyCookieJar(),
                    trace_configs=[linked_hosts.no_redirect_trace()],
                ) as s,
                s.post(url, data=body, headers={**auth.host_headers(), "Content-Type": "application/octet-stream"},
                       allow_redirects=False) as r):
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
    hosts_info = await asyncio.to_thread(host_list.hosts)
    peer = next((h for h in hosts_info["hosts"] if h["name"] == host), None)
    if not peer:
        raise ValueError(f"No Deck host named {host}")
    if not await asyncio.to_thread(auth.host_key):
        raise ValueError("This host has no host key")
    _, body = await asyncio.to_thread(pack, name)
    try:
        res = await _post(host_list.peer_url(peer, "/api/move-in"), body, host)
    except (TimeoutError, aiohttp.ClientError, OSError) as e:
        raise ValueError(f"Couldn't reach {host} ({e.__class__.__name__}): is it online?") from e
    await asyncio.to_thread(sessions.kill_session, name)
    return {"host": host, "session": res.get("session", ""), "warning": res.get("warning", "")}
