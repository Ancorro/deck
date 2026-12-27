import asyncio
import contextlib
import json
import os
import re
import shlex
import threading
import time
from collections.abc import Callable
from typing import Any, cast

from ..agents import agent_catalog, agent_context, agent_launch, agent_models, bridges, chat_files
from ..core import config, folders, settings
from . import buttons, open_sessions, session_info, tmux
from .projects import project_of


def _has_kept_files(name: str) -> bool:
    chat = config.CHAT_DIR
    return any(p.exists() for p in (chat / f"{name}.jsonl", chat / f"{name}.state", chat / f"{name}.uploads",
                                    config.run_log(name), config.run_files(name)))


def session_name(b: dict[str, Any]) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(b["label"]).lower()).strip("-")[:24] or str(b["id"])
    base = f"{config.PREFIX}{slug}-{time.strftime('%H%M%S')}"
    name, n = base, 2
    while session_info.session_exists(name) or _has_kept_files(name):
        name, n = f"{base}-{n}", n + 1
    return name


def _bridge_tail_args(argv: object) -> list[str]:
    if not isinstance(argv, list):
        return []
    args = cast(list[Any], argv)
    for i in range(len(args) - 1, -1, -1):
        if args[i] == "--":
            return [a for a in args[i + 1:] if isinstance(a, str)]
    return [a for a in args if isinstance(a, str)]


def _saved_model(m: dict[str, Any], agent: str) -> str:
    raw = str(m.get("model") or "").strip()
    if raw and agent_catalog.valid_model(agent, raw):
        return raw
    args = _bridge_tail_args(m.get("argv"))
    for i, tok in enumerate(args[:-1]):
        if tok == "--model" and agent_catalog.valid_model(agent, args[i + 1].strip()):
            return args[i + 1].strip()
    return ""


def _extract_effort_from_argv(argv: object, spec: Any, allowed: tuple[str, ...]) -> str:
    if len(spec.effort_flag) != 2 or "{}" not in spec.effort_flag[1]:
        return ""
    flag, tmpl = spec.effort_flag
    prefix, _, suffix = tmpl.partition("{}")
    args = _bridge_tail_args(argv)
    for i, tok in enumerate(args[:-1]):
        if tok != flag:
            continue
        val = args[i + 1].strip()
        if val.startswith(prefix) and val.endswith(suffix):
            cand = val[len(prefix):len(val) - len(suffix) if suffix else None]
            if cand in allowed:
                return cand
    return ""


def _saved_effort(m: dict[str, Any], agent: str) -> str:
    spec = agent_catalog.spec(agent)
    allowed = agent_models.allowed_efforts(agent) if spec else ()
    if not spec or not allowed:
        return ""
    raw = str(m.get("effort") or "").strip()
    return raw if raw in allowed else _extract_effort_from_argv(m.get("argv"), spec, allowed)


def _bridge_button(m: dict[str, Any], agent: str, *, resume: bool, model: str = "", keep_bin: bool = True) -> dict[str, Any]:
    raw_bins = m.get("bins")
    orig_type = str(m.get("type") or "") if keep_bin else ""
    same_agent = keep_bin and agent == orig_type
    chosen_bin = buttons.resolve_bin(m, agent, orig_type)
    chosen_model = model or (_saved_model(m, agent) if same_agent else "")
    chosen_effort = "" if model else (_saved_effort(m, agent) if same_agent else "")
    saved_extra = list(m["extra"]) if same_agent and isinstance(m.get("extra"), list) and m["extra"] else []
    return {
        "type": agent, "text": "", "resume": resume, "yolo": bool(m.get("yolo")), "chat": True,
        "session": m.get("name", ""), "computer": bool(m.get("computer")),
        **({"clean": True} if m.get("clean") else {}),
        **({"brain": m["brain"]} if isinstance(m.get("brain"), bool) else {}),
        **({"system_prompt": m["system_prompt"]} if m.get("system_prompt") else {}),
        **({"wsl": True, "wsl_cwd": m.get("wsl_cwd") or m.get("cwd") or "~"} if m.get("wsl") else {}),
        **({"bin": chosen_bin} if chosen_bin else {}),
        **({"bins": raw_bins} if isinstance(raw_bins, dict) and raw_bins else {}),
        **({"model": chosen_model} if chosen_model else {}),
        **({"effort": chosen_effort} if chosen_effort else {}),
        **({"extra": saved_extra} if saved_extra else {}),
    }


