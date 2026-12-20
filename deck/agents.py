# ruff: noqa: E501  (the context prompt is prose: its lines stay whole)
"""The agents Deck runs (Claude Code, Codex, OpenCode, Pi, agy, a generic ACP agent): one AgentSpec each, which are
installed here, the context Deck gives each one, its model list, and the command line that starts one."""
import asyncio
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast, get_args

import aiohttp

from . import auth, computer_mcp, config, settings, site, store
from .bridge import codex as bridge_codex
from .bridge import util as bridge_util

AgentKind = Literal["claude", "codex", "opencode", "pi", "agy", "acp"]
# How Deck's context reaches the agent: a file named by --deck-context (app-server and ACP agents), Claude's and Pi's
# system prompt flags, or OpenCode's config in its environment (env_prefix)
ContextVia = Literal["deck-context", "append-file", "append", "env"]
# How a chat's tab name reaches its conversation: a command to its bridge, or a line in Claude's transcript
RenameVia = Literal["bridge", "transcript", "none"]


@dataclass(frozen=True, slots=True)
class AgentSpec:
    id: AgentKind
    name: str
    glyph: str
    context: ContextVia
    yolo: tuple[str, ...] = ()  # "Skip permissions": it runs tools without asking. Pi never asks, so it has none.
    efforts: tuple[str, ...] = ()
    effort_flag: tuple[str, ...] = ()  # "{}" is the level
    models: tuple[str, ...] = ()  # a fixed model list (Claude's aliases); others ask the CLI (model_list)
    model_list: tuple[str, ...] = ()  # the CLI's arguments that print its models
    model_hint: str = ""
    bins: tuple[str, ...] = ()  # per-user install paths under home, tried after PATH
    rename: RenameVia = "none"
    movable: bool = False  # Move host can carry its conversation (session_move.py)
    # Computer sessions began on Claude: there they are plain "Computer", have their own Default model row, and the
    # desktop's instructions come with its MCP server rather than in the context
    computer_home: bool = False
    writable_root: tuple[str, ...] = ()  # "{}" is a folder its sandbox may write (the key builder's DATA)

    def effort_args(self, level: str) -> list[str]:
        return [a.format(level) for a in self.effort_flag]

    def client(self) -> dict[str, Any]:
        """The spec as the page reads it (01-core.js)."""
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
SPECS: dict[AgentKind, AgentSpec] = {s.id: s for s in (
    AgentSpec("claude", "Claude", "✳", "append-file", yolo=("--dangerously-skip-permissions",), efforts=EFFORTS_5,
              effort_flag=("--effort", "{}"), models=("fable", "opus", "sonnet", "haiku"), bins=(".local/bin/claude",),
              rename="transcript", movable=True, computer_home=True),
    AgentSpec("codex", "Codex", "❖", "deck-context", yolo=("--dangerously-bypass-approvals-and-sandbox",),
              efforts=("minimal", "low", "medium", "high", "xhigh"), effort_flag=("-c", "model_reasoning_effort={}"),
              bins=(".local/bin/codex",), rename="bridge", movable=True,
              writable_root=("-c", "sandbox_workspace_write.writable_roots=[{}]")),
    AgentSpec("opencode", "OpenCode", "▣", "env", yolo=("--auto",), model_list=("models",), model_hint="provider/model",
              bins=(".local/bin/opencode", ".opencode/bin/opencode"), rename="bridge", movable=True),
    AgentSpec("pi", "Pi", "π", "append", efforts=("off", "minimal", "low", "medium", "high", "xhigh", "max"),
              effort_flag=("--thinking", "{}"), model_list=("--list-models",),
              bins=(".local/bin/pi", ".pi/agent/bin/pi", ".pi/agent/bin/pi.cmd"), rename="bridge", movable=True),
    AgentSpec("agy", "Gemini", "◭", "deck-context", yolo=("--dangerously-skip-permissions",), efforts=EFFORTS_5,
              effort_flag=("--effort", "{}"), model_list=("models",), model_hint="agy"),
    AgentSpec("acp", "ACP", "◈", "deck-context", yolo=("--yolo",)),
)}
AGENTS: tuple[AgentKind, ...] = get_args(AgentKind)
TYPES = ("shell", *AGENTS)  # a script key's types
# Default model rows: each agent's, and Claude's Computer sessions' own
MODEL_ROWS = (*AGENTS, "computer")
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+~-]{0,255}")


