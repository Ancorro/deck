import asyncio
import contextlib
import copy
import ctypes
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from . import agents, bridges, buttons, config, settings, store
from .projects import project_of

SessionState = Literal["needs_you", "your_turn", "working", "idle", "failed", "done"]
STATE_RANK: dict[SessionState, int] = {"needs_you": 0, "your_turn": 1, "working": 2, "idle": 3, "failed": 4, "done": 5}
_ACTIVE_CHAT_STATES: tuple[SessionState, ...] = ("needs_you", "your_turn", "working")

valid_session_name = bridges.valid_session_name
chat_command = bridges.chat_command

_STATE_CACHE: store.PathCache[dict[str, Any]] = store.PathCache()
_OPEN_CACHE: store.FileCache[dict[str, Any]] = store.FileCache()
_tmux_pane_lock = threading.Lock()
_tmux_pane_cache: dict[str, tuple[int, str, str, list[str]]] = {}
_tmux_empty_until = 0.0
_boot_id_val: str | None = None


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


def to_row(s: Session) -> dict[str, Any]:
    return {
        "name": s.name, "label": s.label, "type": s.type, "button": s.button,
        "created": s.created, "activity": s.activity, "running": s.running, "exit": s.exit,
        "attached": s.attached, "deck": s.name.startswith(config.PREFIX), "chat": s.kind == "chat",
        "computer": s.computer, "title": s.title, "project": s.project, "folder": s.folder,
        "status": [], "state": s.state, "preview": s.preview, "snippet": s.snippet, "options": [],
    }


def msys_command(argv: list[str]) -> str:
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
    except OSError as e:
        return subprocess.CompletedProcess(argv, 127, "", f"tmux: {e.strerror or e}")


EXTENDED_KEYS = (";", "set-option", "-s", "extended-keys", "on")


def start_tmux() -> None:
    if config.WINDOWS:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run([config.TMUX, "start-server", ";", "set-option", "-g", "exit-empty", "off",
                            ";", "set-environment", "-g", "-u", "MSYS",
                            ";", "set-environment", "-g", "PATH", os.environ["PATH"]], timeout=10, **config.OWN_CONSOLE,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def session_name(b: dict[str, Any]) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(b["label"]).lower()).strip("-")[:24] or str(b["id"])
    base = f"{config.PREFIX}{slug}-{time.strftime('%H%M%S')}"
    name, n = base, 2
    while session_exists(name):
        name, n = f"{base}-{n}", n + 1
    return name


def session_env(argv: list[str], name: str = "") -> list[str]:
    env = ["-e", "DECK_SESSION=1"]
    if name:
        env += ["-e", f"DECK_SESSION_NAME={name}"]
    if not config.WINDOWS:
        return env
    keep = [a for a in argv if "/" in a and ";" not in a]
    if any("/" in a and ";" in a for a in argv):
        keep.append("/")
    return env + (["-e", "MSYS2_ARG_CONV_EXCL=" + ";".join(dict.fromkeys(keep))] if keep else [])


def _write_chat_state(name: str, st: dict[str, Any]) -> None:
    config.CHAT_DIR.mkdir(parents=True, exist_ok=True)
    p = config.CHAT_DIR / f"{name}.state"
    store.write_json(p, st, indent=None, trailing_newline=False)
    _STATE_CACHE.set(p, st, clone=copy.deepcopy)


def _bridge_tail_args(argv: object) -> list[str]:
    if not isinstance(argv, list):
        return []
    for i in range(len(argv) - 1, -1, -1):
        if argv[i] == "--":
            return [a for a in argv[i + 1:] if isinstance(a, str)]
    return [a for a in argv if isinstance(a, str)]


def _saved_model(m: dict[str, Any], agent: str) -> str:
    raw = str(m.get("model") or "").strip()
    if raw and agents.valid_model(agent, raw):
        return raw
    args = _bridge_tail_args(m.get("argv"))
    for i, tok in enumerate(args[:-1]):
        if tok == "--model" and agents.valid_model(agent, args[i + 1].strip()):
            return args[i + 1].strip()
    return ""


def _extract_effort_from_argv(argv: object, spec: Any) -> str:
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
            if cand in spec.efforts:
                return cand
    return ""


