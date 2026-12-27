from __future__ import annotations

import copy
import json
import re
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from ..agents import agent_catalog, model_prefs
from ..core import changes, config, prompts, settings, store
from . import custom_ui

if TYPE_CHECKING:
    from ..agents.agent_catalog import AgentKind

_lock = threading.RLock()
_CACHE: store.FileCache[list[dict[str, Any]]] = store.FileCache()
_ID_RE = re.compile(r"[\w-]{1,64}")
_BIN_RE = re.compile(r"[\w./-]{1,120}")


def _flag(raw: dict[str, Any], key: str) -> bool:
    return str(raw.get(key, False)).lower() in ("1", "true", "on")


def _filter_buttons(raw: Any) -> list[dict[str, Any]]:
    return [b for b in store.dict_list(raw) if b.get("type") in agent_catalog.TYPES]


def load_buttons() -> list[dict[str, Any]]:
    def _read(p: Path) -> list[dict[str, Any]]:
        return _filter_buttons(store.read_json(p, []))
    return _CACHE.get(config.buttons_path(), _read, clone=copy.deepcopy)


def _load_buttons_for_write() -> list[dict[str, Any]]:
    p = config.buttons_path()
    if (hit := _CACHE.peek(p, clone=copy.deepcopy)) is not None:
        return hit
    raw = store.read_json_strict(p, [])
    if not isinstance(raw, list):
        raise ValueError("buttons.json must contain a JSON list")
    items = _filter_buttons(raw)
    _CACHE.set(p, items, clone=copy.deepcopy)
    return items


def save_buttons(buttons: list[dict[str, Any]]) -> None:
    p = config.buttons_path()
    with _lock:
        store.write_json(p, buttons, indent=2)
        _CACHE.set(p, buttons, clone=copy.deepcopy)
    changes.saved("buttons.json")


def clean_fields(raw: Any) -> list[str]:
    items = cast(list[Any], raw) if isinstance(raw, list) else str(raw or "").split(",")
    return [str(x).strip()[:60] for x in items if str(x).strip()][:6]


def valid_bin(name: str) -> bool:
    return not name or bool(_BIN_RE.fullmatch(name))


def resolve_bin(b: dict[str, Any], agent: str, orig_type: str = "") -> str:
    raw_bins = b.get("bins")
    if isinstance(raw_bins, dict):
        mapped = str(cast(dict[str, Any], raw_bins).get(agent) or "").strip()
        if mapped:
            return mapped
    base = orig_type or str(b.get("type") or "")
    return str(b.get("bin") or "").strip() if agent == base else ""


def _parse_agents(raw: Any) -> list[AgentKind]:
    if not raw:
        return []
    if not isinstance(raw, list):
        raise ValueError("invalid agents")
    out: list[AgentKind] = []
    for item in cast(list[Any], raw):
        s = str(item).strip()
        if s not in agent_catalog.AGENTS:
            raise ValueError(f"invalid agent: {s}")
        if s not in out:
            out.append(s)
    return out


def _parse_bins(raw: Any) -> dict[str, str]:
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("invalid bins")
    out: dict[str, str] = {}
    for k, v in cast(dict[str, Any], raw).items():
        ks, vs = str(k).strip(), str(v or "").strip()
        if ks not in agent_catalog.AGENTS:
            raise ValueError(f"invalid bin agent: {ks}")
        if not valid_bin(vs):
            raise ValueError("invalid bin")
        if vs:
            out[ks] = vs
    return out


def _parse_model_fields(raw: dict[str, Any], kind: AgentKind) -> tuple[str, str]:
    raw_level, raw_model = raw.get("model_level", ""), raw.get("model", "")
    if (raw_level is not None and not isinstance(raw_level, str)) or (
        raw_model is not None and not isinstance(raw_model, str)
    ):
        raise ValueError("invalid model_level or model")
    model_level, model = (raw_level or "").strip(), (raw_model or "").strip()
    if model_level and model_level not in model_prefs.MODEL_LEVELS:
        raise ValueError(f"model_level must be one of {model_prefs.MODEL_LEVELS}")
    if model and (not agent_catalog.valid_model(kind, model)
                  or (kind == "opencode" and ("/" not in model or not all(model.split("/", 1))))):
        raise ValueError("OpenCode model must use provider/model" if kind == "opencode"
                         else f"{kind} model must be a model ID or blank")
    return model_level, model


