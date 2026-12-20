"""Sessions: script keys, shells and terminal agents in tmux; agent chats as detached bridges (deck/bridges.py)."""
import asyncio
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from . import agents, bridges, config, settings, store
from .projects import project_of

SessionState = Literal["needs_you", "your_turn", "working", "idle", "failed", "done"]
STATE_RANK: dict[SessionState, int] = {"needs_you": 0, "your_turn": 1, "working": 2, "idle": 3, "failed": 4, "done": 5}
_ACTIVE_CHAT_STATES: tuple[SessionState, ...] = ("needs_you", "your_turn", "working")


@dataclass(frozen=True, slots=True)
class Session:
    """One tab's row: a chat bridge (kind "chat") or a tmux pane (kind "tmux": attached clients, last screen lines)."""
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


def to_row(s: Session) -> dict[str, Any]:
    """Wire JSON representation shared by chat bridges and tmux panes."""
    return {
        "name": s.name, "label": s.label, "type": s.type, "button": s.button,
        "created": s.created, "activity": s.activity, "running": s.running, "exit": s.exit,
        "attached": s.attached, "deck": s.name.startswith(config.PREFIX), "chat": s.kind == "chat",
        "computer": s.computer, "title": s.title, "project": s.project, "folder": s.folder,
        "status": [], "state": s.state, "preview": s.preview, "snippet": s.snippet, "options": [],
    }


# ---- tmux ----

def msys_command(argv: list[str]) -> str:
    """Windows command line for an MSYS program (single-quoted args with ' as "'")."""
    def arg(a: str) -> str:
        return "".join("\"'\"" if p == "'" else f"'{p}'" for p in re.findall(r"'|[^']+", a)) or "''"
    return " ".join([f'"{argv[0]}"', *map(arg, argv[1:])])


def tmux(*args: str) -> subprocess.CompletedProcess[str]:
    argv = [config.TMUX, *args]
    try:
        return subprocess.run(msys_command(argv) if config.WINDOWS else argv, capture_output=True, encoding="utf-8",
                              errors="replace", stdin=subprocess.DEVNULL, timeout=10, **config.OWN_CONSOLE)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", "tmux timed out")
    except OSError as e:  # no tmux (or unreadable PATH entry): no sessions, not a crashed request
        return subprocess.CompletedProcess(argv, 127, "", f"tmux: {e.strerror or e}")


# Modified keys (Shift+Enter) reach programs that ask for them (Pi warns without it).
EXTENDED_KEYS = (";", "set-option", "-s", "extended-keys", "on")


def start_tmux() -> None:
    """Windows: start the tmux server up front with no pipes so later calls don't block on inherited pipe handles."""
    if config.WINDOWS:
        subprocess.run([config.TMUX, "start-server", ";", "set-option", "-g", "exit-empty", "off",
                        ";", "set-environment", "-g", "-u", "MSYS",
                        ";", "set-environment", "-g", "PATH", os.environ["PATH"]], timeout=10, **config.OWN_CONSOLE,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---- starting sessions ----

def session_name(b: dict[str, Any]) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(b["label"]).lower()).strip("-")[:24] or str(b["id"])
    base = f"{config.PREFIX}{slug}-{time.strftime('%H%M%S')}"
    name, n = base, 2
    while session_exists(name):  # two starts of the same key within one second
        name, n = f"{base}-{n}", n + 1
    return name


def session_env(argv: list[str], name: str = "") -> list[str]:
    """tmux -e flags for a pane running argv; excludes /-looking args from MSYS path conversion on Windows."""
    env = ["-e", "DECK_SESSION=1"]
    if name:
        env += ["-e", f"DECK_SESSION_NAME={name}"]
    keep = [a for a in argv if "/" in a and ";" not in a] if config.WINDOWS else []
    return env + (["-e", "MSYS2_ARG_CONV_EXCL=" + ";".join(keep)] if keep else [])