def _start_chat(b: dict[str, Any], name: str, cwd: str, is_wsl: bool, wsl_cwd: str, state: dict[str, Any] | None) -> str:
    b = {**b, "chat": True, "session": name}
    (config.CHAT_DIR / f"{name}.in.jsonl").unlink(missing_ok=True)
    if state:
        session_info.write_chat_state(name, {"state": "working", "fresh": True, **state})
        b = {**b, "resume": True}
    extra: dict[str, Any] = {
        **({"clean": True} if b.get("clean") else {}),
        **({"brain": b["brain"]} if isinstance(b.get("brain"), bool) else {}),
        **({"system_prompt": b["system_prompt"]} if b.get("system_prompt") else {}),
        **({"wsl": True, **({"wsl_cwd": wsl_cwd} if wsl_cwd else {})} if b.get("wsl") else {}),
        **({"bin": b["bin"]} if b.get("bin") else {}),
        **({"bins": b["bins"]} if b.get("bins") else {}),
        **({"model": b["model"]} if b.get("model") else {}),
        **({"effort": b["effort"]} if b.get("effort") else {}),
        **({"extra": list(b["extra"])} if isinstance(b.get("extra"), list) and b["extra"] else {}),
    }
    bridges.start(name, agent_launch.build_argv(b), cwd, label=b["label"], type=b["type"], button=b.get("id", ""),
                  computer=bool(b.get("computer")), yolo=bool(b.get("yolo")), **extra)
    if b.get("id") not in ("builder", "bug", "ui") and not is_wsl:
        folders.remember_folder(cwd)
    return name


def start_run(b: dict[str, Any], state: dict[str, Any] | None = None) -> str:
    if not settings.settings().get("hosting", True):
        raise RuntimeError("this PC doesn't host sessions")
    is_wsl = bool(b.get("wsl")) and config.WINDOWS and b["type"] in agent_catalog.AGENTS
    wsl_cwd = str(b.get("wsl_cwd") or b.get("cwd") or "~").strip() if is_wsl else ""
    if is_wsl:
        cwd, b = str(config.HOME), {**b, "wsl_cwd": wsl_cwd}
    else:
        cwd = agent_launch.resolve_cwd(b)
        if not os.path.isdir(cwd):
            raise ValueError(f"folder not found: {cwd}")
    name = session_name(b)
    if b["type"] in agent_catalog.AGENTS:
        return _start_chat(b, name, cwd, is_wsl, wsl_cwd, state)
    argv = agent_launch.build_argv(b)
    out: list[str] = []
    opts = [";", "set-option", "-t", name, "remain-on-exit", "on",
            ";", "set-option", "-t", name, "@deck_label", str(b["label"]),
            ";", "set-option", "-t", name, "@deck_type", str(b["type"]),
            ";", "set-option", "-t", name, "@deck_button", str(b.get("id", "")),
            ";", "set-option", "-t", name, "@deck_computer", ""]
    if b["type"] == "shell":
        config.run_log(name).parent.mkdir(parents=True, exist_ok=True)
        config.run_files(name).mkdir(parents=True, exist_ok=True)
        out = ["-e", f"DECK_OUT={config.tmux_path(config.run_files(name))}"]
        opts += [";", "pipe-pane", "-O", "-t", name,
                 f"exec tee -a {shlex.quote(config.tmux_path(config.run_log(name)))} > /dev/null"]
    tmux.spawn(name, cwd, argv, extra_env=out, opts=opts)
    return name


_swap_locks_guard = threading.Lock()
_swap_locks: dict[str, threading.Lock] = {}


def _swap_lock(name: str) -> threading.Lock:
    with _swap_locks_guard:
        return _swap_locks.setdefault(name, threading.Lock())


def restart_agent(name: str) -> None:
    with _swap_lock(name):
        if not bridges.exists(name):
            raise ValueError("not an agent session")
        m = bridges.meta(name)
        kind = str(m.get("type") or "")
        if kind not in agent_catalog.AGENTS:
            raise ValueError("not an agent session")
        b = _bridge_button({**m, "name": name}, kind, resume=True)
        bridges.stop(name)
        argv = agent_launch.build_argv(b)
        bridges.update(name, argv=argv, pid=bridges.spawn(name, argv, str(m.get("cwd") or config.HOME)),
                       spawned=int(time.time()))