def _saved_effort(m: dict[str, Any], agent: str) -> str:
    spec = agents.spec(agent)
    if not spec or not spec.efforts:
        return ""
    raw = str(m.get("effort") or "").strip()
    return raw if raw in spec.efforts else _extract_effort_from_argv(m.get("argv"), spec)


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
        _write_chat_state(name, {"state": "working", "fresh": True, **state})
        b = {**b, "resume": True}
    extra: dict[str, Any] = {
        **({"clean": True} if b.get("clean") else {}),
        **({"wsl": True, **({"wsl_cwd": wsl_cwd} if wsl_cwd else {})} if b.get("wsl") else {}),
        **({"bin": b["bin"]} if b.get("bin") else {}),
        **({"bins": b["bins"]} if b.get("bins") else {}),
        **({"model": b["model"]} if b.get("model") else {}),
        **({"effort": b["effort"]} if b.get("effort") else {}),
        **({"extra": list(b["extra"])} if isinstance(b.get("extra"), list) and b["extra"] else {}),
    }
    bridges.start(name, agents.build_argv(b), cwd, label=b["label"], type=b["type"], button=b.get("id", ""),
                  computer=bool(b.get("computer")), yolo=bool(b.get("yolo")), **extra)
    if b.get("id") not in ("builder", "bug") and not is_wsl:
        settings.remember_folder(cwd)
    return name


def _spawn_tmux(name: str, cwd: str, argv: list[str], *, env_argv: list[str] | None = None,
                extra_env: list[str] | None = None, opts: list[str] | None = None) -> None:
    global _tmux_empty_until
    _tmux_empty_until = 0.0
    r = tmux("new-session", "-d", "-s", name, "-c", config.tmux_path(cwd), "-x", "120", "-y", "40",
             *session_env(argv if env_argv is None else env_argv, name), *(extra_env or ()), "--", *argv,
             ";", "set-option", "-t", name, "status", "off",
             ";", "set-option", "-g", "window-size", "latest", *(opts or ()), *EXTENDED_KEYS)
    if r.returncode:
        raise RuntimeError(r.stderr.strip() or "tmux failed")


def start_run(b: dict[str, Any], state: dict[str, Any] | None = None) -> str:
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
    _spawn_tmux(name, cwd, argv, extra_env=out, opts=opts)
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
        if kind not in agents.AGENTS:
            raise ValueError("not an agent session")
        b = _bridge_button({**m, "name": name}, kind, resume=True)
        bridges.stop(name)
        argv = agents.build_argv(b)
        bridges.update(name, argv=argv, pid=bridges.spawn(name, argv, str(m.get("cwd") or config.HOME)),
                       spawned=int(time.time()))


def _reset_swap_state(name: str, agent: str, old_type: str, model: str, note: str) -> dict[str, Any]:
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
    st["state"], st["command_pos"], st["swap_note"] = "your_turn", in_pos, note
    _write_chat_state(name, st)
    return st


def _finish_swap(name: str, agent: str, b: dict[str, Any], cwd: str, st: dict[str, Any],
                 swap_gen: int, *, background: bool, on_done: Callable[[], Any] | None) -> None:
    with _swap_lock(name):
        if not bridges.exists(name) or bridges.meta(name).get("swapping") != swap_gen:
            return
        bridges.stop(name)
        if not bridges.exists(name) or bridges.meta(name).get("swapping") != swap_gen:
            return
        _write_chat_state(name, st)
        argv = agents.build_argv(b)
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


def _start_shell(name: str, label: str, cwd: str, title: str = "", project: str = "") -> str:
    folder = cwd if cwd and os.path.isdir(cwd) else str(config.HOME)
    opts = [";", "set-option", "-t", name, "@deck_label", label,
            ";", "set-option", "-t", name, "@deck_type", "terminal"]
    if title:
        opts += [";", "set-option", "-t", name, "@deck_title", title]
    if project:
        opts += [";", "set-option", "-t", name, "@deck_project", project]
    _spawn_tmux(name, folder, [config.BASH, "-l"], env_argv=[], opts=opts)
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
        while session_exists(f"{SHELL_SESSION}-{n}"):
            n += 1
        name, label = f"{SHELL_SESSION}-{n}", f"Shell {n}"
    if not session_exists(name):
        _start_shell(name, label, folder)
        if cwd.strip():
            settings.remember_folder(folder)
    return name


