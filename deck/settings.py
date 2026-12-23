import copy
import itertools
import math
import os
import re
import threading
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from . import agents, config, links, site, skills, store

_lock = threading.RLock()
_SETTINGS_CACHE: store.FileCache[dict[str, Any]] = store.FileCache()
_INV_CACHE: store.FileCache[dict[str, dict[str, Any]]] = store.FileCache()

RETIRED = ("look", "textterm", "pcsession2", "pidurable", "crop", "chat", "openrouter", "start",
           "brain", "describe", "describer", "agentlast")
SAMPLING: dict[str, tuple[float, float]] = {"temperature": (0.0, 2.0), "top_p": (0.0, 1.0), "top_k": (0, 1000)}
SAMPLING_AGENTS = ("plan", "build")
CHOICES: dict[str, tuple[str, ...]] = {
    "theme": ("system", "light", "dark"), "palette": ("default", "elkrock"),
    "shelfnew": ("bottom", "top"), "sendmode": ("queue", "now"),
}
LAYOUT_WIDTHS, LAYOUT_FLAGS = ("padw", "feedw"), ("nopad", "nofeed", "nobottom", "msgshut")
LAYOUT_KEYS = LAYOUT_FLAGS + LAYOUT_WIDTHS
LAYOUT_SIZES: dict[str, tuple[int, int]] = {
    "font": (10, 36), "pcfont": (10, 36), "ui": (75, 150), "pcui": (75, 150), "uitext": (75, 150), "pcuitext": (75, 150),
}
QUICK_KEYS = ("harness", "esc", "tab", "stab", "ctrlc", "up", "down", "left", "right", "enter")
STATUS_ITEMS = ("model", "context", "limits", "cost", "mode", "other", "folder", "host")
STATUS_DEFAULTS = ["model", "context", "limits", "cost", "mode", "other"]
MODEL_LEVELS = ("weak", "medium", "big")
DEFAULTS: dict[str, Any] = {
    "agent": "claude", "modellast": False, "agentpick": True, "folder": "", "yolo": False, "hosting": True, "debug": False,
    "theme": "system", "palette": "default", "font": 13, "pcfont": 13, "ui": 100, "pcui": 100, "uitext": 100,
    "pcuitext": 100, "composer": True, "statusbar": True, "statusitems": list(STATUS_DEFAULTS), "statusfmt": "",
    "shelfnew": "bottom", "shelfagents": False, "sessionagents": False, "chattools": True, "thinkopen": False,
    "notesopen": False, "chatjump": True, "readernote": True, "sendmode": "queue", "padfullshut": False, "mobileui": False,
    "git_checkpoints": False, "acp_command": "", "stt_model": "auto", "disabled_skills": [], "recent_models": [],
}
MAX_RECENT_MODELS = 12
EFFORT_SUFFIX_RE = re.compile(r"-(low|medium|high|xhigh|max)$", re.I)
_HEX_COLOR = re.compile(r"#[0-9a-f]{6}")
_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")
_STT_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,119}")


def _known_layout(lay: Any) -> dict[str, Any]:
    return {k: v for k, v in cast(dict[str, Any], lay).items() if k in LAYOUT_KEYS} if isinstance(lay, dict) else {}


def _read_settings(p: Path) -> dict[str, Any]:
    return {k: v for k, v in store.read_dict(p).items() if k not in RETIRED}


def _value(key: str, default: Any) -> Any:
    """One setting without copying the whole file, unless settings() has been replaced."""
    s = (settings() if settings is not _DEFAULT_SETTINGS
         else _SETTINGS_CACHE.get(config.settings_path(), _read_settings))
    return s.get(key, DEFAULTS.get(key, default))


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


_DEFAULT_SETTINGS = settings


def default_folder() -> str:
    return os.path.expanduser(str(load_settings().get("folder") or config.WORK))


def load_settings() -> dict[str, Any]:
    return _SETTINGS_CACHE.get(config.settings_path(), _read_settings, clone=copy.deepcopy)


def _num(v: Any, *, as_float: bool = False) -> int | float:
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
        return {k: bool(v) if k in LAYOUT_FLAGS else max(0, min(2000, int(_num(v))))
                for k, v in cast(dict[str, Any], raw).items() if k in LAYOUT_KEYS and v}
    except (TypeError, ValueError):
        raise ValueError("layout widths must be numbers") from None


