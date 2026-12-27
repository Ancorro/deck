import time
from pathlib import Path
from typing import Any

from ..agents import agent_catalog
from ..core import config, store
from . import buttons, session_fork, session_info, sessions


def path() -> Path:
    return config.DATA / "session-trash-local.json"


_store = store.TrashStore(path, all_trash=True)


def load() -> list[dict[str, Any]]:
    return _store.load()


def _snapshot(name: str) -> dict[str, Any] | None:
    found = session_info.resumable_chat(name)
    if found is None:
        return None
    st, meta, bmeta = found
    kind = meta.get("agent")
    if kind not in agent_catalog.AGENTS or not st.get("resume"):
        return None
    folder = bmeta.get("wsl_cwd") if bmeta.get("wsl") else config.win_path(meta.get("folder", ""))
    item: dict[str, Any] = {
        "id": store.new_id(), "host": config.HOST_NAME, "type": kind, "label": meta.get("label") or kind,
        "title": st.get("name") or meta.get("title", ""), "folder": folder,
        "yolo": session_info.yolo(name), "computer": bool(meta.get("computer")),
        **({"clean": True} if bmeta.get("clean") else {}),
        **({"brain": bmeta["brain"]} if isinstance(bmeta.get("brain"), bool) else {}),
        **({"system_prompt": bmeta["system_prompt"]} if bmeta.get("system_prompt") else {}),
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


def add(item: dict[str, Any]) -> dict[str, Any]:
    """Archive a chat that came from another host, replacing an earlier copy of it (same `src`)."""
    item = {**item, "deleted": time.time()}
    with _store.lock:
        _store.save([item, *(x for x in _store.load_for_write() if x.get("src") != item["src"])])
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
    b = buttons.new_agent_button(item["type"], str(item.get("note") or ""), item["folder"], item["yolo"],
                                 bool(item.get("computer")), clean=bool(item.get("clean")), wsl=bool(item.get("wsl")),
                                 bin_name=str(item.get("bin") or ""))
    if isinstance(item.get("brain"), bool):
        b["brain"] = item["brain"]
    if item.get("system_prompt"):
        b["system_prompt"] = str(item["system_prompt"])
    return sessions.start_run(b, state=item["state"])


def delete(id_: str) -> None:
    _store.delete_item(id_, forever=True)


def clear() -> None:
    _store.save([])