def _reset_swap_state(name: str, agent: str, old_type: str, model: str, note: str) -> dict[str, Any]:
    in_path = config.CHAT_DIR / f"{name}.in.jsonl"
    try:
        in_pos = in_path.stat().st_size
    except OSError:
        in_pos = 0
    st = session_info.chat_state(name)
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
    st["state"], st["command_pos"], st["swap_note"] = "your_turn", in_pos, note
    session_info.write_chat_state(name, st)
    return st


def _finish_swap(name: str, agent: str, b: dict[str, Any], cwd: str, st: dict[str, Any],
                 swap_gen: int, *, background: bool, on_done: Callable[[], Any] | None) -> None:
    with _swap_lock(name):
        if not bridges.exists(name) or bridges.meta(name).get("swapping") != swap_gen:
            return
        bridges.stop(name)
        if not bridges.exists(name) or bridges.meta(name).get("swapping") != swap_gen:
            return
        session_info.write_chat_state(name, st)
        argv = agent_launch.build_argv(b)
        try:
            pid = bridges.spawn(name, argv, cwd)
        except OSError:
            bridges.update(name, swapping=None)
            if not background:
                raise
            return
        bridges.update(name, type=agent, argv=argv, pid=pid, spawned=int(time.time()), swapping=None,
                       model=b.get("model") or None, effort=b.get("effort") or None)
    if on_done is not None:
        with contextlib.suppress(RuntimeError):
            on_done()


def swap_agent(name: str, agent: str, model: str = "", *, background: bool = False,
               on_done: Callable[[], Any] | None = None) -> dict[str, Any]:
    spec = agent_catalog.spec(agent)
    if not bridges.exists(name):
        raise ValueError("not an agent session")
    if not spec:
        raise ValueError(f"unknown agent: {agent}")
    if model and not agent_catalog.valid_model(agent, model):
        raise ValueError(f"invalid model for {agent}: {model}")
    m = bridges.meta(name)
    old_type = str(m.get("type") or "")
    if old_type not in agent_catalog.AGENTS:
        raise ValueError("not an agent session")
    swap_gen = time.time_ns()
    note = f"Switched agent to {spec.name}" + (f" ({model})" if model else "")
    st = _reset_swap_state(name, agent, old_type, model, note)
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


def start_shell(name: str, label: str, cwd: str, title: str = "", project: str = "") -> str:
    folder = cwd if cwd and os.path.isdir(cwd) else str(config.HOME)
    opts = [";", "set-option", "-t", name, "@deck_label", label,
            ";", "set-option", "-t", name, "@deck_type", "terminal"]
    if title:
        opts += [";", "set-option", "-t", name, "@deck_title", title]
    if project:
        opts += [";", "set-option", "-t", name, "@deck_project", project]
    tmux.spawn(name, folder, [config.BASH, "-l"], env_argv=[], opts=opts)
    return name


def ensure_shell(new: bool = False, cwd: str = "") -> str:
    if not settings.settings().get("hosting", True):
        raise RuntimeError("this PC doesn't host sessions")
    folder = os.path.expanduser(cwd.strip()) if cwd.strip() else str(config.HOME)
    if cwd.strip() and not os.path.isdir(folder):
        raise ValueError(f"folder not found: {folder}")
    name, label = SHELL_SESSION, "Shell"
    if new:
        n = 2
        while session_info.session_exists(f"{SHELL_SESSION}-{n}"):
            n += 1
        name, label = f"{SHELL_SESSION}-{n}", f"Shell {n}"
    if not session_info.session_exists(name):
        start_shell(name, label, folder)
        if cwd.strip():
            folders.remember_folder(folder)
    return name


SPECIAL_KEYS = {"enter": "Enter", "esc": "Escape", "ctrlc": "C-c", "tab": "Tab", "up": "Up", "down": "Down"}


