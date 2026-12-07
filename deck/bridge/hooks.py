"""What Claude Code's hooks and status line hand the bridge (chat_bridge.py hook / statusline <chat dir> <session>):
appended to the session's files for the Claude adapter to read."""
import contextlib
import json
import sys
import time
from pathlib import Path
from typing import Any

from . import util
from .protocol import Json

_LIMIT_WINDOWS = (("five_hour", "5h", 5 * 3600), ("seven_day", "wk", 7 * 86400))
_USAGE_FIELDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def _parse_pct(raw: Any) -> int | None:
    if raw is None:
        return None
    try:
        return max(0, min(100, round(float(raw))))
    except (TypeError, ValueError):
        return None


def _merge_claude_limits(folder: Path, raw_limits: Json) -> dict[str, int]:
    """Merge non-null Claude rate_limits with the host's recent cache so omitted windows (e.g. 5h) don't drop."""
    cache_path = folder / ".claude-limits.json"
    now = time.time()
    cached = util.obj(util.read_json(cache_path))
    changed = False
    out: dict[str, int] = {}
    for key, _name, max_age in _LIMIT_WINDOWS:
        val = _parse_pct(util.obj(raw_limits.get(key)).get("used_percentage"))
        if val is not None:
            cached[key] = {"pct": val, "ts": now}
            out[key] = val
            changed = True
            continue
        prev = util.obj(cached.get(key))
        if prev.get("pct") is not None and now - float(prev.get("ts") or 0.0) < max_age:
            out[key] = int(prev["pct"])
    if changed:
        with contextlib.suppress(OSError):
            util.write_atomic(cache_path, json.dumps(cached))
    return out


def _fmt_tokens(n: float) -> str:
    return f"{n / 1e6:g}M" if n >= 1e6 else f"{round(n / 1e3)}k"


def _context_chip(d: Json) -> str:
    cw = util.obj(d.get("context_window"))
    if cw.get("used_percentage") is None:
        return ""
    size = cw.get("context_window_size")
    cu = util.obj(cw.get("current_usage"))
    if any(cu.get(f) is not None for f in _USAGE_FIELDS):
        used: Any = sum(int(cu.get(f) or 0) for f in _USAGE_FIELDS)
    elif size:
        used = round(float(cw["used_percentage"]) * float(size) / 100)
    else:
        used = cw.get("total_input_tokens")
    ratio = f" {_fmt_tokens(float(used))}/{_fmt_tokens(float(size))}" if used is not None and size else ""
    return f"ctx {cw['used_percentage']}%{ratio}"


def hook_main(folder: str, session: str) -> int:
    """`chat_bridge.py hook <chat dir> <session>`: Claude's hooks (Claude.HOOKS) pass their input on stdin; it goes to
    <session>.hooks.jsonl for the bridge. Prints nothing: a SessionStart hook's output joins Claude's context."""
    try:
        line = json.dumps(json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace")), ensure_ascii=False)
    except ValueError:
        return 0
    with open(Path(folder) / f"{session}.hooks.jsonl", "a", encoding="utf-8") as f:
        f.write(line + "\n")
    return 0


def statusline_main(folder: str, session: str) -> int:
    """`chat_bridge.py statusline <chat dir> <session>`: Claude's status line (given with --settings). Its context
    and plan limits (no cost: user) go to <session>.hooks.jsonl as a "DeckStatus" record when they change: the chat's bar shows
    them, as the terminal's status line does. Prints the same, for anyone looking at the terminal."""
    try:
        d = util.obj(json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace") or "{}"))
    except ValueError:
        return 0
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # Windows pipes default to cp1252
    parts = [c] if (c := _context_chip(d)) else []
    merged_limits = _merge_claude_limits(Path(folder), util.obj(d.get("rate_limits")))
    for key, name, _max_age in _LIMIT_WINDOWS:
        if key in merged_limits:
            parts.append(f"{name} {merged_limits[key]}% used")
    print(" · ".join(parts))
    last = Path(folder) / f"{session}.statusline"
    line = json.dumps({"hook_event_name": "DeckStatus", "parts": parts})
    try:
        if last.read_text(encoding="utf-8") == line:
            return 0
    except OSError:
        pass
    last.write_text(line, encoding="utf-8")
    with open(Path(folder) / f"{session}.hooks.jsonl", "a", encoding="utf-8") as f:
        f.write(line + "\n")
    return 0
