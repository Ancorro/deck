"""The command line that starts a chat with an agent."""
# ruff: noqa: E501
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, cast

from ..core import config, folders, settings, store
from . import agent_catalog, agent_context, agent_models, agent_programs

_DEPLOY = Path(__file__).resolve().parent.parent.parent / "deploy" / "agents"
SAMPLING_PLUGIN = _DEPLOY / "opencode-sampling.js"
PI_NAME = _DEPLOY / "pi-name.ts"
PI_MCP = _DEPLOY / "pi-mcp.ts"
CHAT_BRIDGE = Path(__file__).resolve().parent.parent / "chat_bridge.py"
COMPUTER_MCP = Path(__file__).resolve().parent.parent / "computer_mcp.py"
DECK_MCP = Path(__file__).resolve().parent.parent / "deck_mcp.py"


def _write_note(fname: str, text: str) -> str:
    note = config.DATA / fname
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(text + "\n", encoding="utf-8")
    return note.as_posix()


def _deck_mcp_entry(*, wsl: bool = False) -> dict[str, Any]:
    if wsl:
        return {"command": "python3", "args": [agent_context.win_to_wsl(DECK_MCP.as_posix())]}
    return {"command": sys.executable, "args": [DECK_MCP.as_posix()]}


def _computer_mcp_entry() -> dict[str, Any]:
    cfg = agent_context.computer_config()
    if not cfg:
        raise ValueError("computer use isn't set up on this host (computer.json)")
    return {"command": os.path.expanduser(cfg["python"]),
            "args": [COMPUTER_MCP.as_posix(), Path(config.COMPUTER_FILE).as_posix()]}


def mcp_config_file(*, computer: bool = False, wsl: bool = False) -> tuple[Path, dict[str, dict[str, Any]]]:
    servers: dict[str, dict[str, Any]] = {"deck": _deck_mcp_entry(wsl=wsl)}
    if computer:
        servers["computer"] = _computer_mcp_entry()
    if computer and wsl:
        name = "deck-computer-mcp-wsl.json"
    elif computer:
        name = "deck-computer-mcp.json"
    elif wsl:
        name = "deck-mcp-wsl.json"
    else:
        name = "deck-mcp.json"
    path = config.DATA / name
    store.write_json(path, {"mcpServers": servers}, indent=None, trailing_newline=False)
    return path, servers


def mcp_args(kind: str, *, computer: bool = False, wsl: bool = False) -> list[str]:
    path, _servers = mcp_config_file(computer=computer, wsl=wsl)
    match kind:
        case "claude" | "codex" | "agy" | "acp" | "opencode":
            return ["--mcp-config", path.as_posix()]
        case "pi":
            return ["--mcp-config", path.as_posix(), "-e", str(PI_MCP)]
        case _:
            return []


def _with_role(text: str, role: str) -> str:
    return f"{text}\n\n{role}" if role else text


def context_args(s: agent_catalog.AgentSpec, session: str, *, computer: bool, brain: bool | None = None, wsl: bool = False,
                 role: str = "") -> list[str]:
    if s.context == "env":
        return []
    note = _write_note(f"{session}-context.md",
                       _with_role(agent_context.context_text(s.id, computer=computer, brain=brain, wsl=wsl), role))
    match s.context:
        case "deck-context":
            cmd = agent_programs.acp_command() if s.id == "acp" else ""
            return ["--deck-context", note, *(["--acp-cmd", cmd] if cmd else [])]
        case "append":
            return ["--append-system-prompt", note]


def env_prefix(kind: str, session: str, *, computer: bool, brain: bool | None = None, role: str = "") -> list[str]:
    if kind != "opencode":
        return []
    text = _with_role(agent_context.context_text("opencode", computer=computer, brain=brain), role)
    cfg: dict[str, Any] = {"instructions": [_write_note(f"{session}-opencode-context.md", text)]}
    pw = config.HOME / ".config" / "playwright-mcp.json"
    if pw.exists():
        url = store.read_dict(pw).get("url")
        cfg["mcp"] = {"playwright": {"type": "remote",
                                     "url": url if isinstance(url, str) and url else "http://127.0.0.1:8931/mcp"}}
    cfg["plugin"] = [SAMPLING_PLUGIN.as_uri()]
    return ["env", f"DECK_SAMPLING={config.settings_path().as_posix()}",
            f"DECK_SAMPLING_SKIP={(config.DATA / 'opencode-sampling-skip.json').as_posix()}",
            "OPENCODE_CONFIG_CONTENT=" + json.dumps(cfg)]


