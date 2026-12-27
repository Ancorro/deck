from __future__ import annotations

import json
import mimetypes
import os
import re
import time
from pathlib import Path
from typing import Any, cast

from ..core import bundled, config, settings, store
from ..hosts import site
from . import plugin_process

MANIFEST_CANDIDATES = (
    "plugin.json", ".antigravity-plugin/plugin.json", ".gemini-plugin/plugin.json", ".claude-plugin/plugin.json",
)
VALID_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")


def plugin_roots() -> list[Path]:
    raw = os.environ.get("DECK_PLUGINS", "").strip()
    parts = ([Path(os.path.expanduser(p.strip())) for p in raw.split(os.pathsep) if p.strip()]
             if raw else [config.DATA / "plugins", config.HOME / ".gemini" / "config" / "plugins"])
    out: dict[str, Path] = {}
    for p in parts:
        out.setdefault(os.path.normcase(os.path.normpath(p)), p)
    return list(out.values())


def read_dict(path: Path) -> dict[str, Any] | None:
    data = store.read_json(path, None)
    return cast(dict[str, Any], data) if isinstance(data, dict) else None


def find_manifest(pdir: Path) -> Path | None:
    return next((cand for rel in MANIFEST_CANDIDATES if (cand := pdir / rel).is_file()), None)


def plugin_skill_dirs(pdir: Path) -> list[tuple[str, Path]]:
    sdir = pdir / "skills"
    if not sdir.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    if (sdir / "SKILL.md").is_file():
        found.append((pdir.name, sdir))
    try:
        found.extend((c.name, c) for c in sorted(sdir.iterdir()) if c.is_dir() and (c / "SKILL.md").is_file())
    except OSError:
        pass
    return found


def _discover_md(pdir: Path, sub: str) -> list[str]:
    d = pdir / sub
    if not d.is_dir():
        return []
    try:
        return sorted(f.name for f in d.iterdir() if f.is_file() and f.suffix.lower() == ".md")
    except OSError:
        return []


def _parse_mcp_servers(pdir: Path) -> dict[str, dict[str, Any]]:
    cfg = read_dict(pdir / "mcp_config.json")
    raw = cfg.get("mcpServers") if cfg else None
    if not isinstance(raw, dict):
        return {}
    return {name: cast(dict[str, Any], spec) for name, spec in cast(dict[Any, Any], raw).items()
            if isinstance(name, str) and isinstance(spec, dict) and cast(dict[str, Any], spec).get("command")}


def _looks_like_ui_plugin(pdir: Path, servers: dict[str, dict[str, Any]]) -> bool:
    if not servers:
        return False
    if (pdir / "ui" / "dist" / "app.html").is_file() or (pdir / "ui" / "app.html").is_file():
        return True
    return any("app.html" in str(arg) or "--html" in str(arg)
               for spec in servers.values() for arg in cast(list[Any], spec.get("args") or ()))


def _enabled(prefs_map: dict[str, Any], pid: str, default: bool = True) -> bool:
    if _is_locally_disabled(pid, prefs_map):
        return False
    override = prefs_map.get(pid)
    if isinstance(override, dict) and "enabled" in override:
        return bool(cast(dict[str, Any], override)["enabled"])
    return default


def is_link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _inside_deck(pid: str, name: str, version: str, description: str, prefs_map: dict[str, Any], *,
                 ui: bool = True, page: bool = False) -> dict[str, Any]:
    """A plugin that runs inside Deck. With `page`, the browser loads its script from /static/plugins/<id>/."""
    return {
        "id": pid, "name": pid, "displayName": name, "version": version, "description": description,
        "enabled": _enabled(prefs_map, pid), "builtin": True, "page": page, "hasLogo": False, "hasMcp": False,
        "hasUi": ui, "servers": [], "skills": [], "rules": [], "hasHooks": False,
        "removable": False, "isLink": False,
        "running": False, "_dir": "", "_logo": "", "_servers": {},
    }


def _bundled(b: bundled.Bundled, prefs_map: dict[str, Any]) -> dict[str, Any]:
    page = b.page is not None
    return _inside_deck(b.id, b.name, b.version, b.description, prefs_map, ui=page, page=page)


def is_on(pid: str) -> bool:
    raw = settings.settings().get("plugins")
    return _enabled(cast(dict[str, Any], raw) if isinstance(raw, dict) else {}, pid)


def _builtin_shelf(prefs_map: dict[str, Any]) -> dict[str, Any]:
    return _inside_deck(
        "shelf", "Review", "",
        "Code, Git, and Deck files joined in one Review tab (Files, Git, Deck files, saved turns, and pinned links).",
        prefs_map)


