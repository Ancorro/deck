"""What Claude Code's hooks and status line hand the bridge (chat_bridge.py hook / statusline <chat dir> <session>):
appended to the session's files for the Claude adapter to read."""
import json
import os
import sys
import time
from pathlib import Path

_LIMIT_WINDOWS = (("five_hour", "5h", 5 * 3600), ("seven_day", "wk", 7 * 86400))


def _merge_claude_limits(folder: Path, raw_limits: dict) -> dict[str, int]:
    """Merge non-null Claude rate_limits with the host's recent cache so omitted windows (e.g. 5h) don't drop."""
    cache_path = folder / ".claude-limits.json"
    now = time.time()
    cached: dict = {}
    try:
        loaded = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            cached = loaded
    except (OSError, ValueError):
        pass
    changed = False
    out: dict[str, int] = {}
    for key, _name, max_age in _LIMIT_WINDOWS:
        pct = ((raw_limits or {}).get(key) or {}).get("used_percentage")
        if pct is not None:
            try:
                val = max(0, min(100, round(float(pct))))
            except (TypeError, ValueError):
                val = None
            if val is not None:
                cached[key] = {"pct": val, "ts": now}
                out[key] = val
                changed = True
                continue
        prev = cached.get(key)
        if isinstance(prev, dict) and prev.get("pct") is not None and now - float(prev.get("ts") or 0.0) < max_age:
            out[key] = int(prev["pct"])
    if changed:
        tmp = cache_path.with_name(f".claude-limits.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(cached), encoding="utf-8")
            os.replace(tmp, cache_path)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
    return out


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
        d = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace") or "{}")
    except ValueError:
        return 0
    sys.stdout.reconfigure(encoding="utf-8")  # Windows pipes default to cp1252
    k = lambda n: f"{n / 1e6:g}M" if n >= 1e6 else f"{round(n / 1e3)}k"
    cw, parts = d.get("context_window") or {}, []
    if cw.get("used_percentage") is not None:
        size = cw.get("context_window_size")
        cu = cw.get("current_usage") or {}
        if isinstance(cu, dict) and any(cu.get(f) is not None for f in
                                        ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")):
            used = sum(int(cu.get(f) or 0) for f in
                       ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        elif size:
            used = round(float(cw["used_percentage"]) * float(size) / 100)
        else:
            used = cw.get("total_input_tokens")
        parts.append(f"ctx {cw['used_percentage']}%" + (f" {k(used)}/{k(size)}" if used is not None and size else ""))
    merged_limits = _merge_claude_limits(Path(folder), d.get("rate_limits") or {})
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