def _bridge_button(m: dict[str, Any], agent: str, *, resume: bool, model: str = "", keep_bin: bool = True) -> dict[str, Any]:
    raw_bins = m.get("bins")
    mapped = str(cast(dict[str, Any], raw_bins).get(agent) or "").strip() if isinstance(raw_bins, dict) else ""
    chosen_bin = mapped or (str(m.get("bin") or "").strip() if keep_bin else "")
    return {
        "type": agent, "text": "", "resume": resume, "yolo": bool(m.get("yolo")), "chat": True,
        "session": m.get("name", ""), "computer": bool(m.get("computer")),
        **({"clean": True} if m.get("clean") else {}),
        **({"wsl": True, "wsl_cwd": m.get("wsl_cwd") or m.get("cwd") or "~"} if m.get("wsl") else {}),
        **({"bin": chosen_bin} if chosen_bin else {}),
        **({"bins": raw_bins} if isinstance(raw_bins, dict) and raw_bins else {}),
        **({"settings_file": str(m["settings_file"])} if m.get("settings_file") else {}),
        **({"system_prompt": str(m["system_prompt"])} if m.get("system_prompt") else {}),
        **({"model": model} if model else {}),
    }


def _start_chat(b: dict[str, Any], name: str, cwd: str, is_wsl: bool, wsl_cwd: str, state: dict[str, Any] | None) -> str:
    b = {**b, "chat": True, "session": name}
    (config.CHAT_DIR / f"{name}.in.jsonl").unlink(missing_ok=True)
    if state:
        store.write_json(config.CHAT_DIR / f"{name}.state", {"state": "working", "fresh": True, **state},
                         indent=None, trailing_newline=False)
        b = {**b, "resume": True}
    extra: dict[str, Any] = {
        **({"clean": True} if b.get("clean") else {}),
        **({"wsl": True, **({"wsl_cwd": wsl_cwd} if wsl_cwd else {})} if b.get("wsl") else {}),
        **({"bin": b["bin"]} if b.get("bin") else {}),
        **({"bins": b["bins"]} if b.get("bins") else {}),
        **({"settings_file": b["settings_file"]} if b.get("settings_file") else {}),
        **({"system_prompt": b["system_prompt"]} if b.get("system_prompt") else {}),
    }
    bridges.start(name, agents.build_argv(b), cwd, label=b["label"], type=b["type"], button=b.get("id", ""),
                  computer=bool(b.get("computer")), yolo=bool(b.get("yolo")), **extra)
    if b.get("id") not in ("builder", "bug") and not is_wsl:
        settings.remember_folder(cwd)
    return name


def start_run(b: dict[str, Any], state: dict[str, Any] | None = None) -> str:
    """Start b as a detached chat bridge (agents) or a tmux session (scripts/shells)."""
    if not settings.settings().get("hosting", True):
        raise RuntimeError("this PC doesn't host sessions")
    is_wsl = bool(b.get("wsl")) and config.WINDOWS and b["type"] in agents.AGENTS
    wsl_cwd = str(b.get("wsl_cwd") or b.get("cwd") or "~").strip() if is_wsl else ""
    if is_wsl:
        cwd, b = str(config.HOME), {**b, "wsl_cwd": wsl_cwd}
    else:
        cwd = agents.resolve_cwd(b)
        if not os.path.isdir(cwd):
            raise ValueError(f"folder not found: {cwd}")
    name = session_name(b)
    if b["type"] in agents.AGENTS:
        return _start_chat(b, name, cwd, is_wsl, wsl_cwd, state)
    argv = agents.build_argv(b)
    log: list[str] = []
    out: list[str] = []
    if b["type"] == "shell":
        config.run_log(name).parent.mkdir(parents=True, exist_ok=True)
        log = [";", "pipe-pane", "-O", "-t", name,
               f"exec tee -a {shlex.quote(config.tmux_path(config.run_log(name)))} > /dev/null"]
        config.run_files(name).mkdir(parents=True, exist_ok=True)
        out = ["-e", f"DECK_OUT={config.tmux_path(config.run_files(name))}"]
    r = tmux("new-session", "-d", "-s", name, "-c", config.tmux_path(cwd), "-x", "120", "-y", "40", *session_env(argv, name),
             *out, "--", *argv,
             ";", "set-option", "-t", name, "remain-on-exit", "on", ";", "set-option", "-t", name, "status", "off",
             ";", "set-option", "-t", name, "@deck_label", str(b["label"]),
             ";", "set-option", "-t", name, "@deck_type", str(b["type"]),
             ";", "set-option", "-t", name, "@deck_button", str(b.get("id", "")),
             ";", "set-option", "-t", name, "@deck_computer", "",
             ";", "set-option", "-g", "window-size", "latest", *log, *EXTENDED_KEYS)
    if r.returncode:
        raise RuntimeError(r.stderr.strip() or "tmux failed")
    return name