def spec(kind: object) -> AgentSpec | None:
    return SPECS.get(cast(AgentKind, kind)) if isinstance(kind, str) else None


def valid_model(kind: object, model: object) -> bool:
    """Model catalogs change independently of Deck; accept aliases and provider/model IDs, never flags or whitespace."""
    return kind in MODEL_ROWS and isinstance(model, str) and bool(MODEL_ID.fullmatch(model))


def client_specs() -> list[dict[str, Any]]:
    return [s.client() for s in SPECS.values()]


# What Deck ships for the agents (deploy/agents/) and where the bridge is
_DEPLOY = Path(__file__).resolve().parent.parent / "deploy" / "agents"
SAMPLING_PLUGIN = _DEPLOY / "opencode-sampling.js"  # OpenCode: Harness → Sampling, applied per request
PI_NAME = _DEPLOY / "pi-name.ts"  # Pi extension: the session's name from its first message
PI_COMPUTER = _DEPLOY / "pi-computer.ts"  # Pi extension: registers computer_mcp.py for Computer sessions
CHAT_BRIDGE = Path(__file__).resolve().parent / "chat_bridge.py"
COMPUTER_MCP = Path(__file__).resolve().parent / "computer_mcp.py"  # a Computer session's desktop tools

# ---- the context every agent gets ----

DECK_CONTEXT = """You are running inside Deck, the user's control panel for agents, on host {host}. A message the user sends from Deck's chat starts with [when · device, how], how being phone app, phone browser or PC browser. When it says phone, or there is no such stamp (Deck's terminal view adds none):
- Keep replies short and scannable. No wide tables or long code dumps unless asked.
- Ask at most one question at a time. Numbered options and y/n prompts appear as tap buttons.
- Give links as plain URLs; no QR codes (they are already on the phone).
Always:
- Name local files as plain paths, never `file://` Markdown links.
- If you are stuck (blocked, unsure, or repeating attempts that fail), stop and ask the user instead of guessing or looping.
- When you ask the user something, use your question tool (AskUserQuestion, ask_question, or Deck's question card) with the choices as options, so they show as buttons; a yes/no question offers Yes and No, and every question includes a way to say no (user 2026-11-15: "deck sessions with a qustions feature should use then presenting options or Yes/No"). Put the context inside the question: Deck hides chat text written just before it.
- The user's shelf (chat they saved, in folders): `{shelf_get}` lists it (`?id=ID`: one item, `?all=1`: everything), if they allow agents to read it. Read it when they mention the shelf or a saved item.
- Do not save, pin, or link deliverables, artifacts, or files to the shelf by default; only use `/api/shelf/pin` or `/api/shelf/link` when the user explicitly asks.
- When asked to pin a web page (an artifact, docs, a dashboard) to the shelf: `{pin_cmd}`. The same url again updates its item; keep one artifact page per project and add `{pin_main}` to make it the project's main page.
- Post a card to the user's Board (Deck's first view) when something is worth a glance: `{board_cmd}`. Kinds: note (short Markdown text), link (`url`, title optional), list (one item per line of text), status (a run's progress: title and one line), alert (needs the user). Add `{board_key}` to update that card instead of adding one. Each project has one status card, `{board_status}`, shared by every session in it: update it (title: the repo, text: where things stand, 30 words max) after each large step of your work.
- Shelf, Board and pin calls answer with the saved item (its `id`). A 503 with `"retry": true` means Deck's main copy is out of reach from this host: nothing was saved, so retry in a few seconds; never report an item as added without its `id`.
- When asked to put a file on the shelf to read or edit in Deck (a paper's source, its PDF), link the file itself rather than copying it: `{link_cmd}`. The reader shows it live; your edits (and rebuilds) show in the reader within seconds.
- When you start working in a project's repo, outside the folder you started in, tell Deck (its main-page bar follows): `{project_cmd}`.
- The user's other sessions, on this host and their other hosts, if the user allows it: `{sessions_get}` lists them, `/api/agent/sessions/NAME` reads one's recent output (another host's: `/peer/HOST/api/agent/sessions/NAME`), and `{send_cmd}` messages it (same /peer/HOST prefix for another host).{ps_note} Message another session only for a clear handoff or when the user asks; answer an agent's message only if it asks you something.{notes}"""
# Only when the machine notes repo has agent instructions (DECK_NOTES/AGENTS.md).
NOTES_LINE = "\n- Machine facts and admin notes live in {path}: follow its AGENTS.md and record any admin change there."


