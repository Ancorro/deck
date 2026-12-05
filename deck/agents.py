# ruff: noqa: E501  (the context prompt is prose: its lines stay whole)
"""The agents Deck runs (Claude Code, Codex, OpenCode, Pi, agy): which are installed here, the flags
that set their permissions, model and effort, the context Deck gives each one, and the command line that starts one."""
import json
import os
import re
import shutil
import sys
from pathlib import Path

from . import computer_mcp, config, store

# Centralized agent registry: UI metadata, CLI flags, effort/model defaults, and binary discovery.
AGENT_SPECS = (
    {"id": "claude", "name": "Claude", "glyph": "✳",
     "yolo_flag": ["--dangerously-skip-permissions"],
     "efforts": ("low", "medium", "high", "xhigh", "max"), "effort_flag": lambda x: ["--effort", x],
     "models": ("fable", "opus", "sonnet", "haiku"),
     "extra_bins": (".local/bin/claude",)},
    {"id": "codex", "name": "Codex", "glyph": "❖",
     "yolo_flag": ["--dangerously-bypass-approvals-and-sandbox"],
     "efforts": ("minimal", "low", "medium", "high", "xhigh"),
     "effort_flag": lambda x: ["-c", f"model_reasoning_effort={x}"],
     "models": (),
     "extra_bins": (".local/bin/codex",)},
    {"id": "opencode", "name": "OpenCode", "glyph": "▣",
     "yolo_flag": ["--auto"],
     "efforts": (), "effort_flag": None,
     "models": (), "model_hint": "provider/model",
     "extra_bins": (".local/bin/opencode", ".opencode/bin/opencode")},
    {"id": "pi", "name": "Pi", "glyph": "π",
     "yolo_flag": None, "no_yolo": True,
     "efforts": ("off", "minimal", "low", "medium", "high", "xhigh", "max"),
     "effort_flag": lambda x: ["--thinking", x],
     "models": (),
     "extra_bins": (".local/bin/pi", ".pi/agent/bin/pi", ".pi/agent/bin/pi.cmd")},
    {"id": "agy", "name": "Gemini", "glyph": "◭",
     "yolo_flag": ["--dangerously-skip-permissions"],
     "efforts": ("low", "medium", "high", "xhigh", "max"), "effort_flag": lambda x: ["--effort", x],
     "models": (), "model_hint": "agy",
     "extra_bins": ()},
    {"id": "acp", "name": "ACP", "glyph": "◈",
     "yolo_flag": ["--yolo"],
     "efforts": (), "effort_flag": None,
     "models": (), "no_model_list": True,
     "extra_bins": ()},
)
SPECS_BY_ID = {s["id"]: s for s in AGENT_SPECS}
AGENTS = tuple(s["id"] for s in AGENT_SPECS)
AGENT_LABELS = {s["id"]: s["name"] for s in AGENT_SPECS}
TYPES = ("shell", *AGENTS)  # a script key's types
# "Skip permissions" (YOLO): the agent runs tools and commands without asking. Pi never asks, so it has no flag.
YOLO_FLAGS = {s["id"]: s["yolo_flag"] for s in AGENT_SPECS if s.get("yolo_flag")}
EFFORT_FLAG = {s["id"]: s["effort_flag"] for s in AGENT_SPECS if s.get("effort_flag")}
EFFORTS = {s["id"]: s["efforts"] for s in AGENT_SPECS if s.get("efforts")}
MODELS = {**{s["id"]: s["models"] for s in AGENT_SPECS}, "computer": ()}
MODEL_FLAG = {kind: (lambda x: ["--model", x]) for kind in AGENTS}