def restart_agent(name: str) -> None:
    """Restart the agent chat bridge in a session (same folder, same YOLO setting), resuming its conversation."""
    if not bridges.exists(name):
        raise ValueError("not an agent session")
    m = bridges.meta(name)
    kind = str(m.get("type") or "")
    if kind not in agents.AGENTS:
        raise ValueError("not an agent session")
    b = _bridge_button({**m, "name": name}, kind, resume=True)
    bridges.stop(name)
    argv = agents.build_argv(b)
    bridges.update(name, argv=argv, pid=bridges.spawn(name, argv, str(m.get("cwd") or config.HOME)),
                   spawned=int(time.time()))


_swap_locks_guard = threading.Lock()
_swap_locks: dict[str, threading.Lock] = {}


def _swap_lock(name: str) -> threading.Lock:
    with _swap_locks_guard:
        return _swap_locks.setdefault(name, threading.Lock())


def _reset_swap_state(name: str, agent: str, old_type: str, model: str) -> dict[str, Any]:
    in_path = config.CHAT_DIR / f"{name}.in.jsonl"
    try:
        in_pos = in_path.stat().st_size
    except OSError:
        in_pos = 0
    st = chat_state(name)
    prefs = cast(dict[str, Any], st["prefs"]) if isinstance(st.get("prefs"), dict) else None
    if agent != old_type:
        for k in ("resume", "thread", "conv", "session_id", "orchestrator", "planner", "executor", "effort", "mode"):
            st.pop(k, None)
        if prefs is not None:
            for k in ("model", "effort", "mode", "orchestrator", "yolo"):
                prefs.pop(k, None)
    if model:
        st["model"] = model
        if prefs is not None:
            prefs.pop("model", None)
    elif agent != old_type:
        st.pop("model", None)
    st["state"], st["command_pos"] = "your_turn", in_pos
    config.CHAT_DIR.mkdir(parents=True, exist_ok=True)
    store.write_json(config.CHAT_DIR / f"{name}.state", st, indent=None, trailing_newline=False)
    return st


def _finish_swap(name: str, agent: str, b: dict[str, Any], cwd: str, st: dict[str, Any],
                 swap_gen: int, *, background: bool, on_done: Callable[[], Any] | None) -> None:
    with _swap_lock(name):
        if not bridges.exists(name) or bridges.meta(name).get("swapping") != swap_gen:
            return
        bridges.stop(name)
        if not bridges.exists(name) or bridges.meta(name).get("swapping") != swap_gen:
            return
        store.write_json(config.CHAT_DIR / f"{name}.state", st, indent=None, trailing_newline=False)
        argv = agents.build_argv(b)
        try:
            pid = bridges.spawn(name, argv, cwd)
        except OSError:
            bridges.update(name, swapping=None)
            if not background:
                raise
            return
        bridges.update(name, type=agent, argv=argv, pid=pid, spawned=int(time.time()), swapping=None)
    if on_done is not None:
        try:
            on_done()
        except RuntimeError:
            return