def _load_plugin_dir(pdir: Path, prefs_map: dict[str, Any]) -> dict[str, Any] | None:
    mpath = find_manifest(pdir)
    manifest = read_dict(mpath) if mpath else None
    if manifest is None:
        return None
    pid = pdir.name
    servers = _parse_mcp_servers(pdir)
    enabled = _enabled(prefs_map, pid, not bool(manifest.get("disabled", False)))
    logo_rel = manifest.get("logo") if isinstance(manifest.get("logo"), str) else ""
    logo_path = store.under_root(pdir, logo_rel) if logo_rel else None
    if logo_path and not logo_path.is_file():
        logo_path = None
    return {
        "id": pid, "name": str(manifest.get("name") or pid),
        "displayName": str(manifest.get("displayName") or manifest.get("name") or pid),
        "version": str(manifest.get("version") or ""), "description": str(manifest.get("description") or ""),
        "enabled": enabled,
        "hasLogo": logo_path is not None, "hasMcp": bool(servers), "hasUi": _looks_like_ui_plugin(pdir, servers),
        "servers": list(servers.keys()), "skills": [n for n, _ in plugin_skill_dirs(pdir)],
        "rules": _discover_md(pdir, "rules"),
        "hasHooks": (pdir / "hooks.json").is_file(),
        "removable": True, "isLink": is_link(pdir),
        "running": any(k[0] == pid and p.alive for k, p in plugin_process.RUNNING.items()),
        "_dir": str(pdir), "_logo": str(logo_path) if logo_path else "", "_servers": servers,
    }


_discover_cache: tuple[float, tuple[str, ...], str, list[dict[str, Any]]] | None = None
_DISCOVER_TTL = 5.0


def invalidate_cache() -> None:
    global _discover_cache
    _discover_cache = None


def discover() -> list[dict[str, Any]]:
    global _discover_cache
    raw_prefs = settings.settings().get("plugins")
    prefs_map: dict[str, Any] = cast(dict[str, Any], raw_prefs) if isinstance(raw_prefs, dict) else {}
    roots = plugin_roots()
    roots_key = tuple(str(r) for r in roots)
    disabled_key = ",".join(sorted(k[1] for k in LOCAL_DISABLED if k[0] == str(config.DATA)))
    prefs_key = f"{json.dumps(prefs_map, sort_keys=True)}|{disabled_key}|{site.rev()}"
    now = time.monotonic()
    if _discover_cache is not None and now - _discover_cache[0] < _DISCOVER_TTL \
            and _discover_cache[1] == roots_key and _discover_cache[2] == prefs_key:
        return [
            {**p, "running": any(k[0] == p["id"] and pr.alive for k, pr in plugin_process.RUNNING.items())}
            for p in _discover_cache[3]
        ]
    plugins: list[dict[str, Any]] = [_builtin_shelf(prefs_map), *(_bundled(b, prefs_map) for b in bundled.found())]
    seen: set[str] = {str(p["id"]) for p in plugins}
    for root in roots:
        if not root.is_dir():
            continue
        try:
            children = sorted(root.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for pdir in children:
            if not pdir.is_dir() or pdir.name.startswith(".") or not VALID_ID.fullmatch(pdir.name) or pdir.name in seen:
                continue
            if (info := _load_plugin_dir(pdir, prefs_map)) is not None:
                seen.add(pdir.name)
                plugins.append(info)
    _discover_cache = (now, roots_key, prefs_key, plugins)
    return [dict(p) for p in plugins]


def public_info(p: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in p.items() if not k.startswith("_")}


def get_plugin(pid: str) -> dict[str, Any] | None:
    if not VALID_ID.fullmatch(pid):
        return None
    return next((p for p in discover() if p["id"] == pid), None)


def logo_file(pid: str) -> tuple[Path, str] | None:
    p = get_plugin(pid)
    if not p or not p.get("_logo"):
        return None
    path = Path(str(p["_logo"]))
    if not path.is_file():
        return None
    return path, mimetypes.guess_type(path.name)[0] or "application/octet-stream"
LOCAL_DISABLED: dict[tuple[str, str], tuple[int, str]] = {}


def _plugin_pref_sig(prefs_map: Any, pid: str) -> str:
    if not isinstance(prefs_map, dict):
        return "null"
    return json.dumps(cast(dict[str, Any], prefs_map).get(pid), sort_keys=True)


def note_disabled(pid: str) -> None:
    if VALID_ID.fullmatch(pid):
        sig = _plugin_pref_sig(settings.settings().get("plugins"), pid)
        LOCAL_DISABLED[(str(config.DATA), pid)] = (site.rev(), sig)
        invalidate_cache()


def note_enabled(pid: str) -> None:
    LOCAL_DISABLED.pop((str(config.DATA), pid), None)
    invalidate_cache()


def _is_locally_disabled(pid: str, prefs_map: dict[str, Any]) -> bool:
    key = (str(config.DATA), pid)
    stamp = LOCAL_DISABLED.get(key)
    if stamp is None:
        return False
    saved_rev, saved_sig = stamp
    if site.rev() != saved_rev or _plugin_pref_sig(prefs_map, pid) != saved_sig:
        LOCAL_DISABLED.pop(key, None)
        return False
    return True


def _merge_prefs(cur: dict[str, Any], v: Any) -> dict[str, dict[str, bool]]:
    if not isinstance(v, dict):
        raise ValueError("plugins must be an object of plugin_id: {enabled: bool}")
    pmap: dict[str, dict[str, bool]] = dict(cur.get("plugins") or {})
    for pid, cfg in cast(dict[Any, Any], v).items():
        if not isinstance(pid, str) or not settings.SAFE_NAME.fullmatch(pid):
            raise ValueError(f"invalid plugin id: {pid!r}")
        if cfg is None:
            pmap.pop(pid, None)
        elif isinstance(cfg, dict) and "enabled" in cfg:
            pmap[pid] = {"enabled": bool(cast(dict[str, Any], cfg)["enabled"])}
        else:
            raise ValueError("plugin entry must be {enabled: bool} or null")
    return pmap


settings.register(plugins=_merge_prefs)