def clean_button(raw: dict[str, Any]) -> dict[str, Any]:
    label = str(raw.get("label", "")).strip()
    kind = raw.get("type")
    if not label:
        raise ValueError("label required")
    if kind not in agent_catalog.TYPES:
        raise ValueError(f"type must be one of {agent_catalog.TYPES}")
    text = str(raw.get("text", "")).strip()
    bid = raw.get("id")
    if bid:
        if not isinstance(bid, str) or not _ID_RE.fullmatch(bid):
            raise ValueError("invalid button id")
    else:
        bid = store.new_id(8)
    cwd, host = str(raw.get("cwd", "")).strip(), str(raw.get("host", "")).strip()
    if kind == "shell":
        if not text:
            raise ValueError("shell button needs a command")
        return {"id": bid, "label": label, "type": "shell", "cwd": cwd, "text": text,
                "yolo": False, "host": host, "fields": clean_fields(raw.get("fields"))}
    bin_name = str(raw.get("bin", "")).strip()
    if not valid_bin(bin_name):
        raise ValueError("invalid bin")
    allowed_agents = _parse_agents(raw.get("agents"))
    bins = _parse_bins(raw.get("bins"))
    model_level, model = _parse_model_fields(raw, kind)
    return {
        "id": bid, "label": label, "type": kind, "cwd": cwd, "text": text,
        "yolo": _flag(raw, "yolo"), "host": host, "fields": [],
        **({"clean": True} if _flag(raw, "clean") else {}),
        **({"wsl": True} if _flag(raw, "wsl") else {}),
        **({"bin": bin_name} if bin_name else {}),
        **({"pick_agent": True} if _flag(raw, "pick_agent") else {}),
        **({"agents": allowed_agents} if allowed_agents else {}),
        **({"bins": bins} if bins else {}),
        **({"model_level": model_level} if model_level else {}),
        **({"model": model} if model else {}),
    }


def asks(b: dict[str, Any]) -> bool:
    return b.get("type") == "shell" and (bool(b.get("fields")) or bool(re.search(r"\$(\d|\{\d\}|@)", str(b.get("text", "")))))


def run_arg(body: dict[str, Any]) -> dict[str, list[str]]:
    raw = body.get("args")
    args = [str(x).strip() for x in cast(list[Any], raw)][:9] if isinstance(raw, list) else [str(body.get("arg", "")).strip()]
    while args and not args[-1]:
        args.pop()
    return {"args": args} if args else {}


def upsert_button(raw: dict[str, Any]) -> dict[str, Any]:
    b = clean_button(raw)
    with _lock:
        buttons = _load_buttons_for_write()
        idx = next((i for i, x in enumerate(buttons) if x["id"] == b["id"]), None)
        if idx is None:
            buttons.append(b)
        else:
            buttons[idx] = b
        save_buttons(buttons)
    return b


def delete_button(button_id: str) -> None:
    with _lock:
        save_buttons([b for b in _load_buttons_for_write() if b["id"] != button_id])


def builder_button(request: str, agent: str = "claude") -> dict[str, Any]:
    request = request.strip()
    if not request:
        raise ValueError("describe the key you want")
    s = agent_catalog.spec(agent)
    if not s:
        raise ValueError(f"agent must be one of {', '.join(agent_catalog.AGENTS)}")
    b = clean_button({"id": "builder", "label": f"Key builder ({s.id})", "type": s.id, "cwd": config.KEYS_DIR,
                      "text": prompts.prompt("builder_prompt").format(request=request)})
    if s.writable_root:
        b["extra"] = [a.format(json.dumps(config.DATA.as_posix())) for a in s.writable_root]
    return b


def ui_button(request: str, agent: str = "", ui: str = "") -> dict[str, Any]:
    """A chat that builds a custom interface, or changes the one named by ui."""
    request = request.strip()
    if not request:
        raise ValueError("describe the interface you want")
    s = settings.settings()
    kind = (agent or str(s.get("agent") or "claude")).strip()
    if kind not in agent_catalog.AGENTS:
        raise ValueError(f"agent must be one of {', '.join(agent_catalog.AGENTS)}")
    if ui:
        custom_ui.get(ui)
    Path(config.UI_DIR).mkdir(parents=True, exist_ok=True)
    which = f"Change the custom interface `{ui}`." if ui else "Make a new custom interface."
    return clean_button({"id": "ui", "label": "Custom interface", "type": kind, "cwd": config.UI_DIR, "yolo": s["yolo"],
                         "text": prompts.prompt("ui_prompt").format(which=which, request=request)})


def bug_button(report: str, agent: str | None = None) -> dict[str, Any]:
    report = report.strip()
    if not report:
        raise ValueError("describe the bug")
    kind = (agent or str(settings.settings().get("agent") or "claude")).strip()
    if kind not in agent_catalog.AGENTS:
        raise ValueError(f"agent must be one of {', '.join(agent_catalog.AGENTS)}")
    return clean_button({"id": "bug", "label": "Bug fix", "type": kind, "cwd": str(config.REPO), "yolo": True,
                         "text": prompts.prompt("bug_prompt").format(report=report)})


def new_agent_button(agent: str, text: str = "", cwd: str = "", yolo: bool = False, computer: bool = False,
                     *, clean: bool = False, wsl: bool = False, bin_name: str = "") -> dict[str, Any]:
    s = agent_catalog.spec(agent)
    if not s:
        raise ValueError(f"agent must be one of {', '.join(agent_catalog.AGENTS)}")
    b = clean_button({"id": "new", "label": s.name, "type": s.id, "cwd": cwd, "text": text, "yolo": yolo,
                      "clean": clean, "wsl": wsl, "bin": bin_name})
    if not computer:
        return b
    return {**b, "label": "Computer" if s.computer_home else f"Computer ({s.name})", "computer": True}