def swap_agent(name: str, agent: str, model: str = "", *, background: bool = False,
               on_done: Callable[[], Any] | None = None) -> dict[str, Any]:
    """Swap the agent (and optionally model) running in an existing chat session, keeping its folder and chat log."""
    spec = agents.spec(agent)
    if not bridges.exists(name):
        raise ValueError("not an agent session")
    if not spec:
        raise ValueError(f"unknown agent: {agent}")
    if model and not agents.valid_model(agent, model):
        raise ValueError(f"invalid model for {agent}: {model}")
    m = bridges.meta(name)
    old_type = str(m.get("type") or "")
    if old_type not in agents.AGENTS:
        raise ValueError("not an agent session")
    swap_gen = time.time_ns()
    st = _reset_swap_state(name, agent, old_type, model)
    note = f"Switched agent to {spec.name}" + (f" ({model})" if model else "")
    with (config.CHAT_DIR / f"{name}.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"t": "note", "text": note, "ts": int(time.time())}) + "\n")
    bridges.update(name, type=agent, swapping=swap_gen)
    b = _bridge_button({**m, "name": name}, agent, resume=agent == old_type, model=model, keep_bin=agent == old_type)
    cwd = str(m.get("cwd") or config.HOME)
    if background:
        threading.Thread(target=_finish_swap, args=(name, agent, b, cwd, st, swap_gen),
                         kwargs={"background": True, "on_done": on_done}, daemon=True).start()
    else:
        _finish_swap(name, agent, b, cwd, st, swap_gen, background=False, on_done=on_done)
    return {"ok": True, "type": agent, "model": model}


SHELL_SESSION = "deck-shell"


def ensure_shell(new: bool = False) -> str:
    """The Terminal tab's persistent login shell; new=True opens another one (Shell 2, 3, ...)."""
    if not settings.settings().get("hosting", True):
        raise RuntimeError("this PC doesn't host sessions")
    name, label = SHELL_SESSION, "Shell"
    if new:
        n = 2
        while session_exists(f"{SHELL_SESSION}-{n}"):
            n += 1
        name, label = f"{SHELL_SESSION}-{n}", f"Shell {n}"
    if not session_exists(name):
        r = tmux("new-session", "-d", "-s", name, "-c", config.tmux_path(config.HOME), "-x", "120", "-y", "40",
                 *session_env([], name), "--", config.BASH, "-l",
                 ";", "set-option", "-t", name, "@deck_label", label,
                 ";", "set-option", "-t", name, "@deck_type", "terminal",
                 ";", "set-option", "-t", name, "status", "off",
                 ";", "set-option", "-g", "window-size", "latest", *EXTENDED_KEYS)
        if r.returncode:
            raise RuntimeError(r.stderr.strip() or "tmux failed")
    return name


# ---- listing them ----

def pane_subtitle(title: str, path: str, label: str = "") -> str:
    """What the tab's small second line shows: program title, else label, else folder."""
    title = re.sub(r"^(OC \| |π - )", "", re.sub(r"^[^\w~/(\[]+", "", title)).strip()
    title = title.removesuffix(" - " + path.rstrip("/").rsplit("/", 1)[-1])
    if title and title != platform.node():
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


SESSION_FORMAT = "|~|".join(["#{session_name}", "#{session_created}", "#{pane_dead}", "#{pane_dead_status}",
                             "#{session_attached}", "#{window_activity}", "#{@deck_label}", "#{@deck_type}", "#{@deck_button}",
                             "#{pane_title}", "#{pane_current_path}", "#{@deck_title}", "#{@deck_project}",
                             "#{@deck_computer}", "#{@deck_folder}"])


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
    pane = tmux("capture-pane", "-p", "-t", f"={name}:").stdout.splitlines()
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
    )


def bridge_row(name: str) -> dict[str, Any]:
    """A detached chat's wire row."""
    return to_row(_chat_session(name))


