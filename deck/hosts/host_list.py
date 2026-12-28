"""Every Deck host this one knows: the inventory file, linked hosts and temporary hosts, with their names and colours."""
import itertools
import re
import tomllib
from pathlib import Path
from typing import Any, cast

from ..core import config, settings, store
from . import linked_hosts, links, temp_hosts

_INV_CACHE: store.FileCache[dict[str, dict[str, Any]]] = store.FileCache()
_HEX_COLOR = re.compile(r"#[0-9a-f]{6}")


def _led(_c: dict[str, Any], v: Any) -> str:
    val = str(v).strip().lower()
    if val and not _HEX_COLOR.fullmatch(val):
        raise ValueError("colour must look like #ff4f12")
    return val


def _order(_c: dict[str, Any], v: Any) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(x, str) for x in cast(list[Any], v)):
        raise ValueError("order must be a list of host names")
    return [x for x in dict.fromkeys(cast(list[str], v)) if x][:16]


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


LED_PALETTE = ["#ff4f12", "#31d158", "#3d8bff", "#b26bff", "#ffc21a", "#22c7b8", "#ff5c8a"]


def inventory_file_hosts() -> dict[str, dict[str, Any]]:
    def _read(p: Path) -> dict[str, dict[str, Any]]:
        try:
            with open(p, "rb") as f:
                inv = cast(dict[str, Any], tomllib.load(f).get("hosts", {}))
        except (FileNotFoundError, tomllib.TOMLDecodeError):
            inv = {}
        return {n: cast(dict[str, Any], h) for n, h in inv.items()
                if isinstance(h, dict) and (cast(dict[str, Any], h).get("deck_url") or cast(dict[str, Any], h).get("iroh"))}
    return _INV_CACHE.get(Path(config.INVENTORY), _read, clone=lambda d: {n: dict(h) for n, h in d.items()})


def permanent_hosts() -> dict[str, dict[str, Any]]:
    fixed = inventory_file_hosts()
    fixed_lower = {k.lower() for k in fixed}
    return {n: h for n, h in linked_hosts.all_hosts().items() if n.lower() not in fixed_lower} | fixed


def inventory() -> dict[str, dict[str, Any]]:
    fixed = permanent_hosts()
    return fixed | {n: h for n, h in temp_hosts.live().items() if n not in fixed}


def hosts() -> dict[str, Any]:
    decks = inventory()
    taken = {str(h["led"]).lower() for h in decks.values() if h.get("led")}
    spare = itertools.cycle([c for c in LED_PALETTE if c not in taken] + LED_PALETTE)
    out: list[dict[str, Any]] = [
        {"name": n, "aka": h.get("aka", ""), "url": h.get("deck_url", ""), "current": n == config.HOST_NAME,
         "led": h.get("led") or next(spare)} for n, h in decks.items()
    ]
    keys, mine, my_iroh = links.inventory_keys(decks), settings.load_settings(), links.iroh_id()
    hostnames = cast(dict[str, dict[str, str]], mine.get("hostnames") or {})
    for x in out:
        h = decks[x["name"]]
        web_url = str(h.get("deck_url") or "")
        if x["current"]:
            x["led"] = mine.get("led") or x["led"]
            if my_iroh:
                x["iroh"] = my_iroh
        else:
            x["web"] = web_url
            x["via"] = "tailscale" if ".ts.net" in web_url else "address" if web_url else ""
            if key := keys.get(x["name"]):
                x["iroh"] = key
                fwd = links.route(key) if web_url else links.open_url(key)
                if fwd:
                    x["url"], x["via"] = fwd, "iroh"
        if h.get("linked"):
            x["linked"] = True
        if h.get("temp"):
            x["temp"], x["expires"], x["spot"] = True, h["expires"], h["spot"]
        set_ = hostnames.get(x["name"], {})
        x["aka"], x["led"] = set_.get("alias") or x["aka"], set_.get("led") or x["led"]
    led = next((x["led"] for x in out if x["current"]), None) or mine.get("led") or LED_PALETTE[0]
    return {"current": config.HOST_NAME, "alias": mine.get("alias", ""), "led": led, "palette": LED_PALETTE,
            "pad": mine.get("pad", []), "hosts": out}


def peers() -> list[dict[str, Any]]:
    return [h for h in hosts()["hosts"] if not h["current"]]


def peer_url(h: dict[str, Any], path: str) -> str:
    return str(h["url"]).rstrip("/") + path


settings.register(alias=settings.text(24), led=_led, order=_order, hostnames=_merge_hostnames,
                  workflow_hosts=_merge_workflow_hosts)