def client_specs() -> list[dict]:
    """Serializable agent specs for the frontend UI."""
    out = []
    for s in AGENT_SPECS:
        row: dict = {"id": s["id"], "name": s["name"], "glyph": s["glyph"]}
        if s.get("efforts"):
            row["effort"] = list(s["efforts"])
        if s.get("model_hint"):
            row["modelHint"] = s["model_hint"]
        if s.get("no_yolo"):
            row["noYolo"] = True
        if s.get("no_model_list"):
            row["noModelList"] = True
        out.append(row)
    return out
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
- The user's shelf (chat they saved, in folders): `curl -s http://127.0.0.1:{port}/api/shelf/agent` lists it (`?id=ID`: one item, `?all=1`: everything), if they allow agents to read it. Read it when they mention the shelf or a saved item.
- Do not save, pin, or link deliverables, artifacts, or files to the shelf by default; only use `/api/shelf/pin` or `/api/shelf/link` when the user explicitly asks.
- When asked to pin a web page (an artifact, docs, a dashboard) to the shelf: `curl -s http://127.0.0.1:{port}/api/shelf/pin -H 'Content-Type: application/json' -d '{{"url": "...", "title": "...", "note": "one line"}}'`. The same url again updates its item; keep one artifact page per project and add `"main": true, "session": "'"$DECK_SESSION_NAME"'", "folder": "<the repo's path>"` to make it the project's main page.
- Post a card to the user's Board (Deck's first view) when something is worth a glance: `curl -s http://127.0.0.1:{port}/api/board -H 'Content-Type: application/json' -d '{{"kind": "...", "title": "...", "text": "...", "session": "'"$DECK_SESSION_NAME"'"}}'`. Kinds: note (short Markdown text), link (`url`, title optional), list (one item per line of text), status (a run's progress: title and one line), alert (needs the user). Add `"key": "..."` to update that card instead of adding one. Each project has one status card, `"kind": "status", "key": "status-<repo folder name>"`, shared by every session in it: update it (title: the repo, text: where things stand, 30 words max) after each large step of your work.
- Shelf, Board and pin calls answer with the saved item (its `id`). A 503 with `"retry": true` means Deck's main copy is out of reach from this host: nothing was saved, so retry in a few seconds; never report an item as added without its `id`.
- When asked to put a file on the shelf to read or edit in Deck (a paper's source, its PDF), link the file itself rather than copying it: `curl -s http://127.0.0.1:{port}/api/shelf/link -H 'Content-Type: application/json' -d '{{"path": "<full path>", "title": "...", "session": "'"$DECK_SESSION_NAME"'"}}'`. The reader shows it live; your edits (and rebuilds) show in the reader within seconds.
- When you start working in a project's repo, outside the folder you started in, tell Deck (its main-page bar follows): `curl -s -X PUT http://127.0.0.1:{port}/api/sessions/$DECK_SESSION_NAME/project -H 'Content-Type: application/json' -d '{{"folder": "<the repo's path>"}}'`.
- The user's other sessions, on this host and their other hosts, if the user allows it: `curl -s http://127.0.0.1:{port}/api/agent/sessions` lists them, `/api/agent/sessions/NAME` reads one's recent output (another host's: `/peer/HOST/api/agent/sessions/NAME`), and `curl -s http://127.0.0.1:{port}/api/agent/sessions/NAME/send -H 'Content-Type: application/json' -d '{{"text": "...", "from": "{host}/'"$DECK_SESSION_NAME"'"}}'` messages it (same /peer/HOST prefix for another host). Message another session only for a clear handoff or when the user asks; answer an agent's message only if it asks you something.{notes}"""
# Only when the machine notes repo has agent instructions (DECK_NOTES/AGENTS.md).
NOTES_LINE = "\n- Machine facts and admin notes live in {path}: follow its AGENTS.md and record any admin change there."


def notes_files() -> list[str]:
    """The notes every agent follows, given in full at its start (told only to read them, agents skipped it whenever
    the first message was a quick question): the repo's one AGENTS.md and this host's short hosts/<name>.md (user)."""
    return ["AGENTS.md", f"hosts/{config.HOST_NAME.lower()}.md"]


def _native_infra(kind: str) -> bool:
    """True when this agent CLI already loads infra rules natively, avoiding duplicate full injection."""
    home = config.HOME
    try:
        if kind == "claude":
            txt = (home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8", errors="replace")
            return "AGENTS.md" in txt or bool(re.search(r"(?m)^@.*(?:AGENTS\.md|infra)", txt))
        if kind == "codex":
            txt = (home / ".codex" / "AGENTS.md").read_text(encoding="utf-8", errors="replace")
            return "Generated by" in txt or "AGENTS.md" in txt or "infra/AGENTS.md" in txt
        if kind == "agy":
            return (home / ".gemini" / "config" / "rules" / "infra.md").is_file()
        if kind == "opencode":
            for name in ("opencode.jsonc", "opencode.json"):
                p = home / ".config" / "opencode" / name
                if p.is_file() and "AGENTS.md" in p.read_text(encoding="utf-8", errors="replace"):
                    return True
    except OSError:
        pass
    return False


def deck_context(kind: str = "") -> str:
    notes, repo = "", config.NOTES
    if (repo / "AGENTS.md").exists():
        notes = NOTES_LINE.format(path=config.shorten_home(repo))
        if not _native_infra(kind):
            for name in notes_files():
                try:
                    text = (repo / name).read_text(encoding="utf-8").strip()
                    notes += f"\n\n# {name} (from {repo.name}, as of this session's start; follow it)\n\n{text}"
                except OSError:
                    pass
    return DECK_CONTEXT.format(host=config.HOST_NAME, notes=notes, port=os.environ.get("DECK_PORT", "8787"))


def _context_text(kind: str, *, computer: bool = False) -> str:
    try:
        text = deck_context(kind)
    except TypeError:  # unit tests patching deck_context with a zero-arg stub
        text = deck_context()
    if computer and kind != "claude" and (cfg := computer_config()):
        text += "\n\n" + computer_mcp.instructions(cfg)
    return text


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
    from . import settings
    return str(settings.load_settings().get("acp_command") or os.environ.get("DECK_ACP_CMD") or "").strip()


def find_binary(cmd: str) -> str:
    """Locate a CLI binary on PATH or in standard per-user install locations."""
    if cmd == "acp":
        import shlex
        raw = acp_command()
        if not raw:
            return ""
        parts = shlex.split(raw, posix=not config.WINDOWS)
        if not parts:
            return ""
        exe = parts[0]
        if config.WINDOWS and len(exe) >= 2 and exe[0] == exe[-1] and exe[0] in ('"', "'"):
            exe = exe[1:-1]
        return shutil.which(exe) or (exe if Path(exe).is_file() else "")
    if path := shutil.which(cmd):
        return path
    if cmd == "agy":
        return agy_path()
    if spec := SPECS_BY_ID.get(cmd):
        for rel in spec.get("extra_bins", ()):
            if (p := config.HOME / rel).is_file():
                return str(p)
        return ""
    for d in (".local/bin", ".opencode/bin", "AppData/Roaming/npm"):
        for name in (cmd, f"{cmd}.exe", f"{cmd}.cmd"):
            if (p := config.HOME / d / name).is_file():
                return str(p)
    return ""


def agents_installed() -> list[str]:
    """The agent types set up on this host, in picker order (+ offers these; Default agent lists all agents)."""
    return [a for a in AGENTS if find_binary(a)]


# ---- Computer sessions: any agent with this host's desktop as tools (computer_mcp.py), shown above the chat ----

def computer_config() -> dict | None:
    """This host's computer.json (config.COMPUTER_FILE), or None when computer use isn't set up here."""
    cfg = store.read_json(Path(config.COMPUTER_FILE), None)
    return cfg if isinstance(cfg, dict) and cfg.get("python") else None


def computer_mcp_file() -> tuple[Path, str, list[str], dict]:
    """Write DATA/computer-mcp.json for this host's desktop MCP server and return (path, command, args, cfg)."""
    cfg = computer_config()
    if not cfg:
        raise ValueError("computer use isn't set up on this host (computer.json, docs/guide.md#computer-sessions)")
    py = os.path.expanduser(cfg["python"])
    args = [COMPUTER_MCP.as_posix(), Path(config.COMPUTER_FILE).as_posix()]
    mcp = {"mcpServers": {"computer": {"command": py, "args": args}}}
    path = config.DATA / "computer-mcp.json"
    store.write_json(path, mcp, indent=None, trailing_newline=False)
    return path, py, args, cfg


def computer_args(kind: str = "claude") -> list[str]:
    """Agent flags for a Computer session: the desktop tools as an MCP server."""
    path, py, args, _cfg = computer_mcp_file()
    if kind == "claude":
        # --allowedTools=X, one argument: as two, the flag (which takes a list) would also swallow the first message,
        # which the bridge passes after these
        return ["--mcp-config", path.as_posix(), "--allowedTools=mcp__computer"]
    if kind == "codex":
        return ["-c", "mcp_servers.computer.command=" + json.dumps(py),
                "-c", "mcp_servers.computer.args=" + json.dumps(args)]
    if kind in ("agy", "acp"):
        return ["--computer-mcp", path.as_posix()]
    if kind == "pi":
        return ["-e", str(PI_COMPUTER)]
    if kind == "opencode":
        return []  # OpenCode receives mcp.computer in OPENCODE_CONFIG_CONTENT (env_prefix)
    return []


def _computer_args(kind: str) -> list[str]:
    try:
        return computer_args(kind)
    except TypeError:  # unit tests patching computer_args with a zero-arg stub
        return computer_args()


# ---- how each agent is started ----


def context_args(kind: str, session: str = "", *, computer: bool = False) -> list[str]:
    """Tell Claude/Codex/Pi they are in a Deck session (env vars alone are invisible to them)."""
    text = _context_text(kind, computer=computer)
    if kind in ("claude", "pi"):
        fname = f"{session}-context.md" if session else "agent-context.md"
        note = config.DATA / fname
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(text + "\n", encoding="utf-8")
        return ["--append-system-prompt-file" if kind == "claude" else "--append-system-prompt", note.as_posix()]
    if kind == "codex":
        return ["-c", "developer_instructions=" + json.dumps(text)]  # a JSON string is a valid TOML string
    return []


def env_prefix(kind: str, session: str = "", *, computer: bool = False) -> list[str]:
    """Per-agent environment variables stripped and applied by bridges.split_env."""
    if kind == "pi":
        if not computer:
            return []
        path, *_ = computer_mcp_file()
        return ["env", f"DECK_COMPUTER_MCP={path.as_posix()}"]
    if kind != "opencode":
        return []
    fname = f"{session}-opencode-context.md" if session else "opencode-context.md"
    note = config.DATA / fname
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(_context_text("opencode", computer=computer) + "\n", encoding="utf-8")
    config_: dict = {"instructions": [note.as_posix()]}
    pw = config.HOME / ".config" / "playwright-mcp.json"
    if pw.exists():
        pw_cfg = store.read_json(pw, {})
        url = pw_cfg.get("url") if isinstance(pw_cfg, dict) and isinstance(pw_cfg.get("url"), str) else ""
        config_.setdefault("mcp", {})["playwright"] = {"type": "remote", "url": url or "http://127.0.0.1:8931/mcp"}
    if computer:
        _path, py, args, _cfg = computer_mcp_file()
        config_.setdefault("mcp", {})["computer"] = {"type": "local", "command": [py, *args]}
    # Harness → Sampling: its plugin reads them from the settings file at each request, and skips the models
    # that take none (the skip list, which the chat bridge keeps)
    config_["plugin"] = [SAMPLING_PLUGIN.as_uri()]
    # Forward slashes: the MSYS env/bash in front of it unescape one level of backslashes, leaving invalid JSON
    # ("C:\Users") that makes OpenCode answer every request with a 400 ConfigJsonError.
    return ["env", f"DECK_SAMPLING={config.settings_path().as_posix()}",
            f"DECK_SAMPLING_SKIP={(config.DATA / 'opencode-sampling-skip.json').as_posix()}",
            "OPENCODE_CONFIG_CONTENT=" + json.dumps(config_)]


def build_argv(b: dict) -> list[str]:
    """Command for a script key (in tmux) or an agent session (its detached bridge, deck/bridges.py)."""
    kind, text = b["type"], b["text"]
    if kind == "shell":  # an asking key's inputs are "$1", "$2"..., arguments (never spliced into the script)
        args = b.get("args") or ([b["arg"]] if b.get("arg") else [])
        return [config.BASH, "-lc", text, *(["deck", *args] if args else [])]
    is_computer = bool(b.get("computer"))
    is_clean = bool(b.get("clean"))
    is_wsl = bool(b.get("wsl")) and config.WINDOWS
    custom_bin = str(b.get("bin") or "").strip()
    yolo = YOLO_FLAGS.get(kind, []) if b.get("yolo") else []
    # Settings defaults, or the key's own; a chat's own /model, /effort pick overrides them. A Claude Computer session
    # has its own Default model row; blank, it takes Claude's. Other agents use their own Default model.
    from . import settings
    picked = b.get("model") or ((settings.load_settings().get("model") or {}).get("computer") if is_computer and kind == "claude" else None)
    model, effort = model_args(kind, picked), effort_args(kind, b.get("effort"))
    if kind == "agy" and model and effort:  # agy encodes effort in its model ID when suffixed; conflicting flags fail
        new_m, replaced = re.subn(r"-(low|medium|high|xhigh|max)$", "-" + effort[1], model[1])
        if replaced:
            model[1] = new_m
            effort = []
    yolo = [*yolo, *model, *effort]
    session = str(b.get("session") or b.get("id") or "session")
    if is_clean:
        context = []
    elif kind in ("codex", "agy", "acp"):  # send context via file to app-server / ACP
        note = config.DATA / f"{session}-context.md"
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(_context_text(kind, computer=is_computer) + "\n", encoding="utf-8")
        context = ["--deck-context", note.as_posix()]
        if kind == "acp" and (cmd := acp_command()):
            context = [*context, "--acp-cmd", cmd]
    else:
        context = context_args(kind, session=session, computer=is_computer)
    clean_flags = [*([ "--clean" ] if is_clean else []), *(["--bin", custom_bin] if custom_bin else [])]
    args = [*clean_flags, *context, *(["-e", str(PI_NAME)] if kind == "pi" and not is_clean else []), *yolo, *b.get("extra", []),
            *(_computer_args(kind) if is_computer and not is_clean else [])]
    if is_wsl:
        wsl_cwd = str(b.get("wsl_cwd") or b.get("cwd") or "~").strip() or "~"
        return [sys.executable, str(CHAT_BRIDGE), "wsl", str(config.CHAT_DIR), session, wsl_cwd,
                "--", kind, "1" if b.get("resume") else "0", text, "--", *args]
    # Run detached by deck/bridges.py, not in tmux. Windows: natively; elsewhere through login bash for user PATH.
    bridge = [sys.executable, str(CHAT_BRIDGE), kind, str(config.CHAT_DIR), session,
              "1" if b.get("resume") else "0", text, "--", *args]
    login = [] if config.WINDOWS else [config.BASH, "-lc", 'exec "$@"', "deck"]
    prefix = [] if is_clean else env_prefix(kind, session=session, computer=is_computer)
    return [*prefix, *login, *bridge]


def effort_args(kind: str, level: str | None = None) -> list[str]:
    """The agent's flag for level, else its Settings default effort, or nothing (the agent's own default)."""
    from . import settings
    level = level or (settings.load_settings().get("effort") or {}).get(kind)
    return EFFORT_FLAG[kind](level) if level in EFFORTS.get(kind, ()) else []


def model_args(kind: str, model: str | None = None) -> list[str]:
    """The agent's flag for model, else its Settings default model, or nothing (the agent's own default)."""
    from . import settings
    model = model or (settings.load_settings().get("model") or {}).get(kind)
    return MODEL_FLAG[kind](model) if settings.valid_model(kind, model) else []


def resolve_cwd(b: dict) -> str:
    """The folder a key runs in: its own, else home for a script and the default folder for an agent."""
    from . import settings
    default = str(config.HOME) if b["type"] == "shell" else settings.default_folder()
    return os.path.expanduser(b["cwd"] or default)


