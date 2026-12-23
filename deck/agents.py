# ruff: noqa: E501
import asyncio
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast, get_args

import aiohttp

from . import auth, computer_mcp, config, prompts, settings, site, store
from .bridge import codex as bridge_codex
from .bridge import util as bridge_util

AgentKind = Literal["claude", "codex", "opencode", "pi", "agy", "acp"]
ContextVia = Literal["deck-context", "append", "env"]
RenameVia = Literal["bridge", "transcript", "none"]


@dataclass(frozen=True, slots=True)
class AgentSpec:
    id: AgentKind
    name: str
    glyph: str
    context: ContextVia
    yolo: tuple[str, ...] = ()
    efforts: tuple[str, ...] = ()
    effort_flag: tuple[str, ...] = ()
    model_list: tuple[str, ...] = ()
    model_hint: str = ""
    bins: tuple[str, ...] = ()
    rename: RenameVia = "none"
    movable: bool = False
    computer_home: bool = False
    writable_root: tuple[str, ...] = ()
    launch_bin: str = ""

    def effort_args(self, level: str) -> list[str]:
        return [a.format(level) for a in self.effort_flag]

    def client(self) -> dict[str, Any]:
        row: dict[str, Any] = {"id": self.id, "name": self.name, "glyph": self.glyph}
        if self.efforts:
            row["effort"] = list(self.efforts)
        if self.model_hint:
            row["modelHint"] = self.model_hint
        if not self.yolo:
            row["noYolo"] = True
        if self.id == "acp":
            row["noModelList"] = True
        return row


EFFORTS_5 = ("low", "medium", "high", "xhigh", "max")
CLAUDE_MODELS = (
    "fable", "opus", "sonnet", "haiku",
    "claude-fable-5-2", "claude-fable-5-1", "claude-fable-5",
    "claude-opus-5-6", "claude-opus-5-5", "claude-opus-5", "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-6",
    "claude-sonnet-5-6", "claude-sonnet-5-5", "claude-sonnet-5", "claude-sonnet-4-6",
    "claude-haiku-5-5", "claude-haiku-4-5",
)
SPECS: dict[AgentKind, AgentSpec] = {s.id: s for s in (
    AgentSpec("claude", "Claude", "✳", "deck-context", yolo=("--dangerously-skip-permissions",), efforts=EFFORTS_5,
              effort_flag=("--effort", "{}"),
              bins=(".local/bin/claude", ".local/bin/claude.exe"),
              rename="bridge", movable=True, computer_home=True, launch_bin="claude-agent-acp"),
    AgentSpec("codex", "Codex", "❖", "deck-context", yolo=("--dangerously-bypass-approvals-and-sandbox",),
              efforts=("minimal", "low", "medium", "high", "xhigh"), effort_flag=("--effort", "{}"),
              bins=(".local/bin/codex", "AppData/Roaming/npm/codex.cmd"), rename="bridge", movable=True,
              writable_root=("-c", "sandbox_workspace_write.writable_roots=[{}]"), launch_bin="codex-acp"),
    AgentSpec("opencode", "OpenCode", "▣", "env", yolo=("--auto",), model_list=("models",), model_hint="provider/model",
              bins=(".local/bin/opencode", ".opencode/bin/opencode"), rename="bridge", movable=True),
    AgentSpec("pi", "Pi", "π", "append", efforts=("off", "minimal", "low", "medium", "high", "xhigh", "max"),
              effort_flag=("--thinking", "{}"), model_list=("--list-models",),
              bins=(".local/bin/pi", ".pi/agent/bin/pi", ".pi/agent/bin/pi.cmd"), rename="bridge", movable=True),
    AgentSpec("agy", "Gemini", "✦", "deck-context", yolo=("--dangerously-skip-permissions",), efforts=EFFORTS_5,
              effort_flag=("--effort", "{}"), model_list=("models",), model_hint="agy"),
    AgentSpec("acp", "ACP", "◈", "deck-context", yolo=("--yolo",)),
)}
AGENTS: tuple[AgentKind, ...] = get_args(AgentKind)
TYPES = ("shell", *AGENTS)
MODEL_ROWS = (*AGENTS, "computer")
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+~-]{0,255}")
ACP_PACKAGES: dict[AgentKind, tuple[str, str]] = {
    "claude": ("claude-agent-acp", "@agentclientprotocol/claude-agent-acp"),
    "codex": ("codex-acp", "@agentclientprotocol/codex-acp"),
}


