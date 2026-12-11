"""The Settings sheet: the choices, defaults and validation of every setting, the recent folders, and the hosts of
this Deck (its inventory)."""
import copy
import itertools
import math
import os
import re
import threading
import tomllib
from pathlib import Path

from . import config, store
from .agents import AGENTS, EFFORTS, MODELS
from .config import settings_path  # noqa: F401  (re-exported: the settings file's path, as callers know it)

_lock = threading.RLock()
_SETTINGS_CACHE: dict = {"key": None, "data": None}
_INV_CACHE: dict = {"key": None, "data": None}


def _stat_sig(p: Path):
    try:
        st = p.stat()
        return (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(p), -1, -1)

RETIRED = ("look", "textterm", "pcsession2", "pidurable", "crop", "chat", "openrouter", "start",
           "brain", "describe", "describer")

# ---- the Settings sheet ----

def valid_model(kind, model):
    """Model catalogs change independently of Deck; accept aliases and provider/model IDs, never flags or whitespace."""
    return kind in MODELS and isinstance(model, str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@+~-]{0,255}", model))

# OpenCode sampling per agent (Harness → Sampling), applied by an OpenCode plugin. Ranges: OpenRouter's.
SAMPLING = {"temperature": (0.0, 2.0), "top_p": (0.0, 1.0), "top_k": (0, 1000)}
SAMPLING_AGENTS = ("plan", "build")

# Settings sheet choices and their defaults (a missing key means the default).
CHOICES = {"agent": AGENTS,
           "theme": ("system", "light", "dark"), "palette": ("default", "elkrock"),
           "shelfnew": ("bottom", "top"),
           "sendmode": ("queue", "now")}
# The PC's margins beside the session pane are gone (user 2026-11-21: "make the side columns always at the edge, no
# more adjsut margin"): their keys (padcw, feedcw, termw, b* for Minimize, full) are dropped, saved ones too.
LAYOUT_WIDTHS = ("padw", "feedw")
LAYOUT_FLAGS = ("nopad", "nofeed", "nobottom", "msgshut")
QUICK_KEYS = ("harness", "esc", "tab", "stab", "ctrlc", "up", "down", "left", "right", "enter")
STATUS_ITEMS = ("model", "context", "limits", "cost", "mode", "other", "folder", "host")
STATUS_DEFAULTS = ["model", "context", "limits", "cost", "mode", "other"]
DEFAULTS = {"agent": "claude", "agentlast": False, "agentpick": True,
            "folder": "", "yolo": False, "hosting": True, "debug": False,
            "theme": "system", "palette": "default", "font": 13, "pcfont": 13, "ui": 100,
            "pcui": 100, "uitext": 100, "pcuitext": 100,
            "composer": True,
            "statusbar": True, "statusitems": list(STATUS_DEFAULTS), "statusfmt": "",
            "shelfnew": "bottom", "shelfagents": False, "sessionagents": False,
            "chattools": True,
            "thinkopen": False, "notesopen": False, "chatjump": True, "readernote": True,
            "sendmode": "queue", "padfullshut": False,
            "git_checkpoints": False, "acp_command": "", "stt_model": "auto", "disabled_skills": []}


def settings() -> dict:
    """All settings with defaults filled in."""
    s = {**DEFAULTS, "alias": "", "led": "", "pad": [], "hidekeys": [], "hostnames": {}, "plugins": {},
         "disabled_skills": [], **load_settings()}
    # layouts saved before a key was retired (the margins' widths) read without it
    known = lambda lay: {k: v for k, v in lay.items() if k in LAYOUT_FLAGS + LAYOUT_WIDTHS} if isinstance(lay, dict) else {}
    if "layout" in s:
        s["layout"] = known(s["layout"])
    if isinstance(s.get("layouts"), list):
        s["layouts"] = [{**x, "layout": known(x.get("layout"))} for x in s["layouts"] if isinstance(x, dict)]
    return s


def default_folder() -> str:
    return os.path.expanduser(load_settings().get("folder") or config.WORK)


