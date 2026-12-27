"""A session's output as text, and the files a run saved."""
import json
import re
from pathlib import Path
from typing import Any, cast

from ..agents import bridges
from ..core import config, store
from . import session_info, tmux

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
    if not bridges.valid_session_name(name) or not RUN_FILE.fullmatch(file):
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
    if session_info.is_chat(name):
        return chat_text(name) + "\n"
    if (log := run_text(name)) is not None:
        return log.rstrip() + "\n"
    return tmux.run("capture-pane", "-p", "-J", "-S", "-2000", "-t", f"={name}:").stdout.rstrip() + "\n"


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
