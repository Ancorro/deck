"""Plugin pages and their first results, kept in memory and on disk so a plugin opens at once."""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import time
from pathlib import Path
from typing import Any, cast

from ..core import config, store
from . import plugin_process, plugins

OPEN_STALE_SECONDS = 30.0
UI_CACHE_TTL = 300.0
DYNAMIC_UI_CACHE_TTL = 60.0
MAX_DISK_OPEN_BYTES = 2 * 1024 * 1024
_UI_CACHE: dict[tuple[str, str, str, str], dict[str, Any]] = {}
_OPEN_CACHE: dict[tuple[str, str, str, str], dict[str, Any]] = {}


def _cache_dir() -> Path:
    return config.DATA / "plugin-cache"


def _hash_key(*parts: str) -> str:
    return hashlib.sha256(json.dumps(list(parts), separators=(",", ":")).encode("utf-8")).hexdigest()[:32]


def _plugin_cache_dir(pid: str) -> Path:
    return _cache_dir() / _hash_key(pid)


def _ui_cache_paths(pid: str, sname: str, uri_key: str) -> tuple[Path, Path]:
    d = _plugin_cache_dir(pid)
    h = _hash_key(sname, uri_key)
    return d / f"ui-{h}.html", d / f"ui-{h}.meta.json"


def _open_cache_path(pid: str, sname: str, tool_key: str) -> Path:
    return _plugin_cache_dir(pid) / f"open-{_hash_key(sname, tool_key)}.json"


def _html_arg_paths(pdir: Path, spec: dict[str, Any]) -> list[Path]:
    data_dir = pdir / "data"
    cwd = Path(plugin_process.expand_vars(str(spec.get("cwd") or pdir), pdir, data_dir))
    args = [str(a) for a in cast(list[Any], spec.get("args") or ())]
    raw_paths: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("--html="):
            raw_paths.append(arg[7:])
        elif arg == "--html" and i + 1 < len(args):
            raw_paths.append(args[i + 1])
            i += 1
        elif arg.lower().endswith((".html", ".htm", ".py", ".js", ".mjs", ".cjs")):
            if arg.startswith("--") and "=" in arg:
                raw_paths.append(arg.split("=", 1)[1])
            else:
                raw_paths.append(arg)
        i += 1
    out: list[Path] = []
    for raw in raw_paths:
        val = plugin_process.expand_vars(raw.strip(), pdir, data_dir)
        if not val or val.startswith("ui://"):
            continue
        cand = Path(val)
        out.append(cand if cand.is_absolute() else cwd / cand)
    return out


def _ui_source_fingerprint(pdir: Path, spec: dict[str, Any]) -> tuple[str, bool]:
    candidates: dict[str, Path] = {}
    for rel in ("ui/dist/app.html", "ui/app.html", "assets/logo.svg", "mcp_config.json"):
        p = pdir / rel
        candidates[str(p)] = p
    if (manifest := plugins.find_manifest(pdir)) is not None:
        candidates[str(manifest)] = manifest
    for p in _html_arg_paths(pdir, spec):
        candidates[str(p)] = p
    spec_sig = json.dumps({k: spec.get(k) for k in ("command", "args", "env", "cwd")}, sort_keys=True, default=str)
    parts: list[str] = [f"spec:{spec_sig}"]
    has_html_file = False
    for key in sorted(candidates):
        p = candidates[key]
        try:
            st = p.stat()
            parts.append(f"{key}:{st.st_mtime_ns}:{st.st_size}")
            if p.suffix.lower() in (".html", ".htm"):
                has_html_file = True
        except OSError:
            parts.append(f"{key}:missing")
    fp = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]
    return fp, has_html_file


