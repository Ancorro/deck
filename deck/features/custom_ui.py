"""Custom interfaces: named sets of page styles and scripts, kept in Deck's data folder, never in its source."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, cast

from ..core import changes, config, settings, store

FOLDER = "custom-ui"
MAX_BYTES = 1024 * 1024
MAX_CUSTOMS = 20
MAX_REPORTS = 12
TYPES = {
    ".css": "text/css", ".js": "text/javascript", ".json": "application/json", ".svg": "image/svg+xml",
    ".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif", ".woff2": "font/woff2",
}
TEXT = (".css", ".js", ".json", ".svg")
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
_lock = threading.RLock()
_cache: dict[Path, tuple[tuple[str, int, int], dict[str, Any]]] = {}
_reports: dict[str, list[dict[str, Any]]] = {}


class Conflict(ValueError):
    pass


def _path(uid: str) -> Path:
    if not _ID.fullmatch(uid):
        raise ValueError("a custom interface id is lowercase letters, digits and dashes, 40 at most")
    return config.DATA / FOLDER / f"{uid}.json"


def _read(path: Path) -> dict[str, Any] | None:
    try:
        sig = store.stat_sig(path)
    except OSError:
        return None
    if (hit := _cache.get(path)) and hit[0] == sig:
        return hit[1]
    doc = store.read_dict(path)
    if not isinstance(doc.get("files"), dict) or not doc.get("version"):
        return None
    _cache[path] = (sig, doc)
    return doc


def _summary(uid: str, doc: dict[str, Any]) -> dict[str, Any]:
    files = cast(dict[str, str], doc["files"])
    return {"id": uid, "name": str(doc.get("name") or uid), "description": str(doc.get("description") or ""),
            "version": str(doc["version"]), "css": "style.css" in files, "js": "ui.js" in files,
            "undo": isinstance(doc.get("prev"), dict)}


def listing() -> list[dict[str, Any]]:
    root = config.DATA / FOLDER
    try:
        paths = sorted(p for p in root.iterdir() if p.suffix == ".json" and _ID.fullmatch(p.stem))
    except OSError:
        return []
    found = [_summary(p.stem, doc) for p in paths if (doc := _read(p))]
    return sorted(found, key=lambda x: str(x["name"]).lower())


def get(uid: str) -> dict[str, Any]:
    doc = _read(_path(uid))
    if doc is None:
        raise FileNotFoundError(f"no custom interface {uid}")
    return {**_summary(uid, doc), "files": dict(doc["files"])}


def _decode(name: str, body: str) -> bytes:
    if Path(name).suffix in TEXT:
        return body.encode("utf-8")
    try:
        return base64.b64decode(body, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError(f"{name} must be sent as base64") from None


def file(uid: str, version: str, name: str) -> tuple[bytes, str]:
    doc = get(uid)
    files = doc["files"]
    if doc["version"] != version:
        raise FileNotFoundError(f"{uid} is at another version on this host")
    if name not in files:
        raise FileNotFoundError(f"no file {name} in {uid}")
    return _decode(name, files[name]), TYPES[Path(name).suffix]


def _clean_files(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ValueError("files must be an object of name: contents")
    files: dict[str, str] = {}
    size = 0
    for name, body in cast(dict[Any, Any], raw).items():
        if not isinstance(name, str) or not _FILE.fullmatch(name) or Path(name).suffix not in TYPES:
            raise ValueError(f"{name!r} is not allowed: use plain names ending in {', '.join(TYPES)}")
        if not isinstance(body, str):
            raise ValueError(f"{name} must be text")
        size += len(_decode(name, body))
        files[name] = body
    if size > MAX_BYTES:
        raise ValueError(f"a custom interface can hold {MAX_BYTES // 1024} KB")
    if not files.get("style.css", "").strip() and not files.get("ui.js", "").strip():
        raise ValueError("write style.css or ui.js first")
    return files


def _write(uid: str, name: str, description: str, files: dict[str, str], prev: dict[str, Any] | None) -> dict[str, Any]:
    core = {"name": name, "description": description, "files": files}
    version = hashlib.sha256(json.dumps(core, sort_keys=True).encode()).hexdigest()[:12]
    doc = {**core, "version": version, "saved": int(time.time()), **({"prev": prev} if prev else {})}
    store.write_json(_path(uid), doc)
    changes.saved(f"{FOLDER}/{uid}.json")
    return _summary(uid, doc)


def _core(doc: dict[str, Any]) -> dict[str, Any]:
    return {k: doc.get(k, "") for k in ("name", "description", "files", "version")}


def save(uid: str, raw: dict[str, Any]) -> dict[str, Any]:
    """Save a whole interface. `base` is the version it was made from, so two agents can't overwrite each other."""
    path = _path(uid)
    files = _clean_files(raw.get("files"))
    name = " ".join(str(raw.get("name") or uid).split())[:40]
    description = " ".join(str(raw.get("description") or "").split())[:200]
    with _lock:
        old = _read(path)
        if old is None and len(listing()) >= MAX_CUSTOMS:
            raise ValueError(f"Deck keeps {MAX_CUSTOMS} custom interfaces: delete one first")
        if str(raw.get("base") or "") != (str(old["version"]) if old else ""):
            raise Conflict(f"{uid} was changed or removed since you opened it: open it again, then redo your edit")
        if old and _core(old) == {**_core(old), "name": name, "description": description, "files": files}:
            return _summary(uid, old)
        return _write(uid, name, description, files, _core(old) if old else None)


def undo(uid: str) -> dict[str, Any]:
    with _lock:
        doc = _read(_path(uid))
        prev = doc.get("prev") if doc else None
        if doc is None or not isinstance(prev, dict):
            raise ValueError("there is no earlier version")
        p = cast(dict[str, Any], prev)
        return _write(uid, str(p["name"]), str(p["description"]), dict(p["files"]), _core(doc))


def copy(uid: str) -> dict[str, Any]:
    with _lock:
        src, taken = get(uid), {x["id"] for x in listing()}
        if len(taken) >= MAX_CUSTOMS:
            raise ValueError(f"Deck keeps {MAX_CUSTOMS} custom interfaces: delete one first")
        n = next(n for n in range(2, MAX_CUSTOMS + 3) if f"{uid[:36]}-{n}" not in taken)
        return _write(f"{uid[:36]}-{n}", f"{src['name'][:36]} {n}", src["description"], src["files"], None)


def delete(uid: str) -> None:
    path = _path(uid)
    with _lock:
        path.unlink(missing_ok=True)
        _cache.pop(path, None)
        _reports.pop(uid, None)


def report(uid: str, raw: dict[str, Any]) -> list[dict[str, Any]]:
    """What pages said after loading an interface. With no version it only reads."""
    _path(uid)
    with _lock:
        if version := str(raw.get("version") or "")[:20]:
            row = {"version": version, "ok": bool(raw.get("ok")), "error": str(raw.get("error") or "")[:600],
                   "page": str(raw.get("page") or "")[:20]}
            kept = [r for r in _reports.get(uid, []) if r != row]
            _reports[uid] = [*kept, row][-MAX_REPORTS:]
        return list(_reports.get(uid, []))


def _chosen_ui(_c: dict[str, Any], v: Any) -> str:
    val = str(v or "").strip()
    if val and not settings.SAFE_NAME.fullmatch(val):
        raise ValueError("invalid custom interface id")
    return val


settings.register(customui=_chosen_ui)