def spec(kind: object) -> AgentSpec | None:
    return SPECS.get(cast(AgentKind, kind)) if isinstance(kind, str) else None


def valid_model(kind: object, model: object) -> bool:
    return kind in MODEL_ROWS and isinstance(model, str) and bool(MODEL_ID.fullmatch(model))


def client_specs() -> list[dict[str, Any]]:
    return [s.client() for s in SPECS.values()]


_DEPLOY = Path(__file__).resolve().parent.parent / "deploy" / "agents"
SAMPLING_PLUGIN = _DEPLOY / "opencode-sampling.js"
PI_NAME = _DEPLOY / "pi-name.ts"
PI_MCP = _DEPLOY / "pi-mcp.ts"
CHAT_BRIDGE = Path(__file__).resolve().parent / "chat_bridge.py"
COMPUTER_MCP = Path(__file__).resolve().parent / "computer_mcp.py"
DECK_MCP = Path(__file__).resolve().parent / "deck_mcp.py"


def _win_to_wsl(path: str) -> str:
    p = path.replace("\\", "/")
    m = re.match(r"^([A-Za-z]):/(.*)$", p)
    return f"/mnt/{m.group(1).lower()}/{m.group(2)}" if m else p


def notes_files() -> list[str]:
    return ["AGENTS.md", f"hosts/{config.HOST_NAME.lower()}.md"]


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _native_infra(kind: str) -> bool:
    home = config.HOME
    match kind:
        case "claude":
            text = _read(home / ".claude" / "CLAUDE.md")
            return "AGENTS.md" in text or bool(re.search(r"(?m)^@.*(?:AGENTS\.md|infra)", text))
        case "codex":
            text = _read(home / ".codex" / "AGENTS.md")
            return "Generated by" in text or "AGENTS.md" in text
        case "agy":
            return (home / ".gemini" / "config" / "rules" / "infra.md").is_file()
        case "opencode":
            return any("AGENTS.md" in _read(home / ".config" / "opencode" / n) for n in ("opencode.jsonc", "opencode.json"))
        case _:
            return False


def deck_context(kind: str = "") -> str:
    notes, repo = "", config.NOTES
    has_notes = (repo / "AGENTS.md").exists()
    if has_notes and not _native_infra(kind):
        for name in notes_files():
            try:
                text = (repo / name).read_text(encoding="utf-8").strip()
            except OSError:
                continue
            head = prompts.prompt("notes_header").format(name=name, repo_name=repo.name)
            notes += f"\n\n{head}\n\n{text}"
    tmpl = prompts.prompt("deck_context")
    if not has_notes:
        tmpl = "\n".join(line for line in tmpl.splitlines() if "{notes_path}" not in line)
    return tmpl.format(host=config.HOST_NAME, notes_path=config.shorten_home(repo), notes=notes)


def _context_text(kind: AgentKind, *, computer: bool) -> str:
    text = deck_context(kind)
    if computer and not SPECS[kind].computer_home and (cfg := computer_config()):
        text += "\n\n" + computer_mcp.instructions(cfg)
    return text


def _write_note(fname: str, text: str) -> str:
    note = config.DATA / fname
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(text + "\n", encoding="utf-8")
    return note.as_posix()


def agy_path() -> str:
    if path := shutil.which("agy"):
        return path
    path = (Path(os.environ.get("LOCALAPPDATA", config.HOME / "AppData" / "Local")) / "agy" / "bin" / "agy.exe"
            if config.WINDOWS else config.HOME / ".local" / "bin" / "agy")
    return str(path) if path.is_file() else ""


def acp_command() -> str:
    return str(settings.load_settings().get("acp_command") or os.environ.get("DECK_ACP_CMD") or "").strip()


def split_command(raw: str) -> list[str]:
    try:
        parts = shlex.split(raw, posix=not config.WINDOWS)
    except ValueError:
        return []
    return [p[1:-1] if config.WINDOWS and len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]