def finite_timestamp(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return None
    return ts if math.isfinite(ts) else None


def make_etag(html_text: str) -> str:
    return f'"{hashlib.sha256(html_text.encode("utf-8")).hexdigest()[:16]}"'


def _ui_cache_fresh(cached_at_raw: Any, has_html_file: bool) -> bool:
    ttl = UI_CACHE_TTL if has_html_file else DYNAMIC_UI_CACHE_TTL
    ts = finite_timestamp(cached_at_raw)
    return ts is not None and (time.time() - ts) < ttl


def get_ui(pid: str, sname: str, pdir: Path, spec: dict[str, Any],
                   uri: str | None) -> tuple[str, str, str, str] | None:
    fp, has_html_file = _ui_source_fingerprint(pdir, spec)
    uri_key = uri or ""
    ck = (str(config.DATA), pid, sname, uri_key)
    mem = _UI_CACHE.get(ck)
    if mem and mem.get("fingerprint") == fp and (uri is None or mem.get("uri") == uri) \
            and _ui_cache_fresh(mem.get("cachedAt"), has_html_file):
        return str(mem["html"]), sname, str(mem["uri"]), str(mem["etag"])
    html_path, meta_path = _ui_cache_paths(pid, sname, uri_key)
    meta = plugins.read_dict(meta_path)
    if not meta or meta.get("fingerprint") != fp or not _ui_cache_fresh(meta.get("cachedAt"), has_html_file):
        return None
    cached_uri = str(meta.get("uri") or "")
    if not cached_uri or (uri is not None and cached_uri != uri):
        return None
    try:
        html_text = html_path.read_text(encoding="utf-8")
    except OSError:
        return None
    etag = str(meta.get("etag") or make_etag(html_text))
    _UI_CACHE[ck] = {"html": html_text, "uri": cached_uri, "etag": etag, "fingerprint": fp, "cachedAt": meta.get("cachedAt")}
    return html_text, sname, cached_uri, etag


def _write_ui_slot(pid: str, sname: str, uri_key: str, payload: dict[str, Any], html_bytes: bytes) -> None:
    ck = (str(config.DATA), pid, sname, uri_key)
    _UI_CACHE[ck] = payload
    html_path, meta_path = _ui_cache_paths(pid, sname, uri_key)
    meta = {k: payload[k] for k in ("uri", "etag", "fingerprint", "cachedAt")}
    try:
        store.write_bytes(html_path, html_bytes)
        store.write_json(meta_path, meta, indent=None, trailing_newline=False)
    except OSError:
        pass


def save_ui(pid: str, sname: str, pdir: Path, spec: dict[str, Any], uri: str,
                    html_text: str, *, is_default: bool = False) -> str:
    etag = make_etag(html_text)
    fp, _ = _ui_source_fingerprint(pdir, spec)
    payload = {"html": html_text, "uri": uri, "etag": etag, "fingerprint": fp, "cachedAt": time.time()}
    html_bytes = html_text.encode("utf-8")
    _write_ui_slot(pid, sname, uri, payload, html_bytes)
    if is_default:
        _write_ui_slot(pid, sname, "", payload, html_bytes)
    return etag


def get_open(pid: str, sname: str, tool_name: str | None) -> dict[str, Any] | None:
    tool_key = tool_name or ""
    ck = (str(config.DATA), pid, sname, tool_key)
    entry = _OPEN_CACHE.get(ck)
    if entry is None:
        raw = plugins.read_dict(_open_cache_path(pid, sname, tool_key))
        if raw and raw.get("resourceUri"):
            entry = raw
            _OPEN_CACHE[ck] = entry
    if not entry or not entry.get("resourceUri"):
        return None
    if tool_name and entry.get("tool") != tool_name:
        return None
    return entry


def save_open(pid: str, sname: str, tool_name: str | None, entry: dict[str, Any]) -> None:
    tool_key = tool_name or ""
    ck = (str(config.DATA), pid, sname, tool_key)
    _OPEN_CACHE[ck] = entry
    try:
        raw = json.dumps(entry, separators=(",", ":")).encode("utf-8")
        if len(raw) <= MAX_DISK_OPEN_BYTES:
            store.write_bytes(_open_cache_path(pid, sname, tool_key), raw)
    except (OSError, TypeError, ValueError):
        pass


def _clear_disk_cache(pid: str) -> None:
    shutil.rmtree(_plugin_cache_dir(pid), ignore_errors=True)


def clear(pid: str, *, clear_open: bool) -> None:
    data_key = str(config.DATA)
    for k in [k for k in list(_UI_CACHE) if k[0] == data_key and k[1] == pid]:
        _UI_CACHE.pop(k, None)
    if clear_open:
        for k in [k for k in list(_OPEN_CACHE) if k[0] == data_key and k[1] == pid]:
            _OPEN_CACHE.pop(k, None)
        _clear_disk_cache(pid)