def _saved(field: str, kind: str) -> Any:
    row = settings.load_settings().get(field)
    return cast(dict[str, Any], row).get(kind) if isinstance(row, dict) else None


def effort_args(kind: str, level: str | None = None, model: str | None = None) -> list[str]:
    s, level = agent_catalog.spec(kind), level or _saved("effort", kind)
    if not (s and isinstance(level, str)):
        return []
    resolved = model if isinstance(model, str) else str(_saved("model", kind) or "")
    return s.effort_args(level) if level in agent_models.allowed_efforts(kind, resolved) else []


def model_args(kind: str, model: str | None = None) -> list[str]:
    model = model or _saved("model", kind)
    return ["--model", model] if isinstance(model, str) and kind in agent_catalog.AGENTS and agent_catalog.valid_model(kind, model) else []


def _model_effort(s: agent_catalog.AgentSpec, b: dict[str, Any], *, clean: bool = False) -> list[str]:
    kind = s.id
    if clean:
        picked = b.get("model")
        model = ["--model", picked] if isinstance(picked, str) and agent_catalog.valid_model(kind, picked) else []
        lvl = b.get("effort")
        effort = (s.effort_args(lvl)
                  if isinstance(lvl, str) and lvl in agent_models.allowed_efforts(kind, model[1] if model else "") else [])
    else:
        picked = b.get("model") or (_saved("model", "computer") if b.get("computer") and s.computer_home else None)
        model = model_args(kind, picked)
        effort = effort_args(kind, b.get("effort"), model[1] if model else "")
    if kind == "agy" and model and effort:
        if b.get("effort") or not b.get("model"):
            new_m, replaced = re.subn(r"-(low|medium|high|xhigh|max)$", "-" + effort[1], model[1])
            if replaced:
                return [model[0], new_m]
        elif re.search(r"-(low|medium|high|xhigh|max)$", model[1]):
            return model
    return [*model, *effort]


def build_argv(b: dict[str, Any]) -> list[str]:
    kind, text = b["type"], b["text"]
    if kind == "shell":
        args = b.get("args") or ([b["arg"]] if b.get("arg") else [])
        return [config.BASH, "-lc", text, *(["deck", *args] if args else [])]
    s = agent_catalog.SPECS[kind]
    computer, clean = bool(b.get("computer")), bool(b.get("clean"))
    custom_bin = str(b.get("bin") or "").strip()
    session = str(b.get("session") or b.get("id") or "session")
    wsl = bool(b.get("wsl")) and config.WINDOWS
    brain = b["brain"] if isinstance(b.get("brain"), bool) else None
    role = str(b.get("system_prompt") or "").strip()
    args = [*(["--clean"] if clean else []), *(["--bin", custom_bin] if custom_bin else []),
            *([] if clean else context_args(s, session, computer=computer, brain=brain, wsl=wsl, role=role)),
            *(["-e", str(PI_NAME)] if kind == "pi" and not clean else []),
            *(s.yolo if b.get("yolo") else ()), *_model_effort(s, b, clean=clean), *b.get("extra", []),
            *([] if clean else mcp_args(kind, computer=computer, wsl=wsl))]
    resume = "1" if b.get("resume") else "0"
    if wsl:
        wsl_cwd = str(b.get("wsl_cwd") or b.get("cwd") or "~").strip() or "~"
        return [sys.executable, str(CHAT_BRIDGE), "wsl", str(config.CHAT_DIR), session, wsl_cwd,
                "--", kind, resume, text, "--", *args]
    bridge = [sys.executable, str(CHAT_BRIDGE), kind, str(config.CHAT_DIR), session, resume, text, "--", *args]
    login = [] if config.WINDOWS else [config.BASH, "-lc", 'exec "$@"', "deck"]
    prefix = [] if clean else env_prefix(kind, session, computer=computer, brain=brain, role=role)
    return [*prefix, *login, *bridge]


def resolve_cwd(b: dict[str, Any]) -> str:
    default = str(config.HOME) if b["type"] == "shell" else folders.default_folder()
    return os.path.expanduser(b["cwd"] or default)
