from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent.parent.parent
SYSTEM_PROMPT_PATH = _ROOT / "SYSTEM_PROMPT.md"
INSTRUCTIONS_PATH = _ROOT / "INSTRUCTIONS.md"
PROMPTS_PATH = INSTRUCTIONS_PATH
_HEADER_RE = re.compile(r"^## ([a-z0-9_]+)\s*$", re.MULTILINE)
_sys_cache: tuple[tuple[int, int], str] | None = None
_cache: tuple[tuple[int, int], dict[str, str]] | None = None


def parse(text: str) -> dict[str, str]:
    normalized = text.replace("\r\n", "\n")
    matches = list(_HEADER_RE.finditer(normalized))
    out: dict[str, str] = {}
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(normalized)
        out[m.group(1)] = normalized[start:end].strip("\n")
    return out


def _system_prompt() -> str:
    global _sys_cache
    st = SYSTEM_PROMPT_PATH.stat()
    sig = (st.st_mtime_ns, st.st_size)
    if _sys_cache is None or _sys_cache[0] != sig:
        _sys_cache = (sig, SYSTEM_PROMPT_PATH.read_text(encoding="utf-8").replace("\r\n", "\n").rstrip("\n"))
    return _sys_cache[1]


def all_prompts() -> dict[str, str]:
    global _cache
    st = PROMPTS_PATH.stat()
    sig = (st.st_mtime_ns, st.st_size)
    if _cache is None or _cache[0] != sig:
        _cache = (sig, parse(PROMPTS_PATH.read_text(encoding="utf-8")))
    return _cache[1]


def prompt(name: str) -> str:
    if name == "deck_context":
        return _system_prompt()
    return all_prompts()[name]


def tool_descriptions(section: str) -> dict[str, str]:
    return described(prompt(section))


def described(text: str) -> dict[str, str]:
    """`name: description` lines as a dict."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        raw = line.strip()
        if not raw or ":" not in raw:
            continue
        name, desc = raw.split(":", 1)
        out[name.strip()] = desc.strip()
    return out


def computer_instructions(cfg: dict[str, Any]) -> str:
    where = cfg.get("about") or "this host's desktop"
    goal_note = " " if cfg.get("goal") else f" {prompt('computer_run_goal_missing')} "
    return prompt("computer_instructions").format(where=where, run_goal_note=goal_note)