def _pwsh_call(url: str, body: str, *, method: str = "Post") -> str:
    return (f"irm -Method {method} {url} -ContentType 'application/json; charset=utf-8' "
            f"-Body (@{{{body}}} | ConvertTo-Json -Compress)")


def _context_cmds(host: str, port: str, *, pwsh: bool) -> dict[str, str]:
    base = f"http://127.0.0.1:{port}"
    if pwsh:
        return {
            "shelf_get": f"irm {base}/api/shelf/agent",
            "pin_cmd": _pwsh_call(f"{base}/api/shelf/pin", "url='...'; title='...'; note='one line'"),
            "pin_main": "main=$true; session=$env:DECK_SESSION_NAME; folder='<the repo path>'",
            "board_cmd": _pwsh_call(f"{base}/api/board", "kind='...'; title='...'; text='...'; session=$env:DECK_SESSION_NAME"),
            "board_key": "key='...'",
            "board_status": "kind='status'; key='status-<repo folder name>'",
            "link_cmd": _pwsh_call(f"{base}/api/shelf/link", "path='<full path>'; title='...'; session=$env:DECK_SESSION_NAME"),
            "project_cmd": _pwsh_call(f'"{base}/api/sessions/$env:DECK_SESSION_NAME/project"',
                                      "folder='<the repo path>'", method="Put"),
            "sessions_get": f"irm {base}/api/agent/sessions",
            "send_cmd": _pwsh_call(f"{base}/api/agent/sessions/NAME/send",
                                   f"text='...'; from=\"{host}/$env:DECK_SESSION_NAME\""),
            "ps_note": (" On PowerShell, for quotes or newlines in text, assign `$t = @'` ... `'@` on its own lines first "
                        "and pass `text=$t`."),
        }
    return {
        "shelf_get": f"curl -s {base}/api/shelf/agent",
        "pin_cmd": f"curl -s {base}/api/shelf/pin -H 'Content-Type: application/json' -d '{{\"url\": \"...\", \"title\": \"...\", \"note\": \"one line\"}}'",
        "pin_main": '"main": true, "session": "\'"$DECK_SESSION_NAME"\'", "folder": "<the repo\'s path>"',
        "board_cmd": f"curl -s {base}/api/board -H 'Content-Type: application/json' -d '{{\"kind\": \"...\", \"title\": \"...\", \"text\": \"...\", \"session\": \"'\"$DECK_SESSION_NAME\"'\"}}'",
        "board_key": '"key": "..."',
        "board_status": '"kind": "status", "key": "status-<repo folder name>"',
        "link_cmd": f"curl -s {base}/api/shelf/link -H 'Content-Type: application/json' -d '{{\"path\": \"<full path>\", \"title\": \"...\", \"session\": \"'\"$DECK_SESSION_NAME\"'\"}}'",
        "project_cmd": f"curl -s -X PUT {base}/api/sessions/$DECK_SESSION_NAME/project -H 'Content-Type: application/json' -d '{{\"folder\": \"<the repo\'s path>\"}}'",
        "sessions_get": f"curl -s {base}/api/agent/sessions",
        "send_cmd": f"curl -s {base}/api/agent/sessions/NAME/send -H 'Content-Type: application/json' -d '{{\"text\": \"...\", \"from\": \"{host}/'\"$DECK_SESSION_NAME\"'\"}}'",
        "ps_note": "",
    }


