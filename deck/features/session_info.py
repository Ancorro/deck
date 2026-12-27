"""What each session is and what state it is in, for the session list and for one session."""
import copy
import platform
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from ..agents import agent_catalog, agent_context, bridges
from ..core import config, store
from . import tmux
from .projects import project_of

SessionState = Literal["needs_you", "your_turn", "working", "idle", "failed", "done"]
STATE_RANK: dict[SessionState, int] = {"needs_you": 0, "your_turn": 1, "working": 2, "idle": 3, "failed": 4, "done": 5}
_ACTIVE_CHAT_STATES: tuple[SessionState, ...] = ("needs_you", "your_turn", "working")

_STATE_CACHE: store.PathCache[dict[str, Any]] = store.PathCache()


@dataclass(frozen=True, slots=True)
class Session:
    kind: Literal["chat", "tmux"]
    name: str
    label: str
    type: str
    button: str
    created: int
    activity: int
    running: bool
    exit: int | None
    computer: bool
    title: str
    project: str
    folder: str
    state: SessionState
    preview: str
    attached: int = 0
    snippet: str = ""
    brain: bool | None = None


def to_row(s: Session) -> dict[str, Any]:
    return {
        "name": s.name, "label": s.label, "type": s.type, "button": s.button,
        "created": s.created, "activity": s.activity, "running": s.running, "exit": s.exit,
        "attached": s.attached, "deck": s.name.startswith(config.PREFIX), "chat": s.kind == "chat",
        "computer": s.computer, "title": s.title, "project": s.project, "folder": s.folder,
        "status": [], "state": s.state, "preview": s.preview, "snippet": s.snippet, "options": [],
        **({"brain": s.brain} if s.brain is not None else {}),
    }


def write_chat_state(name: str, st: dict[str, Any]) -> None:
    config.CHAT_DIR.mkdir(parents=True, exist_ok=True)
    p = config.CHAT_DIR / f"{name}.state"
    store.write_json(p, st, indent=None, trailing_newline=False)
    _STATE_CACHE.set(p, st, clone=copy.deepcopy)


_NODE_NAME = platform.node()


def pane_subtitle(title: str, path: str, label: str = "") -> str:
    title = re.sub(r"^(OC \| |π - )", "", re.sub(r"^[^\w~/(\[]+", "", title)).strip()
    title = title.removesuffix(" - " + path.rstrip("/").rsplit("/", 1)[-1])
    if title and title != _NODE_NAME:
        return title[:60]
    if label:
        return label[:60]
    return config.shorten_home(config.win_path(path))


def _tmux_status(pane: list[str], idle_s: float, dead: bool, exit_code: int | None) -> tuple[SessionState, str, str]:
    lines = [ln.rstrip() for ln in pane if ln.strip()]
    preview = lines[-1][:160] if lines else ""
    snippet = "\n".join(lines[-4:])
    state: SessionState = ("done" if exit_code == 0 else "failed") if dead else ("working" if idle_s < 4 else "idle")
    return state, preview, snippet


