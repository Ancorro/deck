"""Load and save settings.json. Settings that belong to one feature are checked by that feature, through register()."""
import contextlib
import copy
import json
import math
import os
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from . import changes, config, store

lock = threading.RLock()
_SETTINGS_CACHE: store.FileCache[dict[str, Any]] = store.FileCache()

RETIRED = ("look", "textterm", "pcsession2", "pidurable", "crop", "chat", "openrouter", "start",
           "brain", "describe", "describer", "agentlast", "agentpick")
CHOICES: dict[str, tuple[str, ...]] = {
    "theme": ("system", "light", "dark"), "palette": ("default", "elkrock"),
    "shelfnew": ("bottom", "top"), "sendmode": ("queue", "now"),
}
PER_HOST = ("led", "folder", "hosting")
LAYOUT_WIDTHS, LAYOUT_FLAGS = ("padw", "feedw"), ("nopad", "nofeed", "nobottom", "msgshut")
LAYOUT_KEYS = LAYOUT_FLAGS + LAYOUT_WIDTHS
LAYOUT_SIZES: dict[str, tuple[int, int]] = {
    "font": (10, 36), "pcfont": (10, 36), "ui": (75, 150), "pcui": (75, 150), "uitext": (75, 150), "pcuitext": (75, 150),
}
QUICK_KEYS = ("harness", "esc", "tab", "stab", "ctrlc", "up", "down", "left", "right", "enter")
STATUS_ITEMS = ("model", "context", "limits", "cost", "mode", "other", "folder", "host")
STATUS_DEFAULTS = ["model", "context", "limits", "cost", "mode", "other"]
DEFAULTS: dict[str, Any] = {
    "agent": "claude", "workflow_agent": "", "workflow_model": "", "modellast": False, "folder": "",
    "yolo": False, "hosting": True, "debug": False,
    "theme": "system", "palette": "default", "customui": "", "font": 13, "pcfont": 13, "ui": 100, "pcui": 100, "uitext": 100,
    "pcuitext": 100, "composer": True, "statusbar": True, "statusitems": list(STATUS_DEFAULTS), "statusfmt": "",
    "shelfnew": "bottom", "shelfagents": False, "sessionagents": False, "chattools": True, "thinkopen": False,
    "notesopen": False, "chatjump": True, "readernote": True, "sendmode": "queue", "padfullshut": False, "mobileui": False,
    "git_checkpoints": False, "acp_command": "", "stt_model": "auto", "disabled_skills": [], "recent_models": [],
}
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")


def _known_layout(lay: Any) -> dict[str, Any]:
    return {k: v for k, v in cast(dict[str, Any], lay).items() if k in LAYOUT_KEYS} if isinstance(lay, dict) else {}


def _read_settings(p: Path) -> dict[str, Any]:
    raw = store.read_json_strict(p, {})
    if not isinstance(raw, dict):
        raise ValueError(f"{p.name} must contain a JSON object")
    return {k: v for k, v in cast(dict[str, Any], raw).items() if k not in RETIRED}


def _cached_settings(*, clone: bool) -> dict[str, Any]:
    p = config.settings_path()
    cloner = copy.deepcopy if clone else None
    try:
        return _SETTINGS_CACHE.get(p, _read_settings, clone=cloner)
    except (OSError, ValueError):
        prev = _SETTINGS_CACHE.last(p, clone=cloner)
        return prev if prev is not None else {}


def _value(key: str, default: Any) -> Any:
    """One setting without copying the whole file."""
    return _cached_settings(clone=False).get(key, DEFAULTS.get(key, default))


def flag(key: str, default: bool = False) -> bool:
    return bool(_value(key, default))


def scalar(key: str, default: str = "") -> str:
    return str(_value(key, default) or "")


def settings() -> dict[str, Any]:
    s: dict[str, Any] = {**DEFAULTS, "alias": "", "led": "", "pad": [], "hidekeys": [], "hidemobiletabs": [],
                         "hidemobilebar": [], "hostnames": {}, "plugins": {}, "disabled_skills": [],
                         "model_levels": {}, **load_settings()}
    if "layout" in s:
        s["layout"] = _known_layout(s["layout"])
    if isinstance(s.get("layouts"), list):
        s["layouts"] = [{**cast(dict[str, Any], x), "layout": _known_layout(cast(dict[str, Any], x).get("layout"))}
                        for x in cast(list[Any], s["layouts"]) if isinstance(x, dict)]
    return s


def load_settings() -> dict[str, Any]:
    return _cached_settings(clone=True)


def load_for_write() -> dict[str, Any]:
    # Never overwrite a locked or changed file using the last readable snapshot.
    return _read_settings(config.settings_path())


