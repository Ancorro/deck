import time
from pathlib import Path
from typing import Any

from . import agents, buttons, config, session_fork, sessions, store


def path() -> Path:
    return config.DATA / "session-trash-local.json"


_store = store.TrashStore(path, all_trash=True)


def load() -> list[dict[str, Any]]:
    return _store.load()


def _snapshot(name: str) -> dict[str, Any] | None:
    found = sessions.resumable_chat(name)
    if found is None:
        return None
    st, meta, bmeta = found
    kind = meta.get("agent")
    if kind not in agents.AGENTS or not st.get("resume"):
        return None
    folder = bmeta.get("wsl_cwd") if bmeta.get("wsl") else config.win_path(meta.get("folder", ""))
    item: dict[str, Any] = {
        "id": store.new_id(), "host": config.HOST_NAME, "type": kind, "label": meta.get("label") or kind,
        "title": st.get("name") or meta.get("title", ""), "folder": folder,
        "yolo": sessions.yolo(name), "computer": bool(meta.get("computer")),
        **({"clean": True} if bmeta.get("clean") else {}),
        **({"wsl": True} if bmeta.get("wsl") else {}),
        **({"bin": bmeta["bin"]} if bmeta.get("bin") else {}),
        "state": {"resume": st["resume"], "prefs": st.get("prefs") or {}, "name": st.get("name", "")},
        "deleted": time.time(),
    }
    return item


def fork(name: str) -> dict[str, str]:
    item = _snapshot(name)
    if not item or item["type"] != "codex" or item.get("wsl"):
        raise ValueError("Fork requires a saved native Codex chat")
    state = item["state"]
    meta = sessions.bridges.meta(name)
    state["prefs"] = {**{k: meta[k] for k in ("model", "effort") if meta.get(k)}, **state["prefs"]}
    state["resume"] = session_fork.fork_codex(state["resume"], item["folder"])
    state["name"] = "Fork · " + (item["title"] or item["label"])
    return {"session": _launch(item)}


def keep(name: str) -> dict[str, Any] | None:
    if not (item := _snapshot(name)):
        return None
    with _store.lock:
        _store.save([item, *_store.load_for_write()])
    return item


def restore(id_: str) -> str:
    with _store.lock:
        items = _store.load_for_write()
        item = next((x for x in items if x["id"] == id_), None)
        if item is None:
            raise FileNotFoundError("no such closed session")
    name = _launch(item)
    _store.delete_item(id_, forever=True)
    return name


def _launch(item: dict[str, Any]) -> str:
    b = buttons.new_agent_button(item["type"], "", item["folder"], item["yolo"], bool(item.get("computer")),
                                 clean=bool(item.get("clean")), wsl=bool(item.get("wsl")),
                                 bin_name=str(item.get("bin") or ""))
    return sessions.start_run(b, state=item["state"])


def delete(id_: str) -> None:
    _store.delete_item(id_, forever=True)


def clear() -> None:
    _store.save([])