def clean_sizes(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    try:
        return {k: max(LAYOUT_SIZES[k][0], min(LAYOUT_SIZES[k][1], int(_num(v))))
                for k, v in cast(dict[str, Any], raw).items() if k in LAYOUT_SIZES}
    except (TypeError, ValueError):
        raise ValueError("layout sizes must be numbers") from None


type FieldValidator = Callable[[dict[str, Any], Any], Any]


def _choice(name: str, allowed: Callable[[], tuple[str, ...]]) -> FieldValidator:
    def _v(_c: dict[str, Any], v: Any) -> str:
        opts = allowed()
        if v not in opts:
            raise ValueError(f"{name} must be one of {opts}")
        return str(v)
    return _v


def _int_range(lo: int, hi: int, label: str) -> FieldValidator:
    def _v(_c: dict[str, Any], v: Any) -> int:
        try:
            return max(lo, min(hi, int(_num(v))))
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


def _led(_c: dict[str, Any], v: Any) -> str:
    val = str(v).strip().lower()
    if val and not _HEX_COLOR.fullmatch(val):
        raise ValueError("colour must look like #ff4f12")
    return val


def _folder(_c: dict[str, Any], v: Any) -> str:
    val = str(v).strip()[:200]
    if val and not os.path.isdir(os.path.expanduser(val)):
        raise ValueError(f"folder not found: {val}")
    return val


def _order(_c: dict[str, Any], v: Any) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(x, str) for x in cast(list[Any], v)):
        raise ValueError("order must be a list of host names")
    return [x for x in dict.fromkeys(cast(list[str], v)) if x][:16]


def _stt_model(_c: dict[str, Any], v: Any) -> str:
    val = str(v or "auto").strip()[:120]
    if val and not _STT_MODEL_RE.fullmatch(val):
        raise ValueError("invalid stt_model")
    return val or "auto"


def _disabled_skills(_c: dict[str, Any], v: Any) -> list[str]:
    if not isinstance(v, list):
        raise ValueError("disabled_skills must be a list of skill names")
    out: list[str] = []
    for item in cast(list[Any], v)[:200]:
        name = str(item or "").strip()
        if not name or not _SAFE_NAME.fullmatch(name):
            raise ValueError(f"invalid skill name: {item!r}")
        if name not in out:
            out.append(name)
    return out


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


def _merge_hostnames(cur: dict[str, Any], v: Any) -> dict[str, dict[str, str]]:
    if not isinstance(v, dict):
        raise ValueError("hostnames must be an object of host: {alias, led}")
    names: dict[str, dict[str, str]] = dict(cur.get("hostnames") or {})
    for host, raw_e in cast(dict[str, Any], v).items():
        ed = cast(dict[str, Any], raw_e) if isinstance(raw_e, dict) else {}
        entry = {k: x for k, x in (("alias", str(ed.get("alias", "")).strip()[:24]), ("led", _led(cur, ed.get("led", "")))) if x}
        if entry:
            names[str(host)[:64]] = entry
        else:
            names.pop(str(host), None)
    return names


def _merge_effort(cur: dict[str, Any], v: Any) -> dict[str, str]:
    if not isinstance(v, dict):
        raise ValueError("effort must be an object of agent: level")
    eff: dict[str, str] = dict(cur.get("effort") or {})
    for kind, level in cast(dict[str, Any], v).items():
        efforts = sp.efforts if (sp := agents.spec(kind)) else ()
        if not efforts or level not in ("", *efforts):
            raise ValueError(f"{kind} effort must be one of {efforts}")
        if level:
            eff[kind] = str(level)
        else:
            eff.pop(kind, None)
    return eff


def _merge_model(cur: dict[str, Any], v: Any) -> dict[str, str]:
    if not isinstance(v, dict):
        raise ValueError("model must be an object of agent: model")
    models: dict[str, str] = dict(cur.get("model") or {})
    for kind, model in cast(dict[str, Any], v).items():
        if kind not in agents.MODEL_ROWS or (model != "" and not agents.valid_model(kind, model)):
            raise ValueError(f"{kind} model must be a model ID or blank for the agent default")
        if model and kind == "opencode" and ("/" not in str(model) or not all(str(model).split("/", 1))):
            raise ValueError("OpenCode model must use provider/model")
        if model:
            models[kind] = str(model)
        else:
            models.pop(kind, None)
    return models