def list_sessions() -> list[dict[str, Any]]:
    """Every bridge chat and tmux session on this host with its state, the ones that need you first."""
    r = tmux("list-sessions", "-F", SESSION_FORMAT)
    now = time.time()
    items: list[Session] = [_chat_session(n) for n in bridges.names()]
    if r.returncode == 0:
        items.extend(s for line in r.stdout.splitlines() if (s := _tmux_session(line, now)) is not None)
    items.sort(key=lambda s: (STATE_RANK[s.state], -s.activity))
    return [to_row(s) for s in items]


# ---- typing into one ----

SPECIAL_KEYS = {"enter": "Enter", "esc": "Escape", "ctrlc": "C-c", "tab": "Tab", "up": "Up", "down": "Down"}


def send_input(name: str, text: str = "", key: str = "", enter: bool = False, nav: int | None = None) -> None:
    """Type into a session without attaching; nav steps an arrow menu then sends Enter."""
    if bridges.exists(name):
        if text:
            chat_command(name, {"t": "say", "text": text})
        elif key in ("esc", "ctrlc"):
            chat_command(name, {"t": "abort"})
        return
    target = f"={name}:"
    if nav is not None:
        for _ in range(min(abs(nav), 20)):
            tmux("send-keys", "-t", target, "Down" if nav > 0 else "Up")
        tmux("send-keys", "-t", target, "Enter")
        return
    if text:
        tmux("send-keys", "-t", target, "-l", "--", text[:-1] + "\\;" if text.endswith(";") else text)
    if key:
        if key not in SPECIAL_KEYS:
            raise ValueError(f"unknown key {key}")
        tmux("send-keys", "-t", target, SPECIAL_KEYS[key])
    if enter:
        tmux("send-keys", "-t", target, "Enter")


async def type_line(name: str, text: str) -> None:
    """Type a line into a session and submit it (Enter sent separately so agents don't treat it as a pasted newline)."""
    if bridges.exists(name):
        chat_command(name, {"t": "say", "text": text})
        return
    loop = asyncio.get_running_loop()
    for i in range(0, len(text), 8000):  # Windows command lines stop at 32K characters
        await loop.run_in_executor(None, send_input, name, text[i:i + 8000])
    if text:
        await asyncio.sleep(0.4)
    await loop.run_in_executor(None, lambda: send_input(name, key="enter"))


# ---- their lives ----

def valid_session_name(name: object) -> bool:
    return (isinstance(name, str) and bool(name) and len(name) <= 200 and not name.startswith(".")
            and not any(c in name for c in ("/", "\\", "..", "\x00")))


def session_exists(name: str) -> bool:
    return valid_session_name(name) and (bridges.exists(name) or tmux("has-session", "-t", f"={name}").returncode == 0)


def kill_session(name: str) -> None:
    if not valid_session_name(name):
        raise ValueError("invalid session name")
    if bridges.exists(name):
        bridges.remove(name)
    else:
        tmux("kill-session", "-t", f"={name}")
    files = [config.CHAT_DIR / f"{name}{x}"
             for x in (".jsonl", ".in.jsonl", ".state", ".hooks.jsonl", ".opencode.json", ".statusline")]
    files += [config.run_log(name), config.DATA / f"{name}-context.md", config.DATA / f"{name}-opencode-context.md"]
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-") or "session"
    for _ in range(20):  # Windows: bridge may briefly hold log handles while exiting
        try:
            for f in files:
                f.unlink(missing_ok=True)
            for d in (config.CHAT_DIR / f"{name}.media", config.CHAT_DIR / f"{name}.uploads", config.run_files(name),
                      config.HOME / ".gemini" / "antigravity-cli" / f"deck-{safe}"):
                shutil.rmtree(d, ignore_errors=True)
            return
        except PermissionError:
            time.sleep(0.1)