def notes_files() -> list[str]:
    """The notes every agent follows, given in full at its start (told only to read them, agents skipped it whenever
    the first message was a quick question): the repo's one AGENTS.md and this host's short hosts/<name>.md (user)."""
    return ["AGENTS.md", f"hosts/{config.HOST_NAME.lower()}.md"]


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _native_infra(kind: str) -> bool:
    """This agent CLI already loads the notes itself, so its context only points at them."""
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


def deck_context(kind: str = "", *, wsl: bool = False) -> str:
    notes, repo = "", config.NOTES
    if (repo / "AGENTS.md").exists():
        notes = NOTES_LINE.format(path=config.shorten_home(repo))
        if not _native_infra(kind):
            for name in notes_files():
                try:
                    text = (repo / name).read_text(encoding="utf-8").strip()
                except OSError:
                    continue
                notes += f"\n\n# {name} (from {repo.name}, as of this session's start; follow it)\n\n{text}"
    port = os.environ.get("DECK_PORT", "8787")
    # Windows native agents (Codex, Gemini, Pi, OpenCode, ACP) run commands in PowerShell; Claude Code uses Git Bash,
    # and WSL sessions run inside Linux bash.
    pwsh = config.WINDOWS and not wsl and kind != "claude"
    return DECK_CONTEXT.format(host=config.HOST_NAME, notes=notes, **_context_cmds(config.HOST_NAME, port, pwsh=pwsh))


def _context_text(kind: AgentKind, *, computer: bool, wsl: bool = False) -> str:
    text = deck_context(kind, wsl=True) if wsl else deck_context(kind)
    if computer and not SPECS[kind].computer_home and (cfg := computer_config()):
        text += "\n\n" + computer_mcp.instructions(cfg)
    return text


def _write_note(fname: str, text: str) -> str:
    note = config.DATA / fname
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(text + "\n", encoding="utf-8")
    return note.as_posix()


# ---- which agents are installed here ----

def agy_path() -> str:
    """Also find Google's default install before a running service inherits the updated PATH."""
    if path := shutil.which("agy"):
        return path
    path = (Path(os.environ.get("LOCALAPPDATA", config.HOME / "AppData" / "Local")) / "agy" / "bin" / "agy.exe"
            if config.WINDOWS else config.HOME / ".local" / "bin" / "agy")
    return str(path) if path.is_file() else ""


def acp_command() -> str:
    """Configured stdio command line for the generic ACP adapter, or '' if not set."""
    return str(settings.load_settings().get("acp_command") or os.environ.get("DECK_ACP_CMD") or "").strip()


def split_command(raw: str) -> list[str]:
    """A configured command line as arguments; on Windows, quotes around one are dropped. [] when it doesn't parse."""
    try:
        parts = shlex.split(raw, posix=not config.WINDOWS)
    except ValueError:
        return []
    return [p[1:-1] if config.WINDOWS and len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]


def find_binary(cmd: str) -> str:
    """Locate a CLI binary on PATH or in standard per-user install locations."""
    if cmd == "acp":
        exe = next(iter(split_command(acp_command())), "")
        return (shutil.which(exe) or (exe if Path(exe).is_file() else "")) if exe else ""
    if path := shutil.which(cmd):
        return path
    if cmd == "agy":
        return agy_path()
    if s := spec(cmd):
        return next((str(p) for rel in s.bins if (p := config.HOME / rel).is_file()), "")
    return next((str(p) for d in (".local/bin", ".opencode/bin", "AppData/Roaming/npm")
                 for name in (cmd, f"{cmd}.exe", f"{cmd}.cmd") if (p := config.HOME / d / name).is_file()), "")


def agents_installed() -> list[str]:
    """The agent types set up on this host, in picker order (+ offers these; Default agent lists all agents)."""
    return [a for a in AGENTS if find_binary(a)]


# ---- their model lists ----

