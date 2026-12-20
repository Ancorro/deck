"""Script keys (buttons): store, validation as a ShellButton | AgentButton union, and built-in keys."""
from __future__ import annotations

import json
import re
import threading
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

from . import agents, config, settings, site, store

if TYPE_CHECKING:
    from .agents import AgentKind

_lock = threading.RLock()
_ID_RE = re.compile(r"[\w-]{1,64}")
_BIN_RE = re.compile(r"[\w./-]{1,120}")


@dataclass(frozen=True, slots=True)
class ShellButton:
    id: str
    label: str
    type: Literal["shell"]
    cwd: str
    text: str
    host: str
    fields: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "label": self.label, "type": self.type, "cwd": self.cwd, "text": self.text,
                "yolo": False, "host": self.host, "fields": list(self.fields)}


@dataclass(frozen=True, slots=True)
class AgentButton:
    id: str
    label: str
    type: AgentKind
    cwd: str
    text: str
    yolo: bool
    host: str
    clean: bool = False
    wsl: bool = False
    bin: str = ""
    pick_agent: bool = False
    agents: tuple[AgentKind, ...] = ()
    bins: tuple[tuple[AgentKind, str], ...] = ()
    model_level: str = ""
    model: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "label": self.label, "type": self.type, "cwd": self.cwd, "text": self.text,
            "yolo": self.yolo, "host": self.host, "fields": [],
            **({"clean": True} if self.clean else {}),
            **({"wsl": True} if self.wsl else {}),
            **({"bin": self.bin} if self.bin else {}),
            **({"pick_agent": True} if self.pick_agent else {}),
            **({"agents": list(self.agents)} if self.agents else {}),
            **({"bins": dict(self.bins)} if self.bins else {}),
            **({"model_level": self.model_level} if self.model_level else {}),
            **({"model": self.model} if self.model else {}),
        }


Button = ShellButton | AgentButton


def _flag(raw: dict[str, Any], key: str) -> bool:
    return str(raw.get(key, False)).lower() in ("1", "true", "on")


def load_buttons() -> list[dict[str, Any]]:
    raw = store.read_json(config.buttons_path(), [])
    if not isinstance(raw, list):
        return []
    return [cast(dict[str, Any], b) for b in cast(list[Any], raw)
            if isinstance(b, dict) and cast(dict[str, Any], b).get("type") in agents.TYPES]


def save_buttons(buttons: list[dict[str, Any]]) -> None:
    store.write_json(config.buttons_path(), buttons, indent=2)
    site.note_write("buttons.json")


def clean_fields(raw: Any) -> list[str]:
    """A script key's named inputs, passed as "$1", "$2"...: a list, or comma-separated."""
    items = cast(list[Any], raw) if isinstance(raw, list) else str(raw or "").split(",")
    return [str(x).strip()[:60] for x in items if str(x).strip()][:6]


def valid_bin(name: str) -> bool:
    return not name or bool(_BIN_RE.fullmatch(name))


def resolve_bin(b: dict[str, Any], agent: str, orig_type: str = "") -> str:
    """Custom CLI binary for agent on button b: per-agent bins map, else single bin when keeping the button's type."""
    raw_bins = b.get("bins")
    if isinstance(raw_bins, dict):
        mapped = str(cast(dict[str, Any], raw_bins).get(agent) or "").strip()
        if mapped:
            return mapped
    base = orig_type or str(b.get("type") or "")
    return str(b.get("bin") or "").strip() if agent == base else ""


def _parse_agents(raw: Any) -> tuple[AgentKind, ...]:
    if not raw:
        return ()
    if not isinstance(raw, list):
        raise ValueError("invalid agents")
    out: list[AgentKind] = []
    for item in cast(list[Any], raw):
        s = str(item).strip()
        if s not in agents.AGENTS:
            raise ValueError(f"invalid agent: {s}")
        if s not in out:
            out.append(s)
    return tuple(out)


def _parse_bins(raw: Any) -> tuple[tuple[AgentKind, str], ...]:
    if not raw:
        return ()
    if not isinstance(raw, dict):
        raise ValueError("invalid bins")
    out: list[tuple[AgentKind, str]] = []
    for k, v in cast(dict[str, Any], raw).items():
        ks, vs = str(k).strip(), str(v or "").strip()
        if ks not in agents.AGENTS:
            raise ValueError(f"invalid bin agent: {ks}")
        if not valid_bin(vs):
            raise ValueError("invalid bin")
        if vs:
            out.append((ks, vs))
    return tuple(out)


def _parse_model_fields(raw: dict[str, Any], kind: AgentKind) -> tuple[str, str]:
    raw_level, raw_model = raw.get("model_level", ""), raw.get("model", "")
    if (raw_level is not None and not isinstance(raw_level, str)) or (
        raw_model is not None and not isinstance(raw_model, str)
    ):
        raise ValueError("invalid model_level or model")
    model_level, model = (raw_level or "").strip(), (raw_model or "").strip()
    if model_level and model_level not in settings.MODEL_LEVELS:
        raise ValueError(f"model_level must be one of {settings.MODEL_LEVELS}")
    if model and (not agents.valid_model(kind, model)
                  or (kind == "opencode" and ("/" not in model or not all(model.split("/", 1))))):
        raise ValueError("OpenCode model must use provider/model" if kind == "opencode"
                         else f"{kind} model must be a model ID or blank")
    return model_level, model


