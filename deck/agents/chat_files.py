"""Where each agent keeps its own record of a chat."""
import os
import subprocess
from pathlib import Path

from ..core import config
from . import agent_programs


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
            found = sorted(root.glob(f"**/rollout-*{conv}.jsonl")) or sorted(root.glob(f"**/rollout-*{conv}.jsonl.zst"))
            f = _newest(found, "Codex rollout")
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
    exe = agent_programs.find_binary("opencode")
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