def _model_row(kind: AgentKind, line: str) -> dict[str, str] | None:
    """One line of the CLI's model list: Pi prints `provider model ...` under a header, agy tab-separated columns."""
    cols = line.split("\t") if kind == "agy" else line.split()
    if kind == "pi":
        if len(cols) < 2 or cols[0] == "provider":
            return None
        cols = [f"{cols[0]}/{cols[1]}"]
    mid = cols[0].strip() if cols else ""
    if not valid_model(kind, mid) or (kind in ("opencode", "pi") and "/" not in mid):
        return None
    return {"model": mid, "displayName": cols[1].strip() if len(cols) > 1 else mid}


def cli_models(kind: AgentKind, argv0: list[str] | None = None) -> list[dict[str, str]] | None:
    """The agent's models: Claude's fixed aliases, else what its CLI lists. None: no list."""
    s = SPECS[kind]
    if s.models:
        return [{"model": m, "displayName": m.capitalize()} for m in s.models]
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
    raw = store.read_json(path, None)
    if not isinstance(raw, dict):
        return
    for kind, entry in cast(dict[str, Any], raw).items():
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
    """Installed agents and their cached/refreshed model catalogs for the composer model picker."""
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
    """Model list for one agent, locally or from the peer with the fullest list. Returns (payload, HTTP status)."""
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
        return {"error": f"Could not load {kind} models on any host"}, 503
    _, _, name, result = max(got, key=lambda g: g[:2])
    _models_cache[kind] = (time.time(), result, name)
    await asyncio.to_thread(_save_models_disk)
    return {"data": result, "host": name}, 200


# ---- where each agent keeps a conversation (Move host: session_move.py; a Claude tab's name: sessions.py) ----

def pi_dir() -> Path:
    return Path(os.environ.get("PI_CODING_AGENT_DIR") or config.HOME / ".pi" / "agent")


def _newest(found: list[Path], what: str) -> Path:
    if not found:
        raise ValueError(f"this chat's {what} wasn't found")
    return found[-1]


def conversation_files(kind: str, name: str, conv: str) -> dict[str, Path]:
    """A chat's conversation file(s) by their path under conversation_root, the conversation first. Claude's
    transcript has a sidecar folder (subagents, tool results); OpenCode's is the export its bridge writes each turn."""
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
                raise ValueError("OpenCode hasn't saved this chat yet")
            return {f"{conv}.json": f}


def conversation_root(kind: str, folder: str) -> Path:
    """Where a moved conversation goes: Claude and Pi look by the folder it runs in, Codex by the path given at resume;
    OpenCode's export waits next to the chats till `opencode import` takes it in."""
    match kind:
        case "claude":
            return config.HOME / ".claude" / "projects" / config.project_slug(folder, "claude")
        case "codex":
            return config.HOME / ".codex" / "sessions"
        case "pi":
            return pi_dir() / "sessions" / config.project_slug(folder, "pi")
        case _:
            return config.CHAT_DIR / "moved"


# ---- Computer sessions: any agent with this host's desktop as tools (computer_mcp.py), shown above the chat ----

def computer_config() -> dict[str, Any] | None:
    """This host's computer.json (config.COMPUTER_FILE), or None when computer use isn't set up here."""
    cfg = store.read_json(Path(config.COMPUTER_FILE), None)
    return cast(dict[str, Any], cfg) if isinstance(cfg, dict) and cast(dict[str, Any], cfg).get("python") else None


def computer_mcp_file() -> tuple[Path, str, list[str]]:
    """Write DATA/computer-mcp.json for this host's desktop MCP server and return (path, command, args)."""
    cfg = computer_config()
    if not cfg:
        raise ValueError("computer use isn't set up on this host (computer.json, docs/guide.md#computer-sessions)")
    py = os.path.expanduser(cfg["python"])
    args = [COMPUTER_MCP.as_posix(), Path(config.COMPUTER_FILE).as_posix()]
    path = config.DATA / "computer-mcp.json"
    store.write_json(path, {"mcpServers": {"computer": {"command": py, "args": args}}}, indent=None, trailing_newline=False)
    return path, py, args