def load_settings() -> dict:
    """This Deck's settings as saved (the Settings sheet; alias = the whole Deck's name, led its colour: these override the
    inventory's). {} before anything was saved."""
    p = config.settings_path()
    sig = _stat_sig(p)
    with _lock:
        if _SETTINGS_CACHE["key"] == sig and _SETTINGS_CACHE["data"] is not None:
            return copy.deepcopy(_SETTINGS_CACHE["data"])
    raw = store.read_json(p, {})
    clean = {k: v for k, v in raw.items() if k not in RETIRED} if isinstance(raw, dict) else {}
    with _lock:
        _SETTINGS_CACHE.update(key=_stat_sig(p), data=copy.deepcopy(clean))
    return clean


def _strict_int(v) -> int:
    if isinstance(v, bool):
        raise ValueError("boolean not allowed")
    return int(v)


def _strict_float(v) -> float:
    if isinstance(v, bool):
        raise ValueError("boolean not allowed")
    n = float(v)
    if not math.isfinite(n):
        raise ValueError("non-finite number")
    return n


def clean_layout(raw):
    """Desktop columns: widths in px, and which are collapsed."""
    if not isinstance(raw, dict):
        raise ValueError("layout must be an object")
    try:
        return {k: bool(v) if k in LAYOUT_FLAGS else max(0, min(2000, _strict_int(v)))
                for k, v in raw.items() if k in LAYOUT_FLAGS + LAYOUT_WIDTHS and v}
    except (TypeError, ValueError):
        raise ValueError("layout widths must be numbers") from None


# A saved layout's sizes: what the Layouts menu sets beside the columns (UI size, UI text, Text size)
LAYOUT_SIZES = {"font": (10, 36), "pcfont": (10, 36), "ui": (75, 150), "pcui": (75, 150),
                "uitext": (75, 150), "pcuitext": (75, 150)}


def clean_sizes(raw):
    if not isinstance(raw, dict):
        return {}
    try:
        return {k: max(LAYOUT_SIZES[k][0], min(LAYOUT_SIZES[k][1], _strict_int(v))) for k, v in raw.items() if k in LAYOUT_SIZES}
    except (TypeError, ValueError):
        raise ValueError("layout sizes must be numbers") from None


def save_settings(raw: dict) -> dict:
    """Update only the fields given; an empty alias/led/pad clears that field."""
    with _lock:
        return _save_settings_locked(raw)