def rename_session(name: str, title: str) -> None:
    """Set the tab's own name over its program title (empty clears); syncs name to the agent's conversation."""
    title = " ".join(title.split())[:80]
    if bridges.exists(name):
        bridges.update(name, title=title or None)
    else:
        tmux("set-option", "-t", f"={name}:", *(["@deck_title", title] if title else ["-u", "@deck_title"]))
    s = agents.spec(session_meta(name).get("agent")) if title and is_chat(name) else None
    if s and s.rename == "bridge":
        chat_command(name, {"t": "rename", "title": title})
    conv = str(chat_state(name).get("resume") or "") if s and s.rename == "transcript" else ""
    if conv:
        try:
            transcript = next(iter(agents.conversation_files("claude", name, conv).values()))
            with open(transcript, "a", encoding="utf-8") as f:
                f.write(json.dumps({"type": "custom-title", "customTitle": title, "sessionId": conv}) + "\n")
        except (ValueError, OSError):
            return  # nothing said yet (no transcript): the tab keeps its name


# ---- what they are ----

def is_chat(name: str) -> bool:
    return bridges.exists(name)


def _meta_dict(name: str, agent: str, label: str, title: str, folder: str, started: int,
               conversation: str, project: str, computer: bool) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "host": config.HOST_NAME, "session": name, "agent": agent, "label": label, "title": title,
        "folder": folder, "started": started, "conversation": conversation,
        "project": project or project_of(folder), "computer": computer,
    }
    return {k: v for k, v in raw.items() if v}


def session_meta(name: str) -> dict[str, Any]:
    """Session host, agent, title, folder, start time, conversation id, and project; {} if missing."""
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
    r = tmux("display-message", "-p", "-t", f"={name}:", fmt)
    if r.returncode or "|~|" not in r.stdout:
        return {}
    kind, label, title, path, created, project, computer = (r.stdout.strip().split("|~|", 6) + [""] * 7)[:7]
    return _meta_dict(name, kind or "shell", label,
                      str(cs.get("name") or pane_subtitle(title, path, label if kind == "shell" else "")),
                      path, int(created) if created.isdigit() else 0, str(cs.get("resume", "")), project, computer == "1")


def set_session_project(name: str, folder: str = "", project: str = "") -> str:
    """Override a session's project from a folder or explicit name; neither resets to starting folder."""
    if folder:
        project = project_of(folder)
        if not project:
            raise ValueError(f"{folder} is in no project (a git repo, or a folder under home other than the work folder)")
        folder = config.win_path(os.path.expanduser(folder))
    project = " ".join(project.split())[:300]
    if bridges.exists(name):
        bridges.update(name, project=project or None, folder=folder or None)
    else:
        tmux("set-option", "-t", f"={name}:", *(["@deck_project", project] if project else ["-u", "@deck_project"]))
        tmux("set-option", "-t", f"={name}:", *(["@deck_folder", folder] if folder else ["-u", "@deck_folder"]))
    return project or str(session_meta(name).get("project", ""))


def work_folder(path: str) -> str:
    """The folder a session works in, as OS path with forward slashes."""
    return Path(config.win_path(path)).as_posix() if path else ""


def yolo(name: str) -> bool:
    """It skips permission prompts (the YOLO setting it started with)."""
    if bridges.exists(name):
        return bool(bridges.meta(name).get("yolo"))
    start = tmux("display-message", "-p", "-t", f"={name}:", "#{pane_start_command}").stdout
    s = agents.spec(session_meta(name).get("agent"))
    return bool(s) and any(f in start for f in s.yolo)


# ---- their output ----

ANSI = re.compile(r"\x1b(\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(\x07|\x1b\\)|[()][0-9A-Za-z]|[=>78DEHM])")