def _clean_model_level(level: str, raw_e: Any) -> dict[str, str] | None:
    if raw_e is None:
        return None
    if not isinstance(raw_e, dict):
        raise ValueError(f"{level} model level must be an object or null")
    ed = cast(dict[str, Any], raw_e)
    raw_agent, raw_model, raw_effort = ed.get("agent", ""), ed.get("model", ""), ed.get("effort", "")
    if not all(x is None or isinstance(x, str) for x in (raw_agent, raw_model, raw_effort)):
        raise ValueError(f"{level} model level fields must be strings")
    agent, model, effort = (raw_agent or "").strip(), (raw_model or "").strip(), (raw_effort or "").strip()
    if not agent and not model and not effort:
        return None
    if agent not in agents.AGENTS:
        raise ValueError(f"{level} agent must be one of {agents.AGENTS}")
    if model and (not agents.valid_model(agent, model)
                  or (agent == "opencode" and ("/" not in model or not all(model.split("/", 1))))):
        raise ValueError("OpenCode model must use provider/model" if agent == "opencode"
                         else f"{level} model must be a model ID or blank")
    if effort:
        efforts = sp.efforts if (sp := agents.spec(agent)) else ()
        if not efforts or effort not in efforts:
            raise ValueError(f"{level} {agent} effort must be one of {efforts}")
    return {"agent": agent, **({"model": model} if model else {}), **({"effort": effort} if effort else {})}


def _merge_workflow_hosts(cur: dict[str, Any], v: Any) -> dict[str, str]:
    if not isinstance(v, dict):
        raise ValueError("workflow_hosts must map workflow ids to Deck hosts")
    merged = dict(cur.get("workflow_hosts") or {})
    for key, host in cast(dict[str, Any], v).items():
        if not re.fullmatch(r"[\w.-]{1,160}", key):
            raise ValueError("Invalid workflow id")
        if host is None or host == "":
            merged.pop(key, None)
        elif isinstance(host, str) and host in inventory():
            merged[key] = host
        else:
            raise ValueError("Unknown workflow host")
    return merged


def _merge_model_levels(cur: dict[str, Any], v: Any) -> dict[str, dict[str, str]]:
    if not isinstance(v, dict):
        raise ValueError("model_levels must be an object of weak|medium|big: {agent, model, effort?}")
    levels: dict[str, dict[str, str]] = {
        k: dict(val) for k, val in cast(dict[str, Any], cur.get("model_levels") or {}).items()
        if k in MODEL_LEVELS and isinstance(val, dict)
    }
    for level, raw_e in cast(dict[Any, Any], v).items():
        if level not in MODEL_LEVELS:
            raise ValueError(f"model level must be one of {MODEL_LEVELS}")
        entry = _clean_model_level(str(level), raw_e)
        if entry:
            levels[str(level)] = entry
        else:
            levels.pop(str(level), None)
    return levels


def resolve_model_level(level: str) -> dict[str, str] | None:
    """Saved {agent, model?, effort?} for a model level ('weak', 'medium', 'big'), or None if unset/invalid."""
    if level not in MODEL_LEVELS:
        return None
    raw = load_settings().get("model_levels")
    entry = raw.get(level) if isinstance(raw, dict) else None
    try:
        return _clean_model_level(level, entry)
    except ValueError:
        return None


def _clean_samp(k: str, v: Any) -> int | float:
    lo, hi = SAMPLING[k]
    try:
        n = _num(v, as_float=k != "top_k")
    except (TypeError, ValueError):
        raise ValueError(f"{k} must be a number") from None
    if not lo <= n <= hi:
        raise ValueError(f"{k} must be from {lo} to {hi}")
    return n


