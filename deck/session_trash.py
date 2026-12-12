"""Closed sessions' trash: closing an agent chat keeps what starts it again (its agent, folder, YOLO setting, and the
chat's state: its conversation id and its own model and effort choices) for a month. Restore starts it again on that
conversation, as a new tab. One JSON file in DATA per host, newest first: a chat restarts on the host it ran on, so
the page lists each host's trash and sends Restore there (05-tabs.js loadTabTrash). Not a site file (deck/site.py):
shared, a follower's closed chats were overwritten by the writer's list. Plain terminals, and agents outside chat mode,
aren't kept: there is no conversation to go back to."""
import time
import uuid
from pathlib import Path
from typing import Any

from . import agents, buttons, config, sessions, store


def path() -> Path:
    return config.DATA / "session-trash-local.json"


_store = store.TrashStore(path, all_trash=True)


def load() -> list[dict[str, Any]]:
    """The trash, minus entries older than store.KEEP_DELETED."""
    return _store.load()


def keep(name: str) -> dict[str, Any] | None:
    """Before a session closes: its trash entry, or None when it has nothing to resume."""
    if not sessions.is_chat(name):
        return None
    st, meta = sessions.chat_state(name), sessions.session_meta(name)
    kind = meta.get("agent")
    if kind not in agents.AGENTS or not st.get("resume"):
        return None
    bmeta = sessions.bridges.meta(name) if sessions.bridges.exists(name) else {}
    folder = bmeta.get("wsl_cwd") if bmeta.get("wsl") else config.win_path(meta.get("folder", ""))
    item: dict[str, Any] = {
        "id": uuid.uuid4().hex[:10], "host": config.HOST_NAME, "type": kind, "label": meta.get("label") or kind,
        "title": st.get("name") or meta.get("title", ""), "folder": folder,
        "yolo": sessions.yolo(name), "computer": bool(meta.get("computer")),
        **({"clean": True} if bmeta.get("clean") else {}),
        **({"wsl": True} if bmeta.get("wsl") else {}),
        **({"bin": bmeta["bin"]} if bmeta.get("bin") else {}),
        "state": {"resume": st["resume"], "prefs": st.get("prefs") or {}, "name": st.get("name", "")},
        "deleted": time.time(),
    }
    with _store.lock:
        _store.save([item, *_store.load()])
    return item


def restore(id_: str) -> str:
    """Start a trashed session again on its conversation; the new tab's name. StopIteration: no such entry."""
    with _store.lock:
        items = _store.load()
        item = next(x for x in items if x["id"] == id_)
        b = buttons.new_agent_button(item["type"], "", item["folder"], item["yolo"], bool(item.get("computer")),
                                     clean=bool(item.get("clean")), wsl=bool(item.get("wsl")),
                                     bin_name=str(item.get("bin") or ""))
        name = sessions.start_run(b, state=item["state"])
        _store.save([x for x in items if x["id"] != id_])
        return name


def delete(id_: str) -> None:
    with _store.lock:
        _store.save([x for x in _store.load() if x["id"] != id_])


def clear() -> None:
    _store.save([])
