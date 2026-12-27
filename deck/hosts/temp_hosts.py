"""Hosts that exist for a few hours (a Spot VM): reached over iroh only, and dropped from the list at their end time."""
import math
import re
import threading
import time
from typing import Any, cast

from ..core import changes, config, store

FILE = "temp-hosts.json"
MAX_LIFE = 7 * 86400
MAX_EXTEND = 24
_NAME = re.compile(r"[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?")
_KEY = re.compile(r"[0-9a-f]{64}")
_lock = threading.Lock()
_CACHE: store.FileCache[dict[str, Any]] = store.FileCache()


def live() -> dict[str, dict[str, Any]]:
    """Inventory-shaped rows for the temporary hosts whose end time has not passed."""
    out: dict[str, dict[str, Any]] = {}
    for name, raw in _CACHE.get(config.DATA / FILE, store.read_dict).items():
        row = cast(dict[str, Any], raw) if isinstance(raw, dict) else {}
        end = row.get("expires")
        if _NAME.fullmatch(name) and _KEY.fullmatch(str(row.get("iroh"))) and isinstance(end, int) and end > time.time():
            until = row.get("until")
            out[name] = {"deck_url": "", "iroh": row["iroh"], "expires": end, "temp": True, "spot": row.get("spot") is not False,
                         "until": until if isinstance(until, int) else end}
    return out


def _save(rows: dict[str, dict[str, Any]]) -> None:
    store.write_json(config.DATA / FILE, {n: {k: r[k] for k in ("iroh", "expires", "until", "spot")} for n, r in rows.items()})
    _CACHE.clear()
    changes.saved(FILE)


def _soon(at: Any) -> bool:
    return isinstance(at, int) and not isinstance(at, bool) and 0 < at - time.time() <= MAX_LIFE


def add(name: str, iroh: str, expires: Any, permanent: set[str], *, until: Any = None, spot: bool = True) -> dict[str, Any]:
    """`until` is the latest end time an extension may reach; without it the host cannot be extended."""
    until = expires if until is None else until
    if not _NAME.fullmatch(name) or name in permanent:
        raise ValueError("a temporary host needs its own short lowercase name")
    if not _KEY.fullmatch(iroh):
        raise ValueError("iroh must be the host's 64-character key")
    if not _soon(expires) or not _soon(until) or until < expires:
        raise ValueError("expires and until must be times within the next 7 days, until the later one")
    with _lock:
        rows = live()
        rows[name] = {"iroh": iroh, "expires": expires, "until": until, "spot": spot}
        _save(rows)
    return {"ok": True, "name": name, "expires": expires}


def extend(name: str, hours: Any) -> dict[str, Any]:
    if isinstance(hours, bool) or not isinstance(hours, (int, float)) or not math.isfinite(hours) or not 0 < hours <= MAX_EXTEND:
        raise ValueError(f"hours must be above 0 and at most {MAX_EXTEND}")
    with _lock:
        rows = live()
        if name not in rows:
            raise ValueError(f"{name} is not a temporary host")
        end = rows[name]["expires"] + int(hours * 3600)
        if end > rows[name]["until"]:
            left = max(0, rows[name]["until"] - rows[name]["expires"]) / 3600
            raise ValueError(f"{name} can be extended by {math.floor(left * 10) / 10:g} more hours at most")
        rows[name]["expires"] = end
        _save(rows)
    return {"ok": True, "name": name, "expires": end}


def remove(name: str) -> dict[str, Any]:
    with _lock:
        rows = live()
        found = rows.pop(name, None) is not None
        if found:
            _save(rows)
    return {"ok": True, "removed": found}