_open_lock = threading.Lock()
_shell_missing: dict[str, float] = {}
_SHELL_GRACE_S = 5.0


def _open_sessions_path() -> Path:
    return config.DATA / "open-sessions.json"


def _compute_boot_id() -> str:
    if sys.platform.startswith("linux"):
        with contextlib.suppress(OSError):
            bid = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
            if bid:
                return f"id:{bid}"
    if sys.platform == "win32":
        with contextlib.suppress(AttributeError, OSError):
            get_ticks = cast(Any, ctypes.windll).kernel32.GetTickCount64
            get_ticks.restype = ctypes.c_uint64
            return f"ts:{int(time.time() - int(get_ticks()) / 1000)}"
    if sys.platform == "darwin":
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=3).stdout
            if m := re.search(r"sec\s*=\s*(\d+)", out):
                return f"ts:{m.group(1)}"
    return ""


def boot_id() -> str:
    global _boot_id_val
    if _boot_id_val is None:
        _boot_id_val = _compute_boot_id()
    return _boot_id_val


def same_boot(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    if a.startswith("ts:") and b.startswith("ts:"):
        with contextlib.suppress(ValueError):
            return abs(int(a[3:]) - int(b[3:])) <= 120
    return False


def _read_open_sessions() -> dict[str, Any]:
    return _OPEN_CACHE.get(_open_sessions_path(), store.read_dict, clone=copy.deepcopy)


def _write_open_sessions(data: dict[str, Any]) -> None:
    p = _open_sessions_path()
    store.write_json(p, data, indent=None, trailing_newline=False)
    _OPEN_CACHE.set(p, data, clone=copy.deepcopy)


def _merge_open_shells(rows: list[dict[str, Any]], prev_shells: list[dict[str, Any]], now: float) -> list[dict[str, str]]:
    live: dict[str, dict[str, str]] = {}
    for row in rows:
        name = str(row.get("name") or "")
        if not row.get("chat") and row.get("type") == "terminal" and row.get("running") and name.startswith(config.PREFIX):
            _shell_missing.pop(name, None)
            live[name] = {
                "name": name, "label": str(row.get("label") or name),
                "cwd": str(row.get("folder") or ""), "title": str(row.get("title") or ""),
                "project": str(row.get("project") or ""),
            }
    for sh in prev_shells:
        name = str(sh.get("name") or "")
        if not name or name in live:
            continue
        since = _shell_missing.setdefault(name, now)
        if now - since < _SHELL_GRACE_S:
            live[name] = {k: str(sh.get(k) or "") for k in ("name", "label", "cwd", "title", "project")}
        else:
            _shell_missing.pop(name, None)
    return [live[k] for k in sorted(live)]


def record_open_sessions(rows: list[dict[str, Any]]) -> None:
    with _open_lock:
        prev = _read_open_sessions()
        cur_boot = boot_id() or str(prev.get("boot") or "")
        chats = {str(r["name"]) for r in rows if r.get("chat") and r.get("running") and r.get("name")}
        row_names = {str(r["name"]) for r in rows if r.get("name")}
        for n in cast(list[Any], prev.get("chats") or []):
            if isinstance(n, str) and n not in row_names and bridges.exists(n) and bridges.exit_code(n) is None:
                chats.add(n)
        prev_shells = store.dict_list(prev.get("shells"))
        shells = _merge_open_shells(rows, prev_shells, time.time())
        nxt = {"boot": cur_boot, "chats": sorted(chats), "shells": shells}
        if nxt != prev:
            _write_open_sessions(nxt)


def forget_open_session(name: str) -> None:
    with _open_lock:
        _shell_missing.pop(name, None)
        prev = _read_open_sessions()
        if not prev:
            return
        prev_chats = cast(list[Any], prev.get("chats") or [])
        prev_shells = store.dict_list(prev.get("shells"))
        chats = [c for c in prev_chats if c != name]
        shells = [s for s in prev_shells if s.get("name") != name]
        if len(chats) != len(prev_chats) or len(shells) != len(prev_shells):
            _write_open_sessions({**prev, "chats": chats, "shells": shells})


def _should_reopen_chat(name: str, saved_chats: set[str], saved_boot: str, rebooted: bool) -> bool:
    if bridges.alive(name) or bridges.starting(name):
        return False
    if name in saved_chats and (rebooted or bridges.exit_code(name) is None):
        return True
    if rebooted or not saved_boot:
        return bridges.exit_code(name) is None and chat_state(name).get("state") not in ("done", "failed")
    return False


def _reopen_chat(name: str) -> bool:
    m = bridges.meta(name)
    if str(m.get("type") or "") not in agents.AGENTS:
        return False
    if not m.get("wsl"):
        cwd = str(m.get("cwd") or "")
        if not cwd or not os.path.isdir(cwd):
            bridges.update(name, cwd=str(config.HOME))
    try:
        restart_agent(name)
        return True
    except (OSError, ValueError, RuntimeError) as e:
        print(f"restore {name}: {e!r}", flush=True)
        return False


def _reopen_shell(sh: dict[str, Any]) -> bool:
    name = str(sh.get("name") or "")
    if not valid_session_name(name) or session_exists(name):
        return False
    try:
        _start_shell(name, str(sh.get("label") or name), str(sh.get("cwd") or ""),
                     str(sh.get("title") or ""), str(sh.get("project") or ""))
        return True
    except (OSError, ValueError, RuntimeError) as e:
        print(f"restore {name}: {e!r}", flush=True)
        return False


def _restore_shells(saved: dict[str, Any], rebooted: bool) -> tuple[list[str], list[dict[str, Any]]]:
    raw = store.dict_list(saved.get("shells"))
    if not rebooted:
        return [], raw
    opened: list[str] = []
    kept: list[dict[str, Any]] = []
    for sh in raw:
        name = str(sh.get("name") or "")
        if _reopen_shell(sh):
            opened.append(name)
            kept.append(sh)
        elif name and session_exists(name):
            kept.append(sh)
    return opened, kept


def restore_open_sessions() -> list[str]:
    if not settings.settings().get("hosting", True):
        return []
    with _open_lock:
        saved = _read_open_sessions()
        cur_boot = boot_id()
        saved_boot = str(saved.get("boot") or "")
        rebooted = bool(saved_boot) and bool(cur_boot) and not same_boot(saved_boot, cur_boot)
        saved_chats = {str(n) for n in cast(list[Any], saved.get("chats") or []) if isinstance(n, str)}
        reopened_chats = [n for n in bridges.names()
                          if _should_reopen_chat(n, saved_chats, saved_boot, rebooted) and _reopen_chat(n)]
        reopened_shells, kept_shells = _restore_shells(saved, rebooted)
        reopened = [*reopened_chats, *reopened_shells]
        alive_chats = sorted({n for n in bridges.names() if bridges.alive(n) or bridges.starting(n)} | set(reopened_chats))
        if cur_boot or saved:
            _write_open_sessions({"boot": cur_boot, "chats": alive_chats, "shells": kept_shells})
        return reopened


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


SESSION_FORMAT = "|~|".join(["#{session_name}", "#{session_created}", "#{pane_dead}", "#{pane_dead_status}",
                             "#{session_attached}", "#{window_activity}", "#{@deck_label}", "#{@deck_type}", "#{@deck_button}",
                             "#{pane_title}", "#{pane_current_path}", "#{@deck_title}", "#{@deck_project}",
                             "#{@deck_computer}", "#{@deck_folder}"])


def _parse_int(v: str, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _capture_tmux_pane(name: str, activity_i: int, dead: str, exit_status: str) -> list[str]:
    with _tmux_pane_lock:
        hit = _tmux_pane_cache.get(name)
        if hit is not None and hit[:3] == (activity_i, dead, exit_status):
            return hit[3]
    lines = tmux("capture-pane", "-p", "-t", f"={name}:").stdout.splitlines()
    with _tmux_pane_lock:
        _tmux_pane_cache[name] = (activity_i, dead, exit_status, lines)
    return lines


def _tmux_session(line: str, now: float) -> Session | None:
    parts = (line.split("|~|", 14) + [""] * 15)[:15]
    (name, created, dead, exit_status, attached, activity, label, kind, button, title, path,
     mine, project, computer, folder) = parts
    if not name:
        return None
    created_i = _parse_int(created)
    activity_i = _parse_int(activity, created_i)
    exit_code = _parse_int(exit_status) if exit_status and exit_status.lstrip("-").isdigit() else None
    pane = _capture_tmux_pane(name, activity_i, dead, exit_status)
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
    return to_row(_chat_session(name))


def _list_sessions_impl(*, throttle_empty_tmux: bool) -> list[dict[str, Any]]:
    global _tmux_empty_until
    now = time.time()
    mono = time.monotonic()
    items: list[Session] = [_chat_session(n) for n in bridges.names()]
    tmux_names: set[str] = set()
    if not (throttle_empty_tmux and mono < _tmux_empty_until):
        r = tmux("list-sessions", "-F", SESSION_FORMAT)
        if r.returncode == 0 and r.stdout.strip():
            _tmux_empty_until = 0.0
            for line in r.stdout.splitlines():
                if (s := _tmux_session(line, now)) is not None:
                    tmux_names.add(s.name)
                    items.append(s)
        else:
            _tmux_empty_until = mono + 4.0
        with _tmux_pane_lock:
            for gone in [k for k in _tmux_pane_cache if k not in tmux_names]:
                _tmux_pane_cache.pop(gone, None)
    items.sort(key=lambda s: (STATE_RANK[s.state], -s.activity))
    return [to_row(s) for s in items]


def list_sessions() -> list[dict[str, Any]]:
    return _list_sessions_impl(throttle_empty_tmux=False)


def list_sessions_polled() -> list[dict[str, Any]]:
    if list_sessions is not _DEFAULT_LIST_SESSIONS:
        return list_sessions()
    return _list_sessions_impl(throttle_empty_tmux=True)


def is_default_list_sessions() -> bool:
    return list_sessions is _DEFAULT_LIST_SESSIONS


_DEFAULT_LIST_SESSIONS = list_sessions


SPECIAL_KEYS = {"enter": "Enter", "esc": "Escape", "ctrlc": "C-c", "tab": "Tab", "up": "Up", "down": "Down"}


def send_input(name: str, text: str = "", key: str = "", enter: bool = False, nav: int | None = None) -> None:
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
    if await asyncio.to_thread(bridges.exists, name):
        await asyncio.to_thread(chat_command, name, {"t": "say", "text": text})
        return
    loop = asyncio.get_running_loop()
    for i in range(0, len(text), 8000):
        await loop.run_in_executor(None, send_input, name, text[i:i + 8000])
    if text:
        await asyncio.sleep(0.4)
    await loop.run_in_executor(None, lambda: send_input(name, key="enter"))


def session_exists(name: str) -> bool:
    return valid_session_name(name) and (bridges.exists(name) or tmux("has-session", "-t", f"={name}").returncode == 0)


def kill_session(name: str) -> None:
    if not valid_session_name(name):
        raise ValueError("invalid session name")
    forget_open_session(name)
    with _swap_lock(name):
        if bridges.exists(name):
            bridges.remove(name)
        else:
            tmux("kill-session", "-t", f"={name}")
        _STATE_CACHE.invalidate(config.CHAT_DIR / f"{name}.state")
        with _tmux_pane_lock:
            _tmux_pane_cache.pop(name, None)
        files = [config.CHAT_DIR / f"{name}{x}"
                 for x in (".jsonl", ".in.jsonl", ".state", ".hooks.jsonl", ".opencode.json", ".statusline")]
        files += [config.run_log(name), config.DATA / f"{name}-context.md", config.DATA / f"{name}-opencode-context.md"]
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-") or "session"
        for _ in range(20):
            try:
                for f in files:
                    f.unlink(missing_ok=True)
                for d in (config.CHAT_DIR / f"{name}.media", config.CHAT_DIR / f"{name}.uploads", config.run_files(name),
                          config.HOME / ".gemini" / "antigravity-cli" / f"deck-{safe}"):
                    shutil.rmtree(d, ignore_errors=True)
                break
            except PermissionError:
                time.sleep(0.1)
    with _swap_locks_guard:
        _swap_locks.pop(name, None)


def _set_tmux_opt(name: str, opt: str, val: str) -> None:
    tmux("set-option", "-t", f"={name}:", *([opt, val] if val else ["-u", opt]))


def rename_session(name: str, title: str) -> None:
    title = " ".join(title.split())[:80]
    if bridges.exists(name):
        bridges.update(name, title=title or None)
    else:
        _set_tmux_opt(name, "@deck_title", title)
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
            return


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
    r = tmux("display-message", "-p", "-t", f"={name}:", fmt)
    if r.returncode or "|~|" not in r.stdout:
        return {}
    kind, label, title, path, created, project, computer = (r.stdout.strip().split("|~|", 6) + [""] * 7)[:7]
    return _meta_dict(name, kind or "shell", label,
                      str(cs.get("name") or pane_subtitle(title, path, label if kind == "shell" else "")),
                      path, int(created) if created.isdigit() else 0, str(cs.get("resume", "")), project, computer == "1")


def set_session_project(name: str, folder: str = "", project: str = "") -> str:
    if folder:
        expanded = config.win_path(os.path.expanduser(folder))
        project = project_of(folder)
        if not project and not os.path.isdir(expanded):
            raise ValueError(f"folder not found: {folder}")
        folder = expanded
        if os.path.isdir(expanded):
            settings.remember_folder(expanded)
    project = " ".join(project.split())[:300]
    if bridges.exists(name):
        bridges.update(name, project=project or None, folder=folder or None)
    else:
        _set_tmux_opt(name, "@deck_project", project)
        _set_tmux_opt(name, "@deck_folder", folder)
    return project or str(session_meta(name).get("project", ""))


def work_folder(path: str) -> str:
    return Path(config.win_path(path)).as_posix() if path else ""


def yolo(name: str) -> bool:
    if bridges.exists(name):
        return bool(bridges.meta(name).get("yolo"))
    start = tmux("display-message", "-p", "-t", f"={name}:", "#{pane_start_command}").stdout
    s = agents.spec(session_meta(name).get("agent"))
    return bool(s) and any(f in start for f in s.yolo)


ANSI = re.compile(r"\x1b(\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(\x07|\x1b\\)|[()][0-9A-Za-z]|[=>78DEHM])")


def run_text(name: str, limit: int = 200_000) -> str | None:
    raw = store.read_tail(config.run_log(name), limit)
    if raw is None:
        return None
    lines = ANSI.sub("", raw).replace("\r\n", "\n").split("\n")
    return "\n".join(line.rsplit("\r", 1)[-1] for line in lines)


RUN_FILE = re.compile(r"\w[\w .,()+=-]{0,150}")


def run_files(name: str) -> list[dict[str, Any]]:
    try:
        found = sorted(config.run_files(name).iterdir())
    except OSError:
        return []
    names = {f.name for f in found}
    return [{"file": f.name, "size": f.stat().st_size} for f in found
            if f.is_file() and RUN_FILE.fullmatch(f.name) and f".{f.name}.saved" not in names]


def run_file(name: str, file: str) -> Path | None:
    if not valid_session_name(name) or not RUN_FILE.fullmatch(file):
        return None
    f = config.run_files(name) / file
    return f if f.is_file() else None


def run_file_saved(name: str, file: str) -> bool:
    f = run_file(name, file)
    if f is None:
        return False
    (f.parent / f".{file}.saved").touch()
    return True


def session_output(name: str) -> str:
    if is_chat(name):
        return chat_text(name) + "\n"
    if (log := run_text(name)) is not None:
        return log.rstrip() + "\n"
    return tmux("capture-pane", "-p", "-J", "-S", "-2000", "-t", f"={name}:").stdout.rstrip() + "\n"


def chat_state(name: str) -> dict[str, Any]:
    return _STATE_CACHE.get(config.CHAT_DIR / f"{name}.state", store.read_dict, clone=copy.deepcopy)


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