def _extra_bin_dirs(cmd: str) -> list[Path]:
    dirs = [config.HOME / d for d in (".local/bin", ".opencode/bin", "AppData/Roaming/npm")]
    if config.WINDOWS:
        if appdata := os.environ.get("APPDATA"):
            dirs.append(Path(appdata) / "npm")
        if cmd == "npm":
            dirs.append(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs")
    return dirs


def find_binary(cmd: str) -> str:
    if cmd == "acp":
        exe = next(iter(split_command(acp_command())), "")
        return (shutil.which(exe) or (exe if Path(exe).is_file() else "")) if exe else ""
    if path := shutil.which(cmd):
        return path
    if cmd == "agy":
        return agy_path()
    if s := spec(cmd):
        return next((str(p) for rel in s.bins if (p := config.HOME / rel).is_file()), "")
    names = (cmd, f"{cmd}.exe", f"{cmd}.cmd")
    return next((str(p) for d in _extra_bin_dirs(cmd) for name in names if (p := d / name).is_file()), "")


_installed_cache: tuple[float, str, str, list[str]] | None = None
_INSTALLED_TTL = 15.0
_acp_install_lock = threading.Lock()
_acp_installing = False


def clear_installed_cache() -> None:
    global _installed_cache
    _installed_cache = None


def agents_installed() -> list[str]:
    global _installed_cache
    now = time.monotonic()
    path_key = os.environ.get("PATH", "")
    acp_key = acp_command()
    if _installed_cache is not None and now - _installed_cache[0] < _INSTALLED_TTL \
            and _installed_cache[1] == path_key and _installed_cache[2] == acp_key:
        return list(_installed_cache[3])
    found = [a for a in AGENTS if find_binary(SPECS[a].launch_bin or a)]
    _installed_cache = (now, path_key, acp_key, found)
    return list(found)


def missing_acp_packages() -> list[tuple[str, str]]:
    return [(bin_name, pkg) for kind, (bin_name, pkg) in ACP_PACKAGES.items()
            if find_binary(kind) and not find_binary(bin_name)]


def _npm_install_prefix(npm: str) -> list[str]:
    if config.WINDOWS:
        return []
    try:
        r = subprocess.run([npm, "prefix", "-g"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=10, stdin=subprocess.DEVNULL, **config.OWN_CONSOLE)
        prefix = r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        prefix = ""
    if prefix and os.access(prefix, os.W_OK):
        return []
    local = config.HOME / ".local"
    local.mkdir(parents=True, exist_ok=True)
    return ["--prefix", str(local)]


def ensure_acp_adapters() -> list[str]:
    global _acp_installing
    with _acp_install_lock:
        if _acp_installing:
            return []
        _acp_installing = True
    try:
        missing = missing_acp_packages()
        if not missing:
            return []
        npm = find_binary("npm")
        if not npm:
            print("skipping ACP adapter install: npm not found", flush=True)
            return []
        cmd = [npm, "install", "-g", "-s", *_npm_install_prefix(npm), *(pkg for _, pkg in missing)]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=300, stdin=subprocess.DEVNULL, **config.OWN_CONSOLE)
        if r.returncode != 0:
            tail = (r.stderr or r.stdout or "").strip()[-400:]
            print(f"ACP adapter install failed ({r.returncode}): {tail}", flush=True)
            return []
        clear_installed_cache()
        return [b for b, _ in missing]
    except (OSError, subprocess.SubprocessError) as e:
        print(f"ACP adapter install error: {e}", flush=True)
        return []
    finally:
        with _acp_install_lock:
            _acp_installing = False


def ensure_acp_adapters_bg() -> list[str]:
    missing = missing_acp_packages()
    if not missing or not find_binary("npm"):
        return []
    with _acp_install_lock:
        if _acp_installing:
            return []
    threading.Thread(target=ensure_acp_adapters, name="acp-install", daemon=True).start()
    return [b for b, _ in missing]


def _model_row(kind: AgentKind, line: str) -> dict[str, str] | None:
    cols = line.split("\t") if kind == "agy" else line.split()
    if kind == "pi":
        if len(cols) < 2 or cols[0] == "provider":
            return None
        cols = [f"{cols[0]}/{cols[1]}"]
    mid = cols[0].strip() if cols else ""
    if not valid_model(kind, mid) or (kind in ("opencode", "pi") and "/" not in mid):
        return None
    return {"model": mid, "displayName": cols[1].strip() if len(cols) > 1 else mid}


def _claude_label(model: str) -> str:
    family, *version = model.removeprefix("claude-").split("-")
    return f"{family.capitalize()} {'.'.join(version)}".strip()


def _claude_live_rows(argv0: list[str]) -> list[dict[str, str]]:
    """Claude Code's own picker rows, read from its startup answer (no prompt is sent)."""
    ask = json.dumps({"type": "control_request", "request_id": "models", "request": {"subtype": "initialize"}})
    try:
        out = subprocess.run([*argv0, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                              "--no-session-persistence", "--strict-mcp-config", "--settings", '{"disableAllHooks":true}'],
                             input=ask + "\n", capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=30, **config.OWN_CONSOLE).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    for line in out.splitlines():
        try:
            row = json.loads(line)
            if row.get("type") == "control_response":
                return [{"model": str(m["value"]), "id": str(m.get("resolvedModel") or "")}
                        for m in row["response"]["response"]["models"]
                        if m["value"] != "default" and valid_model("claude", m["value"])]
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return []


def claude_models(argv0: list[str] | None = None) -> list[dict[str, str]]:
    """Every Claude model: an alias carries the version it runs now; other versions follow by full ID."""
    if argv0 is None:
        try:
            argv0 = bridge_util.resolve("claude")
        except SystemExit:
            argv0 = []
    live = _claude_live_rows(argv0) if argv0 else []
    ids = {r["model"]: r["id"] for r in live}
    aliases = [m for m in CLAUDE_MODELS if not m.startswith("claude-")]
    current = [m for m in aliases if m in ids] if live else aliases
    current += [m for m in ids if m not in current]
    shown = {*current, *ids.values()}
    return [{"model": m, "displayName": _claude_label(i if (i := ids.get(m, "")).startswith("claude-") else m)}
            for m in (*current, *(m for m in CLAUDE_MODELS if m not in aliases and m not in shown))]


def cli_models(kind: AgentKind, argv0: list[str] | None = None) -> list[dict[str, str]] | None:
    s = SPECS[kind]
    if kind == "claude":
        return claude_models(argv0)
    if not s.model_list:
        return None
    if argv0 is None:
        try:
            argv0 = bridge_util.resolve(kind)
        except SystemExit:
            return None
    try:
        out = subprocess.run([*argv0, *s.model_list], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=30, stdin=subprocess.DEVNULL, **config.OWN_CONSOLE).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return [r for line in out.splitlines() if (r := _model_row(kind, line))] or None


_models_cache: dict[str, tuple[float, list[dict[str, Any]], str]] = {}
_models_empty_at: dict[str, float] = {}
_models_inflight: dict[str, asyncio.Task[list[dict[str, Any]]]] = {}
_models_disk_loaded: Path | None = None
MODELS_TTL = 1800.0
MODELS_EMPTY_TTL = 300.0


async def _local_models(kind: str) -> list[dict[str, Any]] | None:
    if kind == "codex":
        raw = await asyncio.to_thread(cast(Any, bridge_codex).live_models, [])
        data = cast(list[Any], cast(dict[str, Any], raw).get("data") or []) if isinstance(raw, dict) else []
        return [cast(dict[str, Any], m) for m in data if isinstance(m, dict) and not cast(dict[str, Any], m).get("hidden")] or None
    s = spec(kind)
    return await asyncio.to_thread(cli_models, s.id) if s else None


def _load_models_disk() -> None:
    global _models_disk_loaded
    path = config.DATA / "models_cache.json"
    if _models_disk_loaded == path:
        return
    _models_disk_loaded = path
    for kind, entry in store.read_dict(path).items():
        if kind in _models_cache or not isinstance(entry, dict):
            continue
        ed = cast(dict[str, Any], entry)
        ts, data = ed.get("at"), ed.get("data")
        if isinstance(ts, (int, float)) and isinstance(data, list) and data:
            _models_cache[kind] = (float(ts), cast(list[dict[str, Any]], data), str(ed.get("host") or config.HOST_NAME))


def _save_models_disk() -> None:
    payload = {k: {"at": ts, "data": d, "host": h} for k, (ts, d, h) in list(_models_cache.items()) if d}
    try:
        store.write_json(config.DATA / "models_cache.json", payload, indent=None, trailing_newline=False)
    except OSError:
        return


def _refresh_local_models(kind: str) -> asyncio.Task[list[dict[str, Any]]]:
    task = _models_inflight.get(kind)
    if task and not task.done():
        return task

    async def _run() -> list[dict[str, Any]]:
        try:
            data = await _local_models(kind) or []
            now = time.time()
            if data:
                _models_cache[kind] = (now, data, config.HOST_NAME)
                _models_empty_at.pop(kind, None)
                await asyncio.to_thread(_save_models_disk)
            else:
                _models_empty_at[kind] = now
            return data
        finally:
            if _models_inflight.get(kind) is task:
                _models_inflight.pop(kind, None)

    task = asyncio.create_task(_run())
    _models_inflight[kind] = task
    return task


async def all_models_payload(*, fresh: bool = False) -> dict[str, Any]:
    _load_models_disk()
    installed = await asyncio.to_thread(agents_installed)
    now = time.time()

    async def load_one(kind: str) -> dict[str, Any]:
        sp = SPECS[cast(AgentKind, kind)]
        hit = _models_cache.get(kind)
        if not fresh and hit:
            data = hit[1]
            if now - hit[0] >= MODELS_TTL:
                _refresh_local_models(kind)
        elif not fresh and (now - _models_empty_at.get(kind, 0.0) < MODELS_EMPTY_TTL):
            data = []
        else:
            data = await _refresh_local_models(kind)
        return {"id": kind, "name": sp.name, "glyph": sp.glyph, "models": data}

    return {"providers": list(await asyncio.gather(*(load_one(k) for k in installed)))}


async def agent_models_payload(kind: str, peer_http: Any, *, here: bool = False) -> tuple[dict[str, Any], int]:
    if kind not in AGENTS:
        return {"error": f"unknown agent: {kind}"}, 400
    if here or not auth.host_key():
        res = await _local_models(kind)
        return ({"data": res}, 200) if res is not None else ({"error": f"Could not load {kind} models on this host"}, 503)
    _load_models_disk()
    hit = _models_cache.get(kind)
    if hit and time.time() - hit[0] < MODELS_TTL:
        return {"data": hit[1], "host": hit[2]}, 200

    async def ask(name: str) -> list[dict[str, Any]] | None:
        h = site.host_of(name)
        if not h:
            return None
        if h.get("current"):
            return await _local_models(kind)
        try:
            async with peer_http.get(settings.peer_url(h, f"/api/models/{kind}?here=1"), headers=auth.host_headers(),
                                     timeout=aiohttp.ClientTimeout(total=40, sock_connect=3)) as r:
                return (await r.json()).get("data") or None if r.status == 200 else None
        except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
            return None

    names = site.order()
    got = [(len(r), -i, name, r) for i, (name, r) in enumerate(zip(names, await asyncio.gather(*map(ask, names)))) if r]
    if not got:
        if hit and hit[1]:
            return {"data": hit[1], "host": hit[2], "stale": True}, 200
        return {"error": f"Could not load {kind} models on any host"}, 503
    _, _, name, result = max(got, key=lambda g: g[:2])
    _models_cache[kind] = (time.time(), result, name)
    await asyncio.to_thread(_save_models_disk)
    return {"data": result, "host": name}, 200


def pi_dir() -> Path:
    return Path(os.environ.get("PI_CODING_AGENT_DIR") or config.HOME / ".pi" / "agent")


def _newest(found: list[Path], what: str) -> Path:
    if not found:
        raise ValueError(f"this chat's {what} wasn't found")
    return found[-1]


def conversation_files(kind: str, name: str, conv: str) -> dict[str, Path]:
    match kind:
        case "claude":
            t = _newest(sorted((config.HOME / ".claude" / "projects").glob(f"*/{conv}.jsonl"), key=lambda f: f.stat().st_mtime),
                        "Claude transcript")
            side = t.with_suffix("")
            return {t.name: t, **{f.relative_to(t.parent).as_posix(): f for f in side.rglob("*") if f.is_file()}}
        case "codex":
            root = config.HOME / ".codex" / "sessions"
            f = _newest(sorted(root.glob(f"**/rollout-*{conv}.jsonl")), "Codex rollout")
            return {f.relative_to(root).as_posix(): f}
        case "pi":
            f = Path(conv)
            return {_newest([f] if f.is_file() else [], "Pi session file").name: f}
        case _:
            f = config.CHAT_DIR / f"{name}.opencode.json"
            if not f.is_file():
                _export_opencode_chat(conv, f)
            return {f"{conv}.json": f}


def _export_opencode_chat(conv: str, dest: Path) -> None:
    exe = find_binary("opencode")
    if not exe:
        raise ValueError("OpenCode hasn't saved this chat yet")
    try:
        r = subprocess.run([exe, "export", conv], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=60, stdin=subprocess.DEVNULL, **config.OWN_CONSOLE)
    except (OSError, subprocess.SubprocessError) as e:
        raise ValueError(f"OpenCode export failed: {e}") from e
    if r.returncode != 0 or not r.stdout.strip():
        raise ValueError("OpenCode hasn't saved this chat yet")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(r.stdout, encoding="utf-8")


def conversation_root(kind: str, folder: str) -> Path:
    match kind:
        case "claude":
            return config.HOME / ".claude" / "projects" / config.project_slug(folder, "claude")
        case "codex":
            return config.HOME / ".codex" / "sessions"
        case "pi":
            return pi_dir() / "sessions" / config.project_slug(folder, "pi")
        case _:
            return config.CHAT_DIR / "moved"


def computer_config() -> dict[str, Any] | None:
    cfg = store.read_dict(Path(config.COMPUTER_FILE))
    return cfg if cfg.get("python") else None


def _deck_mcp_entry(*, wsl: bool = False) -> dict[str, Any]:
    if wsl:
        return {"command": "python3", "args": [_win_to_wsl(DECK_MCP.as_posix())]}
    return {"command": sys.executable, "args": [DECK_MCP.as_posix()]}


def _computer_mcp_entry() -> dict[str, Any]:
    cfg = computer_config()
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


def context_args(s: AgentSpec, session: str, *, computer: bool) -> list[str]:
    if s.context == "env":
        return []
    note = _write_note(f"{session}-context.md", _context_text(s.id, computer=computer))
    match s.context:
        case "deck-context":
            cmd = acp_command() if s.id == "acp" else ""
            return ["--deck-context", note, *(["--acp-cmd", cmd] if cmd else [])]
        case "append":
            return ["--append-system-prompt", note]


def env_prefix(kind: str, session: str, *, computer: bool) -> list[str]:
    if kind != "opencode":
        return []
    cfg: dict[str, Any] = {"instructions": [_write_note(f"{session}-opencode-context.md",
                                                        _context_text("opencode", computer=computer))]}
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


def effort_args(kind: str, level: str | None = None) -> list[str]:
    s, level = spec(kind), level or _saved("effort", kind)
    return s.effort_args(level) if s and isinstance(level, str) and level in s.efforts else []


def model_args(kind: str, model: str | None = None) -> list[str]:
    model = model or _saved("model", kind)
    return ["--model", model] if isinstance(model, str) and kind in AGENTS and valid_model(kind, model) else []


def _model_effort(s: AgentSpec, b: dict[str, Any], *, clean: bool = False) -> list[str]:
    kind = s.id
    if clean:
        picked = b.get("model")
        model = ["--model", picked] if isinstance(picked, str) and valid_model(kind, picked) else []
        lvl = b.get("effort")
        effort = s.effort_args(lvl) if isinstance(lvl, str) and lvl in s.efforts else []
    else:
        picked = b.get("model") or (_saved("model", "computer") if b.get("computer") and s.computer_home else None)
        model, effort = model_args(kind, picked), effort_args(kind, b.get("effort"))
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
    s = SPECS[kind]
    computer, clean = bool(b.get("computer")), bool(b.get("clean"))
    custom_bin = str(b.get("bin") or "").strip()
    session = str(b.get("session") or b.get("id") or "session")
    wsl = bool(b.get("wsl")) and config.WINDOWS
    args = [*(["--clean"] if clean else []), *(["--bin", custom_bin] if custom_bin else []),
            *([] if clean else context_args(s, session, computer=computer)),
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
    prefix = [] if clean else env_prefix(kind, session, computer=computer)
    return [*prefix, *login, *bridge]


def resolve_cwd(b: dict[str, Any]) -> str:
    default = str(config.HOME) if b["type"] == "shell" else settings.default_folder()
    return os.path.expanduser(b["cwd"] or default)