def _merge_sampling(cur: dict[str, Any], v: Any) -> dict[str, dict[str, int | float]]:
    if not isinstance(v, dict) or not all(isinstance(x, dict) for x in cast(dict[str, Any], v).values()):
        raise ValueError("sampling must be an object of agent: {param: number}")
    prev = cast(dict[str, dict[str, int | float]], cur.get("sampling") or {})
    samp: dict[str, dict[str, int | float]] = {a: dict(p) for a, p in prev.items()}
    for agent, params in cast(dict[str, dict[str, Any]], v).items():
        if agent not in SAMPLING_AGENTS:
            raise ValueError(f"sampling agent must be one of {SAMPLING_AGENTS}")
        for k, pv in params.items():
            if k not in SAMPLING:
                raise ValueError(f"sampling setting must be one of {tuple(SAMPLING)}")
            if pv in ("", None):
                samp.get(agent, {}).pop(k, None)
            else:
                samp.setdefault(agent, {})[k] = _clean_samp(k, pv)
    return {a: p for a, p in samp.items() if p}


def _merge_plugins(cur: dict[str, Any], v: Any) -> dict[str, dict[str, bool]]:
    if not isinstance(v, dict):
        raise ValueError("plugins must be an object of plugin_id: {enabled: bool}")
    pmap: dict[str, dict[str, bool]] = dict(cur.get("plugins") or {})
    for pid, cfg in cast(dict[Any, Any], v).items():
        if not isinstance(pid, str) or not _SAFE_NAME.fullmatch(pid):
            raise ValueError(f"invalid plugin id: {pid!r}")
        if cfg is None:
            pmap.pop(pid, None)
        elif isinstance(cfg, dict) and "enabled" in cfg:
            pmap[pid] = {"enabled": bool(cast(dict[str, Any], cfg)["enabled"])}
        else:
            raise ValueError("plugin entry must be {enabled: bool} or null")
    return pmap


def _recent_key(agent: str, model: str) -> tuple[str, str]:
    low = model.lower()
    if agent == "agy":
        low = EFFORT_SUFFIX_RE.sub("", low)
    return (agent, low)


def _valid_recent_model(agent: str, model: str) -> bool:
    if agent not in agents.AGENTS or not agents.valid_model(agent, model):
        return False
    return agent != "opencode" or ("/" in model and all(model.split("/", 1)))


def _recent_models(_c: dict[str, Any], v: Any) -> list[dict[str, str]]:
    if not isinstance(v, list):
        raise ValueError("recent_models must be a list of {p, m} objects")
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in cast(list[Any], v):
        if not isinstance(item, dict):
            continue
        ed = cast(dict[str, Any], item)
        p, m = str(ed.get("p") or "").strip(), str(ed.get("m") or "").strip()
        if not _valid_recent_model(p, m):
            continue
        key = _recent_key(p, m)
        if key in seen:
            continue
        seen.add(key)
        out.append({"p": p, "m": m})
        if len(out) >= MAX_RECENT_MODELS:
            break
    return out


def _prepend_recent(cur: Any, agent: str, model: str) -> list[dict[str, str]]:
    items = _recent_models({}, cur if isinstance(cur, list) else [])
    key = _recent_key(agent, model)
    return [{"p": agent, "m": model}, *(x for x in items if _recent_key(x["p"], x["m"]) != key)][:MAX_RECENT_MODELS]


def _valid_effort(agent: str, effort: str) -> bool:
    sp = agents.spec(agent)
    return bool(sp and sp.efforts and effort in sp.efforts)


def _apply_last_model(s: dict[str, Any], agent: str, model: str = "", effort: str = "") -> None:
    if not s.get("modellast"):
        return
    s["agent"] = agent
    if model:
        models: dict[str, str] = dict(s.get("model") or {})
        models[agent] = model
        s["model"] = models
    if effort and _valid_effort(agent, effort):
        effs: dict[str, str] = dict(s.get("effort") or {})
        effs[agent] = effort
        s["effort"] = effs
    elif agent == "agy" and model and (m := EFFORT_SUFFIX_RE.search(model)):
        effs = dict(s.get("effort") or {})
        effs["agy"] = m.group(1).lower()
        s["effort"] = effs


_BOOLS = ("yolo", "debug", "hosting", "chatjump", "readernote", "chattools", "thinkopen", "notesopen", "shelfagents",
          "sessionagents", "composer", "padfullshut", "statusbar", "git_checkpoints", "scriptshut", "agentpick",
          "modellast", "scripts", "mobileui")
