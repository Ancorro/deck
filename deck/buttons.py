"""Script keys (buttons): the store, validation, and the two built-in keys (the key builder, a new agent session)."""
import json
import re
import threading
import uuid

from . import config, settings, store
from .agents import AGENT_LABELS, AGENTS, TYPES

_lock = threading.RLock()


def load_buttons() -> list[dict]:
    # Keys of a retired type (e.g. "orchid") are ignored.
    raw = store.read_json(config.buttons_path(), [])
    return [b for b in raw if isinstance(b, dict) and b.get("type") in TYPES] if isinstance(raw, list) else []


def save_buttons(buttons: list[dict]) -> None:
    store.write_json(config.buttons_path(), buttons, indent=2)
    from . import site
    site.note_write("buttons.json")


def clean_button(raw: dict) -> dict:
    """Validate user input into a stored button. Raises ValueError."""
    label = str(raw.get("label", "")).strip()
    kind = raw.get("type")
    if not label:
        raise ValueError("label required")
    if kind not in TYPES:
        raise ValueError(f"type must be one of {TYPES}")
    text = str(raw.get("text", "")).strip()
    if kind == "shell" and not text:
        raise ValueError("shell button needs a command")
    bid = raw.get("id")
    if bid:
        if not isinstance(bid, str) or not re.fullmatch(r"[\w-]{1,64}", bid):
            raise ValueError("invalid button id")
    else:
        bid = uuid.uuid4().hex[:8]
    out = {
        "id": bid,
        "label": label,
        "type": kind,
        "cwd": str(raw.get("cwd", "")).strip(),
        "text": text,
        "yolo": kind != "shell" and str(raw.get("yolo", False)).lower() in ("1", "true", "on"),
        "host": str(raw.get("host", "")).strip(),  # run on this Deck host (its /peer proxy); "" = the host serving the pad
        "fields": clean_fields(raw.get("fields")) if kind == "shell" else [],
    }
    if kind != "shell":
        if str(raw.get("clean", False)).lower() in ("1", "true", "on"):
            out["clean"] = True
        if str(raw.get("wsl", False)).lower() in ("1", "true", "on"):
            out["wsl"] = True
        bin_name = str(raw.get("bin", "")).strip()
        if bin_name:
            if not re.fullmatch(r"[\w./-]{1,120}", bin_name):
                raise ValueError("invalid bin")
            out["bin"] = bin_name
    return out


def clean_fields(raw) -> list[str]:
    """A script key's named inputs, one box each when it runs, passed as "$1", "$2"...: a list, or comma-separated."""
    items = raw if isinstance(raw, list) else str(raw or "").split(",")
    return [str(x).strip()[:60] for x in items if str(x).strip()][:6]


def asks(b: dict) -> bool:
    """A script key that takes what the user types when it runs: its command uses "$1" (or "$2"...), or it names
    fields."""
    return b.get("type") == "shell" and (bool(b.get("fields")) or bool(re.search(r"\$(\d|\{\d\}|@)", b.get("text", ""))))


def run_arg(body: dict) -> dict:
    """The one-off arguments of a run (an asking script key's inputs, "args" or one "arg"), or nothing. A blank box
    keeps its place ("$2" stays the second field); trailing blanks are dropped."""
    raw = body.get("args")
    args = [str(x).strip() for x in raw][:9] if isinstance(raw, list) else [str(body.get("arg", "")).strip()]
    while args and not args[-1]:
        args.pop()
    return {"args": args} if args else {}


def upsert_button(raw: dict) -> dict:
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



# ---- the built-in keys: the key builder, and a new agent session ----

BUILDER_PROMPT = """You are the Deck key builder. Read ./AGENTS.md first; it explains how to write the script and \
register the key.
The user wants this key:

{request}"""


def builder_button(request: str, agent: str = "claude") -> dict:
    request = request.strip()
    if not request:
        raise ValueError("describe the key you want")
    if agent not in AGENTS:
        raise ValueError(f"agent must be one of {', '.join(AGENTS)}")
    b = clean_button({"id": "builder", "label": f"Key builder ({agent})", "type": agent, "cwd": config.KEYS_DIR,
                      "text": BUILDER_PROMPT.format(request=request)})
    if agent == "codex":  # deck-key writes buttons.json, outside Codex's workspace sandbox
        roots = json.dumps(config.DATA.as_posix())  # TOML: no backslashes
        b["extra"] = ["-c", f"sandbox_workspace_write.writable_roots=[{roots}]"]
    return b


BUG_PROMPT = """You are Deck's bug fixer, in Deck's own checkout. The user pressed the bug button and reported this:

{report}

Read ./AGENTS.md first and follow it. Find the cause, fix it, add a regression test where practical, run the tests,
check it on a test Deck, then commit locally (only push and run `deploy/update-all` when several commits have
accumulated, the update is large, or the user asks). If the report is
unclear, ask one short question first. Reply at the end in a few lines: what was wrong and what changed."""


def bug_button(report: str, agent: str | None = None) -> dict:
    """The header's bug button: a session on the Default agent in this checkout that fixes the report and
    commits it locally (BUG_PROMPT: a push and deploy only after several commits, a large update, or when asked)."""
    report = report.strip()
    if not report:
        raise ValueError("describe the bug")
    kind = (agent or settings.settings().get("agent") or "claude").strip()
    if kind not in AGENTS:
        raise ValueError(f"agent must be one of {', '.join(AGENTS)}")
    return clean_button({"id": "bug", "label": "Bug fix", "type": kind, "cwd": str(config.REPO), "yolo": True,
                         "text": BUG_PROMPT.format(report=report)})


def new_agent_button(agent: str, text: str = "", cwd: str = "", yolo: bool = False, computer: bool = False,
                     *, clean: bool = False, wsl: bool = False, bin_name: str = "") -> dict:
    """A one-off agent session from the pad's New key; blank text = empty interactive session. computer: a Computer
    session, this host's desktop as MCP tools (agents.computer_args). clean: no Deck harness metadata/env/stamps."""
    label = AGENT_LABELS.get(agent)
    if not label:
        raise ValueError(f"agent must be one of {', '.join(AGENTS)}")
    b = clean_button({"id": "new", "label": label, "type": agent, "cwd": cwd, "text": text, "yolo": yolo,
                      "clean": clean, "wsl": wsl, "bin": bin_name})
    if not computer:
        return b
    return {**b, "label": "Computer" if agent == "claude" else f"Computer ({label})", "computer": True}


