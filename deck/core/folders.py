"""The default folder, recent folders and the project folders offered for new sessions."""
import os
from pathlib import Path
from typing import Any, cast

from . import config, settings, store


def default_folder() -> str:
    return os.path.expanduser(str(settings.load_settings().get("folder") or config.WORK))


def _valid_folder(_c: dict[str, Any], v: Any) -> str:
    val = str(v).strip()[:200]
    if val and not os.path.isdir(os.path.expanduser(val)):
        raise ValueError(f"folder not found: {val}")
    return val


def recent_folders() -> list[str]:
    raw = store.read_json(config.recent_path(), [])
    return [str(r) for r in cast(list[Any], raw)] if isinstance(raw, list) else []


def remember_folder(cwd: str) -> None:
    with settings.lock:
        recent = recent_folders()
        store.write_json(config.recent_path(), [cwd, *(r for r in recent if r != cwd)][:8],
                         indent=None, trailing_newline=False)


def project_roots() -> list[Path]:
    roots = [config.HOME / "Desktop" / "projects", config.HOME / "projects", Path(config.WORK)]
    out: list[Path] = []
    seen: set[str] = set()
    for r in roots:
        try:
            key = os.path.normcase(str(r.resolve()))
        except OSError:
            continue
        if key not in seen and r.is_dir():
            seen.add(key)
            out.append(r)
    return out


def list_folders() -> dict[str, Any]:
    recent = recent_folders()
    projects: list[str] = []
    seen: set[str] = set()
    for root in project_roots():
        try:
            entries = sorted(os.scandir(root), key=lambda e: e.name.lower())
        except OSError:
            continue
        for e in entries:
            if e.name.startswith(".") or e.name.endswith("-worktrees") or not e.is_dir():
                continue
            key = os.path.normcase(os.path.normpath(e.path))
            if key not in seen:
                seen.add(key)
                projects.append(config.shorten_home(e.path))
    return {"default": config.shorten_home(default_folder()),
            "recent": [config.shorten_home(r) for r in recent if os.path.isdir(os.path.expanduser(r))],
            "projects": projects}


settings.register(folder=_valid_folder)