def apply_synced(data: bytes) -> bool | None:
    """Merge a writer's settings.json under the settings lock.
    Returns None if empty/invalid, False if unchanged on disk, True if updated."""
    if not data.strip():
        return None
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    theirs = cast(dict[str, Any], parsed)
    p = config.settings_path()
    with lock:
        try:
            existing: bytes | None = store.read_bytes(p)
        except OSError:
            existing = None
        mine = _cached_settings(clone=True)
        merged = {
            **{k: v for k, v in theirs.items() if k not in PER_HOST},
            **{k: mine[k] for k in PER_HOST if k in mine},
        }
        if not merged.get("order") and mine.get("order"):
            merged["order"] = mine["order"]
        body = (json.dumps(merged, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        changed = existing != body
        if changed:
            store.write_bytes(p, body, tmp_name=f".{p.name}.{os.getpid()}.sitetmp")
        cleaned = {k: v for k, v in merged.items() if k not in RETIRED}
        _SETTINGS_CACHE.set(p, cleaned, clone=copy.deepcopy)
        return changed


def number(v: Any, *, as_float: bool = False) -> int | float:
    if isinstance(v, bool):
        raise ValueError("boolean not allowed")
    n = float(v) if as_float else int(v)
    if as_float and not math.isfinite(n):
        raise ValueError("non-finite number")
    return n


def clean_layout(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("layout must be an object")
    try:
        return {k: bool(v) if k in LAYOUT_FLAGS else max(0, min(2000, int(number(v))))
                for k, v in cast(dict[str, Any], raw).items() if k in LAYOUT_KEYS and v}
    except (TypeError, ValueError):
        raise ValueError("layout widths must be numbers") from None


def clean_sizes(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    try:
        return {k: max(LAYOUT_SIZES[k][0], min(LAYOUT_SIZES[k][1], int(number(v))))
                for k, v in cast(dict[str, Any], raw).items() if k in LAYOUT_SIZES}
    except (TypeError, ValueError):
        raise ValueError("layout sizes must be numbers") from None


type FieldValidator = Callable[[dict[str, Any], Any], Any]


def choice(name: str, allowed: Callable[[], tuple[str, ...]]) -> FieldValidator:
    def _v(_c: dict[str, Any], v: Any) -> str:
        opts = allowed()
        if v not in opts:
            raise ValueError(f"{name} must be one of {opts}")
        return str(v)
    return _v


def text(limit: int, *, strip: bool = True) -> FieldValidator:
    def _v(_c: dict[str, Any], v: Any) -> str:
        return (str(v).strip() if strip else str(v))[:limit]
    return _v


def _int_range(lo: int, hi: int, label: str) -> FieldValidator:
    def _v(_c: dict[str, Any], v: Any) -> int:
        try:
            return max(lo, min(hi, int(number(v))))
        except (TypeError, ValueError):
            raise ValueError(f"{label} must be a number") from None
    return _v


def _str_list(item_len: int, max_items: int, err: str) -> FieldValidator:
    def _v(_c: dict[str, Any], v: Any) -> list[str]:
        if not isinstance(v, list):
            raise ValueError(err)
        return [str(x)[:item_len] for x in cast(list[Any], v)][:max_items]
    return _v


def _subset(name: str, allowed: tuple[str, ...], *, ordered: bool = False) -> FieldValidator:
    def _v(_c: dict[str, Any], v: Any) -> list[str]:
        if not isinstance(v, list) or not set(cast(list[Any], v)) <= set(allowed):
            raise ValueError(f"{name} must be a list from {allowed}")
        xs = cast(list[str], v)
        return [k for k in allowed if k in xs] if ordered else list(dict.fromkeys(xs))
    return _v


def _tabfolders(_c: dict[str, Any], v: Any) -> list[dict[str, Any]]:
    if not isinstance(v, list):
        raise ValueError("tabfolders must be a list")
    return [{"id": str(fd["id"])[:24], "title": " ".join(str(fd.get("title") or "Folder").split())[:40] or "Folder",
             "open": bool(fd.get("open", True)), "tabs": [str(t)[:120] for t in cast(list[Any], fd.get("tabs") or [])][:200]}
            for f in cast(list[Any], v)[:50] if isinstance(f, dict) and (fd := cast(dict[str, Any], f)).get("id")]


def _layouts(_c: dict[str, Any], v: Any) -> list[dict[str, Any]]:
    if not isinstance(v, list):
        raise ValueError("layouts must be a list")
    return [{"id": str(xd["id"])[:24], "name": " ".join(str(xd.get("name") or "Layout").split())[:40] or "Layout",
             "layout": clean_layout(xd.get("layout") or {}), **({"sizes": z} if (z := clean_sizes(xd.get("sizes"))) else {})}
            for x in cast(list[Any], v)[:12] if isinstance(x, dict) and (xd := cast(dict[str, Any], x)).get("id")]


_BOOLS = ("yolo", "debug", "hosting", "chatjump", "readernote", "chattools", "thinkopen", "notesopen", "shelfagents",
          "sessionagents", "composer", "padfullshut", "statusbar", "git_checkpoints", "scriptshut",
          "modellast", "scripts", "mobileui")
FIELDS: dict[str, FieldValidator] = {
    **{k: (lambda _c, v: bool(v)) for k in _BOOLS},
    **{k: choice(k, (lambda a=a: a)) for k, a in CHOICES.items()},
    "statusfmt": text(160), "session": text(80, strip=False), "pcsession": text(80, strip=False),
    "pad": _str_list(40, 200, "pad must be a list of key ids"),
    "hostshut": _str_list(80, 50, "hostshut must be a list of host names"),
    "tabs": _str_list(80, 200, "tabs must be a list of session names"),
    "statusitems": _subset("statusitems", STATUS_ITEMS), "hidekeys": _subset("hidekeys", QUICK_KEYS, ordered=True),
    "hidemobiletabs": _str_list(40, 40, "hidemobiletabs must be a list of tab ids"),
    "hidemobilebar": _str_list(40, 40, "hidemobilebar must be a list of bar button ids"),
    "layout": lambda _c, v: clean_layout(v), "layouts": _layouts, "tabfolders": _tabfolders,
    "font": _int_range(10, 36, "font"), "pcfont": _int_range(10, 36, "font"),
    "ui": _int_range(75, 150, "UI size"), "pcui": _int_range(75, 150, "UI size"),
    "uitext": _int_range(75, 150, "UI text"), "pcuitext": _int_range(75, 150, "UI text"),
}
_before_save: list[Callable[[dict[str, Any], dict[str, Any]], None]] = []
_after_checks: list[Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], None]] = []
_after_save: list[tuple[str, Callable[[], None]]] = []


def register(**validators: FieldValidator) -> None:
    """Add the settings a feature owns. Each check gets (current settings, new value) and returns what to save."""
    if taken := FIELDS.keys() & validators.keys():
        raise ValueError(f"settings already registered: {sorted(taken)}")
    FIELDS.update(validators)


def before_save(hook: Callable[[dict[str, Any], dict[str, Any]], None]) -> None:
    """Call `hook(settings, request)` before the checks run."""
    _before_save.append(hook)


def after_checks(hook: Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], None]) -> None:
    """Call `hook(settings, request, previous settings)` after the checks and before the file is written."""
    _after_checks.append(hook)