def parse_button(raw: dict[str, Any]) -> Button:
    """Validate user input into a typed ShellButton or AgentButton. Raises ValueError."""
    label = str(raw.get("label", "")).strip()
    kind = raw.get("type")
    if not label:
        raise ValueError("label required")
    if kind not in agents.TYPES:
        raise ValueError(f"type must be one of {agents.TYPES}")
    text = str(raw.get("text", "")).strip()
    bid = raw.get("id")
    if bid:
        if not isinstance(bid, str) or not _ID_RE.fullmatch(bid):
            raise ValueError("invalid button id")
    else:
        bid = uuid.uuid4().hex[:8]
    cwd, host = str(raw.get("cwd", "")).strip(), str(raw.get("host", "")).strip()
    if kind == "shell":
        if not text:
            raise ValueError("shell button needs a command")
        return ShellButton(id=bid, label=label, type="shell", cwd=cwd, text=text, host=host,
                           fields=tuple(clean_fields(raw.get("fields"))))
    bin_name = str(raw.get("bin", "")).strip()
    if not valid_bin(bin_name):
        raise ValueError("invalid bin")
    model_level, model = _parse_model_fields(raw, kind)
    return AgentButton(id=bid, label=label, type=kind, cwd=cwd, text=text, yolo=_flag(raw, "yolo"),
                       host=host, clean=_flag(raw, "clean"), wsl=_flag(raw, "wsl"), bin=bin_name,
                       pick_agent=_flag(raw, "pick_agent"), agents=_parse_agents(raw.get("agents")),
                       bins=_parse_bins(raw.get("bins")), model_level=model_level, model=model)


def clean_button(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate user input into a stored button dict. Raises ValueError."""
    return parse_button(raw).to_dict()


def asks(b: dict[str, Any]) -> bool:
    """A script key that prompts for arguments when run."""
    return b.get("type") == "shell" and (bool(b.get("fields")) or bool(re.search(r"\$(\d|\{\d\}|@)", str(b.get("text", "")))))


def run_arg(body: dict[str, Any]) -> dict[str, list[str]]:
    """One-off arguments of an asking script key, keeping blank interior boxes and dropping trailing blanks."""
    raw = body.get("args")
    args = [str(x).strip() for x in cast(list[Any], raw)][:9] if isinstance(raw, list) else [str(body.get("arg", "")).strip()]
    while args and not args[-1]:
        args.pop()
    return {"args": args} if args else {}


def upsert_button(raw: dict[str, Any]) -> dict[str, Any]:
    b = clean_button(raw)
    with _lock:
        buttons = load_buttons()
        idx = next((i for i, x in enumerate(buttons) if x["id"] == b["id"]), None)
        if idx is None:
            buttons.append(b)
        else:
            buttons[idx] = b
        save_buttons(buttons)
    return b


def delete_button(button_id: str) -> None:
    with _lock:
        save_buttons([b for b in load_buttons() if b["id"] != button_id])


# ---- built-in keys ----

BUILDER_PROMPT = """You are the Deck key builder. Read ./AGENTS.md first; it explains how to write the script and \
register the key.
The user wants this key:

{request}"""


def builder_button(request: str, agent: str = "claude") -> dict[str, Any]:
    request = request.strip()
    if not request:
        raise ValueError("describe the key you want")
    s = agents.spec(agent)
    if not s:
        raise ValueError(f"agent must be one of {', '.join(agents.AGENTS)}")
    b = clean_button({"id": "builder", "label": f"Key builder ({s.id})", "type": s.id, "cwd": config.KEYS_DIR,
                      "text": BUILDER_PROMPT.format(request=request)})
    if s.writable_root:  # deck-key writes buttons.json, outside the agent's workspace sandbox
        b["extra"] = [a.format(json.dumps(config.DATA.as_posix())) for a in s.writable_root]
    return b


BUG_PROMPT = """You are Deck's bug fixer, in Deck's own checkout. The user pressed the bug button and reported this:

{report}

Read ./AGENTS.md first and follow it. Find the cause, fix it, add a regression test where practical, run the tests,
check it on a test Deck, and commit the fix locally. Wait to push or run `deploy/update-all` until the user asks.
If the report is
unclear, ask one short question first. Reply at the end in a few lines: what was wrong and what changed."""


def bug_button(report: str, agent: str | None = None) -> dict[str, Any]:
    report = report.strip()
    if not report:
        raise ValueError("describe the bug")
    kind = (agent or str(settings.settings().get("agent") or "claude")).strip()
    if kind not in agents.AGENTS:
        raise ValueError(f"agent must be one of {', '.join(agents.AGENTS)}")
    return clean_button({"id": "bug", "label": "Bug fix", "type": kind, "cwd": str(config.REPO), "yolo": True,
                         "text": BUG_PROMPT.format(report=report)})


def new_agent_button(agent: str, text: str = "", cwd: str = "", yolo: bool = False, computer: bool = False,
                     *, clean: bool = False, wsl: bool = False, bin_name: str = "") -> dict[str, Any]:
    """One-off agent session from the pad's New key; blank text = empty interactive session."""
    s = agents.spec(agent)
    if not s:
        raise ValueError(f"agent must be one of {', '.join(agents.AGENTS)}")
    b = clean_button({"id": "new", "label": s.name, "type": s.id, "cwd": cwd, "text": text, "yolo": yolo,
                      "clean": clean, "wsl": wsl, "bin": bin_name})
    if not computer:
        return b
    return {**b, "label": "Computer" if s.computer_home else f"Computer ({s.name})", "computer": True}