def send_input(name: str, text: str = "", key: str = "", enter: bool = False, nav: int | None = None) -> None:
    if bridges.exists(name):
        if text:
            bridges.chat_command(name, {"t": "say", "text": text})
        elif key in ("esc", "ctrlc"):
            bridges.chat_command(name, {"t": "abort"})
        return
    target = f"={name}:"
    if nav is not None:
        for _ in range(min(abs(nav), 20)):
            tmux.run("send-keys", "-t", target, "Down" if nav > 0 else "Up")
        tmux.run("send-keys", "-t", target, "Enter")
        return
    if text:
        tmux.run("send-keys", "-t", target, "-l", "--", text[:-1] + "\\;" if text.endswith(";") else text)
    if key:
        if key not in SPECIAL_KEYS:
            raise ValueError(f"unknown key {key}")
        tmux.run("send-keys", "-t", target, SPECIAL_KEYS[key])
    if enter:
        tmux.run("send-keys", "-t", target, "Enter")


async def type_line(name: str, text: str) -> None:
    if await asyncio.to_thread(bridges.exists, name):
        await asyncio.to_thread(bridges.chat_command, name, {"t": "say", "text": text})
        return
    loop = asyncio.get_running_loop()
    for i in range(0, len(text), 8000):
        await loop.run_in_executor(None, send_input, name, text[i:i + 8000])
    if text:
        await asyncio.sleep(0.4)
    await loop.run_in_executor(None, lambda: send_input(name, key="enter"))


def kill_session(name: str) -> None:
    if not bridges.valid_session_name(name):
        raise ValueError("invalid session name")
    open_sessions.forget(name)
    with _swap_lock(name):
        if bridges.exists(name):
            bridges.remove(name)
        else:
            tmux.run("kill-session", "-t", f"={name}")
        session_info.forget_chat_state(name)
        tmux.forget_pane(name)
    with _swap_locks_guard:
        _swap_locks.pop(name, None)


def rename_session(name: str, title: str) -> None:
    title = " ".join(title.split())[:80]
    if bridges.exists(name):
        bridges.update(name, title=title or None)
    else:
        tmux.set_option(name, "@deck_title", title)
    s = agent_catalog.spec(session_info.session_meta(name).get("agent")) if title and session_info.is_chat(name) else None
    if s and s.rename == "bridge":
        bridges.chat_command(name, {"t": "rename", "title": title})
    conv = str(session_info.chat_state(name).get("resume") or "") if s and s.rename == "transcript" else ""
    if conv:
        try:
            transcript = next(iter(chat_files.conversation_files("claude", name, conv).values()))
            with open(transcript, "a", encoding="utf-8") as f:
                f.write(json.dumps({"type": "custom-title", "customTitle": title, "sessionId": conv}) + "\n")
        except (ValueError, OSError):
            return


def set_session_project(name: str, folder: str = "", project: str = "") -> str:
    if folder:
        expanded = config.win_path(os.path.expanduser(folder))
        project = project_of(folder)
        if not project and not os.path.isdir(expanded):
            raise ValueError(f"folder not found: {folder}")
        folder = expanded
        if os.path.isdir(expanded):
            folders.remember_folder(expanded)
    project = " ".join(project.split())[:300]
    if bridges.exists(name):
        bridges.update(name, project=project or None, folder=folder or None)
    else:
        tmux.set_option(name, "@deck_project", project)
        tmux.set_option(name, "@deck_folder", folder)
    return project or str(session_info.session_meta(name).get("project", ""))


def session_brain(name: str) -> dict[str, Any]:
    m = bridges.meta(name) if bridges.exists(name) else {}
    if not m.get("brain") or not agent_context.brain_ready():
        return {"brain": False}
    return {"brain": True, "subagent": agent_context.brain_subagent_text(wsl=bool(m.get("wsl")))}


def set_session_brain(name: str, on: bool) -> bool:
    if not bridges.exists(name) or bridges.meta(name).get("clean"):
        raise ValueError("The second brain works in agent chats")
    if on and not agent_context.brain_ready():
        raise ValueError(f"No second brain folder on {config.HOST_NAME}: set DECK_BRAIN")
    m = bridges.meta(name)
    if bool(m.get("brain")) != on:
        bridges.update(name, brain=on)
        bridges.chat_command(name, {"t": "attach", "text": agent_context.brain_text(on, wsl=bool(m.get("wsl"))),
                            "from": "second brain", "key": "brain"})
    return on