FIELDS: dict[str, FieldValidator] = {
    **{k: (lambda _c, v: bool(v)) for k in _BOOLS},
    "agent": _choice("agent", lambda: agents.AGENTS),
    **{k: _choice(k, (lambda a=a: a)) for k, a in CHOICES.items()},
    "alias": lambda _c, v: str(v).strip()[:24], "statusfmt": lambda _c, v: str(v).strip()[:160],
    "acp_command": lambda _c, v: str(v).strip()[:300],
    "session": lambda _c, v: str(v)[:80], "pcsession": lambda _c, v: str(v)[:80],
    "led": _led, "folder": _folder, "order": _order, "stt_model": _stt_model,
    "pad": _str_list(40, 200, "pad must be a list of key ids"),
    "hostshut": _str_list(80, 50, "hostshut must be a list of host names"),
    "tabs": _str_list(80, 200, "tabs must be a list of session names"),
    "statusitems": _subset("statusitems", STATUS_ITEMS), "hidekeys": _subset("hidekeys", QUICK_KEYS, ordered=True),
    "hidemobiletabs": _str_list(40, 40, "hidemobiletabs must be a list of tab ids"),
    "hidemobilebar": _str_list(40, 40, "hidemobilebar must be a list of bar button ids"),
    "disabled_skills": _disabled_skills, "recent_models": _recent_models, "layout": lambda _c, v: clean_layout(v),
    "layouts": _layouts, "tabfolders": _tabfolders, "hostnames": _merge_hostnames,
    "effort": _merge_effort, "model": _merge_model, "model_levels": _merge_model_levels,
    "workflow_hosts": _merge_workflow_hosts,
    "sampling": _merge_sampling, "plugins": _merge_plugins,
    "font": _int_range(10, 36, "font"), "pcfont": _int_range(10, 36, "font"),
    "ui": _int_range(75, 150, "UI size"), "pcui": _int_range(75, 150, "UI size"),
    "uitext": _int_range(75, 150, "UI text"), "pcuitext": _int_range(75, 150, "UI text"),
}


def _write_settings_locked(s: dict[str, Any], *, sync: bool) -> dict[str, Any]:
    cleaned = {k: v for k, v in s.items() if k not in RETIRED
               and (v not in ("", [], {}, None) or k == "statusitems") and DEFAULTS.get(k, object()) != v}
    p = config.settings_path()
    store.write_json(p, cleaned, indent=2)
    _SETTINGS_CACHE.set(p, cleaned, clone=copy.deepcopy)
    if sync:
        site.note_write("settings.json")
    return cleaned


def _group_session(s: dict[str, Any], group: Any) -> None:
    """Append under the settings lock so simultaneous launches keep sibling tabs."""
    if not isinstance(group, dict):
        raise ValueError("group_session requires parent and child tabs")
    parent, child = group.get("parent"), group.get("child")
    for tab in (parent, child):
        if not isinstance(tab, str) or len(tab) > 120 or not re.fullmatch(r"[^/]+/[^/]+", tab):
            raise ValueError("expected host/session")
    folders = _tabfolders(s, s.get("tabfolders") or [])
    if any(child in f["tabs"] for f in folders):
        return
    folder = next((f for f in folders if parent in f["tabs"]), None)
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
    with _lock:
        s = load_settings()
        if "group_session" in raw:
            _group_session(s, raw["group_session"])
        prev_models = dict(s.get("model") or {})
        for key, validator in FIELDS.items():
            if key in raw:
                s[key] = validator(s, raw[key])
        if "model" in raw and "recent_models" not in raw and isinstance(raw["model"], dict):
            for kind, model in cast(dict[str, Any], raw["model"]).items():
                if isinstance(model, str) and model and model != prev_models.get(kind) and _valid_recent_model(kind, model):
                    s["recent_models"] = _prepend_recent(s.get("recent_models"), kind, model)
        s = _write_settings_locked(s, sync=any(k not in site.PER_NODE for k in raw))
        if "disabled_skills" in raw:
            try:
                skills.apply_disabled()
            except OSError:
                return s
        return s