def computer_args(kind: str) -> list[str]:
    """Agent flags for a Computer session: the desktop tools as an MCP server."""
    path, py, args = computer_mcp_file()
    match kind:
        case "claude":  # --allowedTools=X, one argument: as two, the list flag would also swallow the first message
            return ["--mcp-config", path.as_posix(), "--allowedTools=mcp__computer"]
        case "codex":
            return ["-c", "mcp_servers.computer.command=" + json.dumps(py), "-c", "mcp_servers.computer.args=" + json.dumps(args)]
        case "agy" | "acp":
            return ["--computer-mcp", path.as_posix()]
        case "pi":
            return ["-e", str(PI_COMPUTER)]
        case _:  # OpenCode gets mcp.computer in OPENCODE_CONFIG_CONTENT (env_prefix)
            return []


# ---- how each agent is started ----

def context_args(s: AgentSpec, session: str, *, computer: bool, wsl: bool = False,
                 clean: bool = False, extra_prompt: str = "") -> list[str]:
    """Tell the agent it is in a Deck session (env vars alone are invisible to it)."""
    if s.context == "env":
        return []
    parts = [] if clean else [_context_text(s.id, computer=computer, wsl=wsl)]
    if extra_prompt:
        parts.append(extra_prompt)
    if not parts:
        return []
    note = _write_note(f"{session}-context.md", "\n\n".join(parts))
    match s.context:
        case "deck-context":  # a file the app-server or ACP bridge reads: the context can outgrow a command line
            cmd = acp_command() if s.id == "acp" else ""
            return ["--deck-context", note, *(["--acp-cmd", cmd] if cmd else [])]
        case "append-file":
            return ["--append-system-prompt-file", note]
        case "append":
            return ["--append-system-prompt", note]


def env_prefix(kind: str, session: str, *, computer: bool, wsl: bool = False) -> list[str]:
    """Per-agent environment variables stripped and applied by bridges.split_env."""
    if kind == "pi":
        return ["env", f"DECK_COMPUTER_MCP={computer_mcp_file()[0].as_posix()}"] if computer else []
    if kind != "opencode":
        return []
    cfg: dict[str, Any] = {"instructions": [_write_note(f"{session}-opencode-context.md",
                                                        _context_text("opencode", computer=computer, wsl=wsl))]}
    mcp: dict[str, Any] = {}
    pw = config.HOME / ".config" / "playwright-mcp.json"
    if pw.exists():
        raw = store.read_json(pw, {})
        url = cast(dict[str, Any], raw).get("url") if isinstance(raw, dict) else None
        mcp["playwright"] = {"type": "remote", "url": url if isinstance(url, str) and url else "http://127.0.0.1:8931/mcp"}
    if computer:
        _path, py, args = computer_mcp_file()
        mcp["computer"] = {"type": "local", "command": [py, *args]}
    if mcp:
        cfg["mcp"] = mcp
    # Harness → Sampling: its plugin reads them from the settings file at each request, and skips the models that take
    # none (the skip list, which the chat bridge keeps)
    cfg["plugin"] = [SAMPLING_PLUGIN.as_uri()]
    # Forward slashes: the MSYS env/bash in front of it unescape one level of backslashes, leaving invalid JSON
    # ("C:\Users") that makes OpenCode answer every request with a 400 ConfigJsonError.
    return ["env", f"DECK_SAMPLING={config.settings_path().as_posix()}",
            f"DECK_SAMPLING_SKIP={(config.DATA / 'opencode-sampling-skip.json').as_posix()}",
            "OPENCODE_CONFIG_CONTENT=" + json.dumps(cfg)]


def _saved(field: str, kind: str) -> Any:
    row = settings.load_settings().get(field)
    return cast(dict[str, Any], row).get(kind) if isinstance(row, dict) else None


def effort_args(kind: str, level: str | None = None) -> list[str]:
    """The agent's flag for level, else its Settings default effort, or nothing (the agent's own default)."""
    s, level = spec(kind), level or _saved("effort", kind)
    return s.effort_args(level) if s and isinstance(level, str) and level in s.efforts else []