def after_save(key: str, hook: Callable[[], None]) -> None:
    """Call `hook()` once the file is written, when the request held `key`."""
    _after_save.append((key, hook))


def write_locked(s: dict[str, Any]) -> dict[str, Any]:
    """Write settings.json while holding `settings.lock`. Callers notify `changes.saved` after releasing `lock`."""
    cleaned = {k: v for k, v in s.items() if k not in RETIRED
               and (v not in ("", [], {}, None) or k == "statusitems") and DEFAULTS.get(k, object()) != v}
    p = config.settings_path()
    store.write_json(p, cleaned, indent=2)
    _SETTINGS_CACHE.set(p, cleaned, clone=copy.deepcopy)
    return cleaned


def _group_session(s: dict[str, Any], group: Any) -> None:
    """Append under the settings lock so simultaneous launches keep sibling tabs."""
    if not isinstance(group, dict):
        raise ValueError("group_session requires parent and child tabs")
    group = cast(dict[str, Any], group)
    parent, child = group.get("parent"), group.get("child")
    for tab in (parent, child):
        if not isinstance(tab, str) or len(tab) > 120 or not re.fullmatch(r"[^/]+/[^/]+", tab):
            raise ValueError("expected host/session")
    folders = _tabfolders(s, s.get("tabfolders") or [])
    if any(child in f["tabs"] for f in folders):
        return
    folder: dict[str, Any] | None = next((f for f in folders if parent in f["tabs"]), None)
    if folder is None:
        if len(folders) >= 50:
            raise ValueError("session folder limit reached")
        folder = {"id": store.new_id(), "title": group.get("title") or "Agent sessions",
                  "open": True, "tabs": [parent]}
        folders.append(folder)
    if len(folder["tabs"]) >= 200:
        raise ValueError("session folder full")
    folder["tabs"].append(child)
    s["tabfolders"] = _tabfolders(s, folders)


def save_settings(raw: dict[str, Any]) -> dict[str, Any]:
    sync = any(k not in PER_HOST for k in raw)
    with lock:
        s = load_for_write()
        previous = copy.deepcopy(s)
        if "group_session" in raw:
            _group_session(s, raw["group_session"])
        for prepare in _before_save:
            prepare(s, raw)
        for key, validator in FIELDS.items():
            if key in raw:
                s[key] = validator(s, raw[key])
        for finish in _after_checks:
            finish(s, raw, previous)
        s = write_locked(s)
    if sync:
        changes.saved("settings.json")
    for key, hook in _after_save:
        if key in raw:
            with contextlib.suppress(OSError):
                hook()
    return s