def run_text(name: str, limit: int = 200_000) -> str | None:
    """A script's output from its log (tail if long), escape codes stripped."""
    try:
        with open(config.run_log(name), "rb") as f:
            f.seek(max(0, f.seek(0, 2) - limit))
            raw = f.read().decode("utf-8", "replace")
    except OSError:
        return None
    lines = ANSI.sub("", raw).replace("\r\n", "\n").split("\n")
    return "\n".join(line.rsplit("\r", 1)[-1] for line in lines)


RUN_FILE = re.compile(r"\w[\w .,()+=-]{0,150}")


def run_files(name: str) -> list[dict[str, Any]]:
    """Unsaved files a script offers in DECK_OUT: [{file, size}]."""
    try:
        found = sorted(config.run_files(name).iterdir())
    except OSError:
        return []
    names = {f.name for f in found}
    return [{"file": f.name, "size": f.stat().st_size} for f in found
            if f.is_file() and RUN_FILE.fullmatch(f.name) and f".{f.name}.saved" not in names]


def run_file(name: str, file: str) -> Path | None:
    """Session `name`'s offered file `file`, or None."""
    if not valid_session_name(name) or not RUN_FILE.fullmatch(file):
        return None
    f = config.run_files(name) / file
    return f if f.is_file() else None


def run_file_saved(name: str, file: str) -> bool:
    """Touch .<file>.saved marker for a script's offered file."""
    f = run_file(name, file)
    if f is None:
        return False
    (f.parent / f".{file}.saved").touch()
    return True


def session_output(name: str) -> str:
    """Plain-text output: chat transcript, script log, or tmux scrollback."""
    if is_chat(name):
        return chat_text(name) + "\n"
    if (log := run_text(name)) is not None:
        return log.rstrip() + "\n"
    return tmux("capture-pane", "-p", "-J", "-S", "-2000", "-t", f"={name}:").stdout.rstrip() + "\n"


def chat_state(name: str) -> dict[str, Any]:
    """A chat session's {state, preview, name} as its bridge last wrote them; {} before it has."""
    cs = store.read_json(config.CHAT_DIR / f"{name}.state", {})
    return cast(dict[str, Any], cs) if isinstance(cs, dict) else {}


def _format_block(b: dict[str, Any]) -> str:
    match b.get("kind"):
        case "text":
            return str(b.get("text", ""))
        case "steps":
            items = cast(list[dict[str, Any]], b.get("items") or [])
            return "\n".join(f"[{s.get('status', 'pending')}] {s.get('title', '')}" for s in items)
        case _:
            return f"[{b.get('name', 'tool')}]"


def chat_text(name: str) -> str:
    """A chat session's conversation as plain text (Copy text), from its bridge's event log."""
    try:
        lines = (config.CHAT_DIR / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    out: list[str | tuple[str, Any]] = []
    msgs: dict[Any, list[dict[str, Any]]] = {}
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        match ev.get("t"):
            case "clear":
                out, msgs = [], {}
            case "user":
                frm = str(ev.get("from") or "")
                mark = f"[from {frm}, not the user] " if re.fullmatch(r"agent in .+|another agent", frm) else ""
                out.append("> " + mark + str(ev.get("text", "")))
            case "msg" if ev.get("blocks") is not None:
                if ev.get("m") not in msgs:
                    out.append(("msg", ev.get("m")))
                msgs[ev.get("m")] = ev["blocks"]
            case "note":
                out.append(f"({ev.get('text', '')})")
            case _:
                pass
    text = [_format_block(b) for x in out
            for b in (msgs.get(x[1], []) if isinstance(x, tuple) else [{"kind": "text", "text": x}])
            if b.get("kind") != "think"]
    return "\n\n".join(t for t in text if t.strip())


def chat_command(name: str, cmd: dict[str, Any]) -> None:
    """Queue a command for a chat session's bridge (it reads its .in.jsonl)."""
    if not valid_session_name(name):
        raise ValueError("invalid session name")
    config.CHAT_DIR.mkdir(parents=True, exist_ok=True)
    with open(config.CHAT_DIR / f"{name}.in.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(cmd, ensure_ascii=False) + "\n")