def _save_settings_locked(raw: dict) -> dict:
    s = load_settings()
    if "alias" in raw:
        s["alias"] = str(raw["alias"]).strip()[:24]
    if "hostnames" in raw:  # {host: {alias, led}}: any host's name and colour, set from any host; shared by the Deck (user)
        if not isinstance(raw["hostnames"], dict):
            raise ValueError("hostnames must be an object of host: {alias, led}")
        names = dict(s.get("hostnames") or {})
        for host, v in raw["hostnames"].items():
            v = v if isinstance(v, dict) else {}
            entry = {"alias": str(v.get("alias", "")).strip()[:24], "led": str(v.get("led", "")).strip().lower()}
            if entry["led"] and not re.fullmatch(r"#[0-9a-f]{6}", entry["led"]):
                raise ValueError("colour must look like #ff4f12")
            entry = {k: x for k, x in entry.items() if x}
            if entry:
                names[str(host)[:64]] = entry
            else:
                names.pop(str(host), None)
        s["hostnames"] = names
    if "led" in raw:
        s["led"] = str(raw["led"]).strip().lower()
        if s["led"] and not re.fullmatch(r"#[0-9a-f]{6}", s["led"]):
            raise ValueError("colour must look like #ff4f12")
    if "pad" in raw:  # key order on the Pad: built-in ids and saved key ids
        if not isinstance(raw["pad"], list):
            raise ValueError("pad must be a list of key ids")
        s["pad"] = [str(x)[:40] for x in raw["pad"]][:200]
    for k, allowed in CHOICES.items():
        if k in raw:
            if raw[k] not in allowed:
                raise ValueError(f"{k} must be one of {allowed}")
            s[k] = raw[k]
    if "folder" in raw:
        s["folder"] = str(raw["folder"]).strip()[:200]
        if s["folder"] and not os.path.isdir(os.path.expanduser(s["folder"])):
            raise ValueError(f"folder not found: {s['folder']}")
    if "yolo" in raw:
        s["yolo"] = bool(raw["yolo"])
    if "debug" in raw:  # chats show what Deck adds and hides (its instructions, stamps, reminders, hook output)
        s["debug"] = bool(raw["debug"])
    if "hosting" in raw:  # off: a client-only PC (no sessions of its own; new ones start on a linked PC)
        s["hosting"] = bool(raw["hosting"])
    if "order" in raw:  # the nodes, highest first: the first one up serves the site and writes its state (deck/site.py)
        if not isinstance(raw["order"], list) or not all(isinstance(x, str) for x in raw["order"]):
            raise ValueError("order must be a list of host names")
        s["order"] = [x for x in dict.fromkeys(raw["order"]) if x][:16]
    if "effort" in raw:  # {agent: level}: merged into the saved ones; "" clears that agent's (its own default)
        if not isinstance(raw["effort"], dict):
            raise ValueError("effort must be an object of agent: level")
        eff = dict(s.get("effort") or {})
        for kind, level in raw["effort"].items():
            if kind not in EFFORTS or level not in ("", *EFFORTS[kind]):
                raise ValueError(f"{kind} effort must be one of {EFFORTS.get(kind, ())}")
            if level:
                eff[kind] = level
            else:
                eff.pop(kind, None)
        s["effort"] = eff
    if "model" in raw:  # {agent: alias}: merged into the saved ones; "" clears that agent's (its own default)
        if not isinstance(raw["model"], dict):
            raise ValueError("model must be an object of agent: model")
        models = dict(s.get("model") or {})
        for kind, model in raw["model"].items():
            if kind not in MODELS or (model != "" and not valid_model(kind, model)):
                raise ValueError(f"{kind} model must be a model ID or blank for the agent default")
            if model and kind == "opencode" and ("/" not in model or not all(model.split("/", 1))):
                raise ValueError("OpenCode model must use provider/model")
            if model:
                models[kind] = model
            else:
                models.pop(kind, None)
        s["model"] = models
    if "sampling" in raw:  # {agent: {param: number}} for OpenCode's agents, merged; "" or None clears that param
        if not isinstance(raw["sampling"], dict) or not all(isinstance(v, dict) for v in raw["sampling"].values()):
            raise ValueError("sampling must be an object of agent: {param: number}")
        samp = {a: dict(v) for a, v in (s.get("sampling") or {}).items()}
        for agent, params in raw["sampling"].items():
            if agent not in SAMPLING_AGENTS:
                raise ValueError(f"sampling agent must be one of {SAMPLING_AGENTS}")
            for k, v in params.items():
                if k not in SAMPLING:
                    raise ValueError(f"sampling setting must be one of {tuple(SAMPLING)}")
                if v in ("", None):
                    samp.get(agent, {}).pop(k, None)
                    continue
                lo, hi = SAMPLING[k]
                try:
                    v = _strict_int(v) if k == "top_k" else _strict_float(v)
                except (TypeError, ValueError):
                    raise ValueError(f"{k} must be a number") from None
                if not lo <= v <= hi:
                    raise ValueError(f"{k} must be from {lo} to {hi}")
                samp.setdefault(agent, {})[k] = v
        s["sampling"] = {a: v for a, v in samp.items() if v}
    if "chatjump" in raw:  # back in a chat left at its bottom: on, at the newest reply; off, where it was left
        s["chatjump"] = bool(raw["chatjump"])
    if "readernote" in raw:  # messages name the documents open in the reader beside the chat; off: never
        s["readernote"] = bool(raw["readernote"])
    if "chattools" in raw:  # chats show the agent's tool calls (commands, edits); off: only the conversation
        s["chattools"] = bool(raw["chattools"])
    if "thinkopen" in raw:  # chats show the agent's thinking expanded; off: folded under "Thinking"
        s["thinkopen"] = bool(raw["thinkopen"])
    if "notesopen" in raw:  # chats show edits to the machine notes repo (DECK_NOTES) opened; off: folded like the rest
        s["notesopen"] = bool(raw["notesopen"])
    if "shelfagents" in raw:  # agents may read the shelf (GET /api/shelf/agent; the shelf's own checkbox)
        s["shelfagents"] = bool(raw["shelfagents"])
    if "sessionagents" in raw:  # agents may list, read and message the other sessions (/api/agent/sessions)
        s["sessionagents"] = bool(raw["sessionagents"])
    if "composer" in raw:  # Terminal message box; off = type straight into the terminal
        s["composer"] = bool(raw["composer"])
    if "padfullshut" in raw:  # PC session column collapses to a thin edge strip instead of an icon rail
        s["padfullshut"] = bool(raw["padfullshut"])
    if "statusbar" in raw:  # Chat footer status line visibility
        s["statusbar"] = bool(raw["statusbar"])
    if "statusitems" in raw:  # Enabled status line chips (order preserved)
        if not isinstance(raw["statusitems"], list) or not set(raw["statusitems"]) <= set(STATUS_ITEMS):
            raise ValueError(f"statusitems must be a list from {STATUS_ITEMS}")
        s["statusitems"] = list(dict.fromkeys(raw["statusitems"]))
    if "statusfmt" in raw:  # Optional custom status line template
        s["statusfmt"] = str(raw["statusfmt"]).strip()[:160]
    if "git_checkpoints" in raw:  # turn-end Git hidden-ref snapshots (refs/deck/checkpoints/<session>/<turn>)
        s["git_checkpoints"] = bool(raw["git_checkpoints"])
    if "acp_command" in raw:  # command line for generic ACP (Agent Client Protocol) stdio agent
        s["acp_command"] = str(raw["acp_command"]).strip()[:300]
    if "stt_model" in raw:  # modular voice-to-text backend/model selector forwarded to DECK_TRANSCRIBE_URL
        val = str(raw["stt_model"] or "auto").strip()[:120]
        if val and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,119}", val):
            raise ValueError("invalid stt_model")
        s["stt_model"] = val or "auto"
    if "plugins" in raw:  # {plugin_dir: {enabled: bool}}: merged like Antigravity's config.json plugins map
        if not isinstance(raw["plugins"], dict):
            raise ValueError("plugins must be an object of plugin_id: {enabled: bool}")
        pmap = dict(s.get("plugins") or {})
        for pid, cfg in raw["plugins"].items():
            if not isinstance(pid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}", pid):
                raise ValueError(f"invalid plugin id: {pid!r}")
            if cfg is None:
                pmap.pop(pid, None)
            elif isinstance(cfg, dict) and "enabled" in cfg:
                pmap[pid] = {"enabled": bool(cfg["enabled"])}
            else:
                raise ValueError("plugin entry must be {enabled: bool} or null")
        s["plugins"] = pmap
    if "disabled_skills" in raw:  # skill names hidden from Deck / palette and unlinked from agent skill folders
        if not isinstance(raw["disabled_skills"], list):
            raise ValueError("disabled_skills must be a list of skill names")
        seen_sk: set[str] = set()
        out_sk: list[str] = []
        for item in raw["disabled_skills"][:200]:
            name = str(item or "").strip()
            if not name or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}", name):
                raise ValueError(f"invalid skill name: {item!r}")
            if name not in seen_sk:
                seen_sk.add(name)
                out_sk.append(name)
        s["disabled_skills"] = out_sk
    # Page state shared by every browser and the Deck app on this host, so each opens where the last one left off.
    if "tabfolders" in raw:  # folders in the tab list: [{id, title, open, tabs: session names}] (05-tabs.js renderChips)
        if not isinstance(raw["tabfolders"], list):
            raise ValueError("tabfolders must be a list")
        s["tabfolders"] = [{"id": str(f["id"])[:24], "title": " ".join(str(f.get("title") or "Folder").split())[:40] or "Folder",
                            "open": bool(f.get("open", True)), "tabs": [str(t)[:120] for t in f.get("tabs") or []][:200]}
                           for f in raw["tabfolders"][:50] if isinstance(f, dict) and f.get("id")]
    if "scriptshut" in raw:  # the tab column's scripts half folded away (04-pad.js applyScriptShut)
        s["scriptshut"] = bool(raw["scriptshut"])
    if "agentpick" in raw:  # + asks which agent (on), or starts Default agent `agent` straight away (off; user)
        s["agentpick"] = bool(raw["agentpick"])
    if "agentlast" in raw:  # Default agent "Last used": each agent session started becomes `agent` (05-tabs.js
        s["agentlast"] = bool(raw["agentlast"])  # startAgent; user 2026-12-11: "each new session Previous agent used")
    if "scripts" in raw:  # the Scripts bar shows when on, or when a script exists (04-pad.js applyScriptShut; user)
        s["scripts"] = bool(raw["scripts"])
    if "hostshut" in raw:  # hosts whose sessions the tab column hides under their header (05-tabs.js toggleHost)
        if not isinstance(raw["hostshut"], list):
            raise ValueError("hostshut must be a list of host names")
        s["hostshut"] = [str(x)[:80] for x in raw["hostshut"]][:50]
    if "tabs" in raw:  # Terminal tab order (session names)
        if not isinstance(raw["tabs"], list):
            raise ValueError("tabs must be a list of session names")
        s["tabs"] = [str(x)[:80] for x in raw["tabs"]][:200]
    for k in ("session", "pcsession"):  # the session the Terminal shows: phones, wide screens (PC app window, browsers)
        if k in raw:
            s[k] = str(raw[k])[:80]
    if "layout" in raw:  # desktop columns: widths in px, and which are collapsed
        s["layout"] = clean_layout(raw["layout"])
    if "layouts" in raw:  # saved layouts, each a header button that restores it (02-prefs.js renderLayouts)
        if not isinstance(raw["layouts"], list):
            raise ValueError("layouts must be a list")
        s["layouts"] = [{"id": str(x["id"])[:24], "name": " ".join(str(x.get("name") or "Layout").split())[:40] or "Layout",
                         "layout": clean_layout(x.get("layout") or {}),
                         **({"sizes": z} if (z := clean_sizes(x.get("sizes"))) else {})}
                        for x in raw["layouts"][:12] if isinstance(x, dict) and x.get("id")]
    if "hidekeys" in raw:  # Terminal quick keys the user turned off
        if not isinstance(raw["hidekeys"], list) or not set(raw["hidekeys"]) <= set(QUICK_KEYS):
            raise ValueError(f"hidekeys must be a list from {QUICK_KEYS}")
        s["hidekeys"] = [k for k in QUICK_KEYS if k in raw["hidekeys"]]
    for k in ("font", "pcfont"):  # terminal font size: phones, wide screens (PC app window, browsers)
        if k in raw:
            try:
                s[k] = max(10, min(36, _strict_int(raw[k])))
            except (TypeError, ValueError):
                raise ValueError("font must be a number") from None
    for k in ("ui", "pcui"):  # UI size, the whole page's zoom in percent (the Layouts menu): phones, wide screens
        if k in raw:
            try:
                s[k] = max(75, min(150, _strict_int(raw[k])))
            except (TypeError, ValueError):
                raise ValueError("UI size must be a number") from None
    for k in ("uitext", "pcuitext"):  # UI text, the page's own text (not chats or terminals) in percent: phones, wide screens
        if k in raw:
            try:
                s[k] = max(75, min(150, _strict_int(raw[k])))
            except (TypeError, ValueError):
                raise ValueError("UI text must be a number") from None
    # Drop cleared, retired and default values so the file only holds what was changed.
    s = {k: v for k, v in s.items() if k not in RETIRED
         and (v not in ("", [], {}, None) or k == "statusitems") and DEFAULTS.get(k, object()) != v}
    p = config.settings_path()
    store.write_json(p, s, indent=2)
    _SETTINGS_CACHE.update(key=_stat_sig(p), data=copy.deepcopy(s))
    from . import site
    if any(k not in site.PER_NODE for k in raw):
        site.note_write("settings.json")
    if "disabled_skills" in raw:
        try:
            from . import skills as skills_mod
            skills_mod.apply_disabled()
        except Exception:
            pass
    return s


