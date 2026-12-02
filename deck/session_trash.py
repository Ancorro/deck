"""Closed sessions' trash: closing an agent chat keeps what starts it again (its agent, folder, YOLO setting, and the
chat's state: its conversation id and its own model and effort choices) for a month. Restore starts it again on that
conversation, as a new tab. One JSON file in DATA per host, newest first: a chat restarts on the host it ran on, so
the page lists each host's trash and sends Restore there (05-tabs.js loadTabTrash). Not a site file (deck/site.py):
shared, a follower's closed chats were overwritten by the writer's list. Plain terminals, and agents outside chat mode,
aren't kept: there is no conversation to go back to."""
import threading
import time
import uuid

from . import agents, buttons, config, sessions, store

KEEP = store.KEEP_DELETED
_lock = threading.RLock()


def path():
    return config.DATA / "session-trash-local.json"


def load() -> list[dict]:
    """The trash, minus entries older than KEEP."""
    with _lock:
        items = store.read_json(path(), [])
        if not isinstance(items, list):
            return []
        return [x for x in items if isinstance(x, dict) and time.time() - x.get("deleted", 0) < KEEP]


def _save(items: list[dict]) -> None:
    store.write_json(path(), items, indent=1)


def keep(name: str) -> dict | None:
    """Before a session closes: its trash entry, or None when it has nothing to resume."""
    if not sessions.is_chat(name):
        return None
    st, meta = sessions.chat_state(name), sessions.session_meta(name)
    kind = meta.get("agent")
    if kind not in agents.AGENTS or not st.get("resume"):
        return None
    bmeta = sessions.bridges.meta(name) if sessions.bridges.exists(name) else {}
    folder = bmeta.get("wsl_cwd") if bmeta.get("wsl") else config.win_path(meta.get("folder", ""))
    item = {"id": uuid.uuid4().hex[:10], "host": config.HOST_NAME, "type": kind, "label": meta.get("label") or kind,
            "title": st.get("name") or meta.get("title", ""), "folder": folder,
            "yolo": sessions.yolo(name), "computer": bool(meta.get("computer")),
            **({"clean": True} if bmeta.get("clean") else {}),
            **({"wsl": True} if bmeta.get("wsl") else {}),
            **({"bin": bmeta["bin"]} if bmeta.get("bin") else {}),
            "state": {"resume": st["resume"], "prefs": st.get("prefs") or {}, "name": st.get("name", "")},
            "deleted": time.time()}
    with _lock:
        _save([item, *load()])
    return item


def restore(id_: str) -> str:
    """Start a trashed session again on its conversation; the new tab's name. StopIteration: no such entry."""
    with _lock:
        items = load()
        item = next(x for x in items if x["id"] == id_)
        b = buttons.new_agent_button(item["type"], "", item["folder"], item["yolo"], bool(item.get("computer")),
                                     clean=bool(item.get("clean")), wsl=bool(item.get("wsl")),
                                     bin_name=str(item.get("bin") or ""))
        name = sessions.start_run(b, state=item["state"])
        _save([x for x in items if x["id"] != id_])
        return name


def delete(id_: str) -> None:
    with _lock:
        _save([x for x in load() if x["id"] != id_])


def clear() -> None:
    with _lock:
        _save([])