def _parse_int(v: str, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _tmux_session(line: str, now: float) -> Session | None:
    parts = (line.split("|~|", 14) + [""] * 15)[:15]
    (name, created, dead, exit_status, attached, activity, label, kind, button, title, path,
     mine, project, computer, folder) = parts
    if not name:
        return None
    created_i = _parse_int(created)
    activity_i = _parse_int(activity, created_i)
    exit_code = _parse_int(exit_status) if exit_status and exit_status.lstrip("-").isdigit() else None
    pane = tmux.pane_lines(name, activity_i, dead, exit_status)
    state, preview, snippet = _tmux_status(pane, now - activity_i, dead == "1", exit_code)
    return Session(
        kind="tmux", name=name, label=label or name, type=kind or "shell", button=button,
        created=created_i, activity=activity_i, running=dead != "1", exit=exit_code,
        attached=_parse_int(attached), computer=bool(computer),
        title=mine or pane_subtitle(title, path, label if kind == "shell" else ""),
        project=project or project_of(path), folder=work_folder(folder or path),
        state=state, preview=preview, snippet=snippet,
    )


def _chat_session(name: str) -> Session:
    m, cs = bridges.meta(name), chat_state(name)
    running = bridges.alive(name)
    created = int(m.get("created") or 0)
    try:
        activity = int((config.CHAT_DIR / f"{name}.jsonl").stat().st_mtime)
    except OSError:
        activity = created
    code = None if running else bridges.exit_code(name)
    if not running and (bool(m.get("swapping")) or (code is None and time.time() - created < 15 and not cs)):
        running = True
    if running:
        raw_st = cs.get("state")
        state: SessionState = raw_st if raw_st in _ACTIVE_CHAT_STATES else "your_turn"
        preview = str(cs.get("preview", ""))
    else:
        state = "done" if code == 0 or (code is None and cs.get("state") == "done") else "failed"
        code = code if code is not None else (0 if state == "done" else 1)
        preview = str(cs.get("preview") or bridges.log_tail(name, 300).strip())
    path = config.tmux_path(str(m.get("cwd", "")))
    return Session(
        kind="chat", name=name, label=str(m.get("label") or name), type=str(m.get("type") or "claude"),
        button=str(m.get("button", "")), created=created, activity=activity, running=running, exit=code,
        computer=bool(m.get("computer")), title=str(m.get("title") or cs.get("name") or pane_subtitle("", path)),
        project=str(m.get("project") or project_of(path)), folder=work_folder(str(m.get("folder") or m.get("cwd", ""))),
        state=state, preview=preview[-160:],
        brain=bool(m.get("brain")) if agent_context.brain_ready() and not m.get("clean") else None,
    )


def bridge_row(name: str) -> dict[str, Any]:
    return to_row(_chat_session(name))


def list_sessions(*, polled: bool = False) -> list[dict[str, Any]]:
    now = time.time()
    items: list[Session] = [_chat_session(n) for n in bridges.names()]
    items += [s for line in tmux.session_lines(throttle_empty=polled) if (s := _tmux_session(line, now)) is not None]
    items.sort(key=lambda s: (STATE_RANK[s.state], -s.activity))
    return [to_row(s) for s in items]


def session_exists(name: str) -> bool:
    return bridges.valid_session_name(name) and (
        bridges.exists(name) or tmux.run("has-session", "-t", f"={name}").returncode == 0)


def is_chat(name: str) -> bool:
    return bridges.exists(name)


def resumable_chat(name: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]] | None:
    if not is_chat(name):
        return None
    return chat_state(name), session_meta(name), (bridges.meta(name) if bridges.exists(name) else {})


def _meta_dict(name: str, agent: str, label: str, title: str, folder: str, started: int,
               conversation: str, project: str, computer: bool) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "host": config.HOST_NAME, "session": name, "agent": agent, "label": label, "title": title,
        "folder": folder, "started": started, "conversation": conversation,
        "project": project or project_of(folder), "computer": computer,
    }
    return {k: v for k, v in raw.items() if v}


def session_meta(name: str) -> dict[str, Any]:
    cs = chat_state(name)
    if bridges.exists(name):
        m = bridges.meta(name)
        path = config.tmux_path(str(m.get("cwd", "")))
        return _meta_dict(name, str(m.get("type", "")), str(m.get("label", "")),
                          str(m.get("title") or cs.get("name") or pane_subtitle("", path)), path,
                          int(m.get("created") or 0), str(cs.get("resume", "")), str(m.get("project", "")),
                          bool(m.get("computer")))
    fmt = "|~|".join(["#{@deck_type}", "#{@deck_label}", "#{pane_title}", "#{pane_current_path}", "#{session_created}",
                      "#{@deck_project}", "#{@deck_computer}"])
    r = tmux.run("display-message", "-p", "-t", f"={name}:", fmt)
    if r.returncode or "|~|" not in r.stdout:
        return {}
    kind, label, title, path, created, project, computer = (r.stdout.strip().split("|~|", 6) + [""] * 7)[:7]
    return _meta_dict(name, kind or "shell", label,
                      str(cs.get("name") or pane_subtitle(title, path, label if kind == "shell" else "")),
                      path, int(created) if created.isdigit() else 0, str(cs.get("resume", "")), project, computer == "1")


def work_folder(path: str) -> str:
    return Path(config.win_path(path)).as_posix() if path else ""


def yolo(name: str) -> bool:
    if bridges.exists(name):
        return bool(bridges.meta(name).get("yolo"))
    start = tmux.run("display-message", "-p", "-t", f"={name}:", "#{pane_start_command}").stdout
    s = agent_catalog.spec(session_meta(name).get("agent"))
    return bool(s) and any(f in start for f in s.yolo)


def forget_chat_state(name: str) -> None:
    _STATE_CACHE.invalidate(config.CHAT_DIR / f"{name}.state")


def chat_state(name: str) -> dict[str, Any]:
    return _STATE_CACHE.get(config.CHAT_DIR / f"{name}.state", store.read_dict, clone=copy.deepcopy)