# ---- this Deck's hosts ----

# Power-LED colour per host: inventory `led` wins; others take the next unused palette colour.
LED_PALETTE = ["#ff4f12", "#31d158", "#3d8bff", "#b26bff", "#ffc21a", "#22c7b8", "#ff5c8a"]


def inventory() -> dict:
    """The machine notes inventory's Deck hosts (inventory.toml entries with deck_url), by name."""
    p = Path(config.INVENTORY)
    sig = _stat_sig(p)
    with _lock:
        if _INV_CACHE["key"] == sig and _INV_CACHE["data"] is not None:
            return {n: dict(h) for n, h in _INV_CACHE["data"].items()}
    try:
        with open(p, "rb") as f:
            inv = tomllib.load(f).get("hosts", {})
    except (FileNotFoundError, tomllib.TOMLDecodeError):
        inv = {}
    cleaned = {n: h for n, h in inv.items() if isinstance(h, dict) and h.get("deck_url")}
    with _lock:
        _INV_CACHE.update(key=_stat_sig(p), data={n: dict(h) for n, h in cleaned.items()})
    return cleaned


def hosts() -> dict:
    """Hosts that run Deck, from the machine notes inventory (inventory.toml entries with deck_url).

    `url` is how this host's server reaches it. An inventory host with an `iroh` key goes through its iroh forwarder
    while that answers (links.route), else its deck_url; `web` is always the deck_url (for browsers and the phone app)
    and `via` says which carries it now."""
    decks = inventory()
    from . import links
    taken = {h["led"].lower() for h in decks.values() if h.get("led")}
    spare = itertools.cycle([c for c in LED_PALETTE if c not in taken] + LED_PALETTE)
    out = [{"name": n, "aka": h.get("aka", ""), "url": h["deck_url"], "current": n == config.HOST_NAME,
            "led": h.get("led") or next(spare)} for n, h in decks.items()]
    keys = links.inventory_keys(decks)
    for x in out:
        h = decks[x["name"]]
        if x["current"]:
            continue
        x["web"], x["via"] = h["deck_url"], "tailscale" if ".ts.net" in h["deck_url"] else "address"
        if key := keys.get(x["name"]):
            x["iroh"] = key
            if fwd := links.route(key):
                x["url"], x["via"] = fwd, "iroh"
    mine = load_settings()
    for x in out:
        if x["current"]:
            x["led"] = mine.get("led") or x["led"]
            # its iroh key: the phone app reaches this host with no Tailscale (app/www: the Deck's hosts by key)
            if links.iroh_id():
                x["iroh"] = links.iroh_id()
    for x in out:  # names and colours set in Settings → Hosts → Names and colours win over the inventory's (user)
        set_ = (mine.get("hostnames") or {}).get(x["name"], {})
        x["aka"] = set_.get("alias") or x["aka"]
        x["led"] = set_.get("led") or x["led"]
    led = next((x["led"] for x in out if x["current"]), None) or mine.get("led") or LED_PALETTE[0]
    return {"current": config.HOST_NAME, "alias": mine.get("alias", ""), "led": led, "palette": LED_PALETTE,
            "pad": mine.get("pad", []), "hosts": out}



# ---- folders: the ask sheet's chips ----

def remember_folder(cwd: str) -> None:
    with _lock:
        raw = store.read_json(config.recent_path(), [])
        recent = raw if isinstance(raw, list) else []
        recent = [cwd] + [r for r in recent if r != cwd]
        store.write_json(config.recent_path(), recent[:8], indent=None, trailing_newline=False)


def folders() -> dict:
    """Folder chips for the ask sheet: default, recently used, and projects under WORK."""
    raw = store.read_json(config.recent_path(), [])
    recent = raw if isinstance(raw, list) else []
    try:
        projects = sorted(e.path for e in os.scandir(config.WORK) if e.is_dir() and not e.name.startswith("."))
    except FileNotFoundError:
        projects = []
    return {"default": config.shorten_home(default_folder()),
            "recent": [config.shorten_home(r) for r in recent if os.path.isdir(os.path.expanduser(r))],
            "projects": [config.shorten_home(p) for p in projects]}