def record_model_use(agent: str, model: str = "", *, effort: str = "", set_default: bool = True) -> dict[str, Any]:
    with _lock:
        s = load_settings()
        clean_model = model.strip()
        clean_effort = effort.strip().lower()
        valid_model = bool(clean_model) and _valid_recent_model(agent, clean_model)
        valid_effort = bool(clean_effort) and _valid_effort(agent, clean_effort)
        if valid_model or valid_effort:
            before = copy.deepcopy(s)
            if valid_model:
                s["recent_models"] = _prepend_recent(s.get("recent_models"), agent, clean_model)
            if set_default:
                _apply_last_model(s, agent, clean_model if valid_model else "", clean_effort if valid_effort else "")
            if s != before:
                s = _write_settings_locked(s, sync=True)
        return {
            "agent": s.get("agent", DEFAULTS["agent"]),
            "model": dict(s.get("model") or {}),
            "effort": dict(s.get("effort") or {}),
            "recent_models": list(s.get("recent_models") or []),
        }


LED_PALETTE = ["#ff4f12", "#31d158", "#3d8bff", "#b26bff", "#ffc21a", "#22c7b8", "#ff5c8a"]


def inventory() -> dict[str, dict[str, Any]]:
    def _read(p: Path) -> dict[str, dict[str, Any]]:
        try:
            with open(p, "rb") as f:
                inv = cast(dict[str, Any], tomllib.load(f).get("hosts", {}))
        except (FileNotFoundError, tomllib.TOMLDecodeError):
            inv = {}
        return {n: cast(dict[str, Any], h) for n, h in inv.items()
                if isinstance(h, dict) and cast(dict[str, Any], h).get("deck_url")}
    return _INV_CACHE.get(Path(config.INVENTORY), _read, clone=lambda d: {n: dict(h) for n, h in d.items()})


def hosts() -> dict[str, Any]:
    decks = inventory()
    taken = {str(h["led"]).lower() for h in decks.values() if h.get("led")}
    spare = itertools.cycle([c for c in LED_PALETTE if c not in taken] + LED_PALETTE)
    out: list[dict[str, Any]] = [
        {"name": n, "aka": h.get("aka", ""), "url": h["deck_url"], "current": n == config.HOST_NAME,
         "led": h.get("led") or next(spare)} for n, h in decks.items()
    ]
    keys, mine, my_iroh = links.inventory_keys(decks), load_settings(), links.iroh_id()
    hostnames = cast(dict[str, dict[str, str]], mine.get("hostnames") or {})
    for x in out:
        h = decks[x["name"]]
        if x["current"]:
            x["led"] = mine.get("led") or x["led"]
            if my_iroh:
                x["iroh"] = my_iroh
        else:
            x["web"], x["via"] = h["deck_url"], "tailscale" if ".ts.net" in h["deck_url"] else "address"
            if key := keys.get(x["name"]):
                x["iroh"] = key
                if fwd := links.route(key):
                    x["url"], x["via"] = fwd, "iroh"
        set_ = hostnames.get(x["name"], {})
        x["aka"], x["led"] = set_.get("alias") or x["aka"], set_.get("led") or x["led"]
    led = next((x["led"] for x in out if x["current"]), None) or mine.get("led") or LED_PALETTE[0]
    return {"current": config.HOST_NAME, "alias": mine.get("alias", ""), "led": led, "palette": LED_PALETTE,
            "pad": mine.get("pad", []), "hosts": out}


def peers() -> list[dict[str, Any]]:
    return [h for h in hosts()["hosts"] if not h["current"]]


def peer_url(h: dict[str, Any], path: str) -> str:
    return str(h["url"]).rstrip("/") + path


def _read_recent() -> list[str]:
    raw = store.read_json(config.recent_path(), [])
    return [str(r) for r in cast(list[Any], raw)] if isinstance(raw, list) else []


def remember_folder(cwd: str) -> None:
    with _lock:
        recent = _read_recent()
        store.write_json(config.recent_path(), [cwd, *(r for r in recent if r != cwd)][:8],
                         indent=None, trailing_newline=False)


def _folder_roots() -> list[Path]:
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


def folders() -> dict[str, Any]:
    recent = _read_recent()
    projects: list[str] = []
    seen: set[str] = set()
    for root in _folder_roots():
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