def model_args(kind: str, model: str | None = None) -> list[str]:
    """The agent's flag for model, else its Settings default model, or nothing (the agent's own default)."""
    model = model or _saved("model", kind)
    return ["--model", model] if isinstance(model, str) and kind in AGENTS and valid_model(kind, model) else []


def _model_effort(s: AgentSpec, b: dict[str, Any], *, clean: bool = False) -> list[str]:
    """Settings defaults, or the key's own; a chat's own /model, /effort pick overrides them. A Claude Computer session
    has its own Default model row; blank, it takes Claude's. Clean chats ignore Deck's saved defaults."""
    kind = s.id
    if clean:
        picked = b.get("model")
        model = ["--model", picked] if isinstance(picked, str) and valid_model(kind, picked) else []
        lvl = b.get("effort")
        effort = s.effort_args(lvl) if isinstance(lvl, str) and lvl in s.efforts else []
    else:
        picked = b.get("model") or (_saved("model", "computer") if b.get("computer") and s.computer_home else None)
        model, effort = model_args(kind, picked), effort_args(kind, b.get("effort"))
    if kind == "agy" and model and effort:  # agy encodes effort in its model ID when suffixed; conflicting flags fail
        new_m, replaced = re.subn(r"-(low|medium|high|xhigh|max)$", "-" + effort[1], model[1])
        if replaced:
            return [model[0], new_m]
    return [*model, *effort]


def build_argv(b: dict[str, Any]) -> list[str]:
    """Command for a script key (in tmux) or an agent session (its detached bridge, deck/bridges.py)."""
    kind, text = b["type"], b["text"]
    if kind == "shell":  # an asking key's inputs are "$1", "$2"..., arguments (never spliced into the script)
        args = b.get("args") or ([b["arg"]] if b.get("arg") else [])
        return [config.BASH, "-lc", text, *(["deck", *args] if args else [])]
    s = SPECS[kind]
    computer, clean = bool(b.get("computer")), bool(b.get("clean"))
    custom_bin = str(b.get("bin") or "").strip()
    settings_file = str(b.get("settings_file") or "").strip()
    extra_prompt = str(b.get("system_prompt") or "").strip()
    session = str(b.get("session") or b.get("id") or "session")
    wsl = bool(b.get("wsl")) and config.WINDOWS
    args = [*(["--clean"] if clean else []), *(["--bin", custom_bin] if custom_bin else []),
            *(["--settings-file", settings_file] if settings_file else []),
            *context_args(s, session, computer=computer, wsl=wsl, clean=clean, extra_prompt=extra_prompt),
            *(["-e", str(PI_NAME)] if kind == "pi" and not clean else []),
            *(s.yolo if b.get("yolo") else ()), *_model_effort(s, b, clean=clean), *b.get("extra", []),
            *(computer_args(kind) if computer and not clean else [])]
    resume = "1" if b.get("resume") else "0"
    if wsl:
        wsl_cwd = str(b.get("wsl_cwd") or b.get("cwd") or "~").strip() or "~"
        return [sys.executable, str(CHAT_BRIDGE), "wsl", str(config.CHAT_DIR), session, wsl_cwd,
                "--", kind, resume, text, "--", *args]
    # Run detached by deck/bridges.py, not in tmux. Windows: natively; elsewhere through login bash for user PATH.
    bridge = [sys.executable, str(CHAT_BRIDGE), kind, str(config.CHAT_DIR), session, resume, text, "--", *args]
    login = [] if config.WINDOWS else [config.BASH, "-lc", 'exec "$@"', "deck"]
    prefix = [] if clean else env_prefix(kind, session, computer=computer, wsl=wsl)
    return [*prefix, *login, *bridge]


def resolve_cwd(b: dict[str, Any]) -> str:
    """The folder a key runs in: its own, else home for a script and the default folder for an agent."""
    default = str(config.HOME) if b["type"] == "shell" else settings.default_folder()
    return os.path.expanduser(b["cwd"] or default)
