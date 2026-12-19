"""Device pairing: who may use this Deck.

A device pairs once by scanning a QR code (one-time code, 5 minutes) and waiting for approval from whoever made the
code (`deck-pair` on the host, or Settings on an already-paired device). It then holds a random secret in a cookie;
the host stores only its hash. Hosts reach each other (notes sync, updates) with a shared host key.

Enforcement (DECK_AUTH): "on" (default) = paired devices only (this host's own browser always gets in, and pairs the
first device); "auto" = open until the first device is approved, then on; "off".
"""
import argparse
import hashlib
import os
import secrets
import sys
import time
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

from . import config
from . import store as jstore

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

CODE_TTL = 300
COOKIE = "deck_device"
_DEV_CACHE: jstore.FileCache[dict[str, Any]] = jstore.FileCache()
_HOST_KEY_CACHE: jstore.FileCache[str] = jstore.FileCache()


def store_path() -> Path:
    return config.DATA / "devices.json"


def host_key_path() -> Path:
    return config.DATA / "host-key"


def _normalize_store(data: Any) -> dict[str, Any]:
    d: dict[str, Any] = cast(dict[str, Any], data) if isinstance(data, dict) else {}
    d.setdefault("devices", [])
    now = time.time()
    codes = [c for c in d.get("codes", []) if c["expires"] > now]
    d["codes"] = codes
    active_claims = {c.get("claim") for c in codes if c.get("claim")}
    d["devices"] = [x for x in d["devices"] if not x.get("pending") or x.get("id") in active_claims]
    return d


def _codes_live(d: dict[str, Any]) -> bool:
    now = time.time()
    return all(c["expires"] > now for c in d.get("codes", []))


def _read_cached() -> dict[str, Any]:
    if (hit := _DEV_CACHE.peek(store_path(), valid=_codes_live)) is not None:
        return hit
    with store(write=False) as d:
        return d


@contextmanager
def store(write: bool = True) -> Generator[dict[str, Any]]:
    """devices.json under a lock (the server and `deck-pair` both write it); write=False for plain reads."""
    p = store_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_suffix(".lock"), "a+", encoding="utf-8") as lock:
        if sys.platform == "win32":
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)  # released when the file closes
        else:
            fcntl.flock(lock, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        raw = _normalize_store(jstore.read_json(p, {}))
        yield raw
        if not write:
            _DEV_CACHE.set(p, {"devices": [dict(x) for x in raw["devices"]], "codes": [dict(c) for c in raw["codes"]]})
            return
        jstore.write_json(p, raw, indent=2, mode=0o600)
        _DEV_CACHE.clear()


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def enforced() -> bool:
    mode = os.environ.get("DECK_AUTH", "on").strip().lower()
    if mode != "auto":  # anything but off or auto (a typo, "true", "1") keeps pairing on
        return mode != "off"
    d = _read_cached()
    return any(not x.get("pending") for x in d["devices"])


# ---- pairing ----

def new_code(by: str) -> dict[str, Any]:
    """One-time pairing code; `by` names who must approve (a device id, or "host" for deck-pair)."""
    code = secrets.token_urlsafe(9)
    with store() as d:
        d["codes"].append({"hash": _hash(code), "expires": time.time() + CODE_TTL, "by": by, "claim": None})
    return {"code": code, "expires": int(time.time() + CODE_TTL)}


def claim(code: str, name: str) -> str:
    """The new device redeems a code: it gets a secret right away, usable once approved."""
    token = secrets.token_urlsafe(32)
    with store() as d:
        c = next((c for c in d["codes"] if c["hash"] == _hash(code)), None)
        if not c or c["claim"]:
            raise ValueError("pairing code is wrong, used or expired; make a new one")
        dev = {"id": uuid.uuid4().hex[:8], "name": (name.strip() or "Device")[:40], "hash": _hash(token),
               "created": int(time.time()), "last_seen": 0, "pending": True}
        d["devices"].append(dev)
        c["claim"] = dev["id"]
    return token


def pending(code: str) -> dict[str, str] | None:
    """The device waiting on this code, for the approver to see."""
    with store(write=False) as d:
        c = next((c for c in d["codes"] if c["hash"] == _hash(code)), None)
        dev = c and next((x for x in d["devices"] if x["id"] == c["claim"]), None)
        return {"id": dev["id"], "name": dev["name"]} if dev else None


def decide(code: str, by: str, allow: bool) -> None:
    with store() as d:
        c = next((c for c in d["codes"] if c["hash"] == _hash(code)), None)
        if not c or c["by"] != by or not c["claim"]:
            raise ValueError("nothing to approve for this code")
        if allow:
            for x in d["devices"]:
                if x["id"] == c["claim"]:
                    x.pop("pending", None)
        else:
            d["devices"] = [x for x in d["devices"] if x["id"] != c["claim"]]
        d["codes"].remove(c)


# ---- checking requests ----

def _find_dev(d: dict[str, Any], h: str) -> dict[str, Any] | None:
    return next((x for x in d["devices"] if secrets.compare_digest(x["hash"], h)), None)


def device_for(token: str | None, touch: bool = True) -> dict[str, Any] | None:
    """The device a cookie belongs to (pending included; callers check `pending`)."""
    if not token:
        return None
    h = _hash(token)
    dev = _find_dev(_read_cached(), h)
    if dev and touch and time.time() - dev.get("last_seen", 0) > 60:  # record last use about once a minute
        with store() as d:
            if (x := _find_dev(d, h)):
                x["last_seen"] = int(time.time())
    return dict(dev) if dev else None


def _read_host_key(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def host_key() -> str:
    """Shared by the user's hosts (notes sync, updates). Copy ~/.config/deck/host-key to each host."""
    return _HOST_KEY_CACHE.get(host_key_path(), _read_host_key)


def host_headers() -> dict[str, str]:
    """What one host sends another: the host key as a bearer token."""
    return {"Authorization": f"Bearer {host_key()}"}


def is_host(authorization: str | None) -> bool:
    key = host_key()
    return bool(key and authorization and secrets.compare_digest(authorization, f"Bearer {key}"))


def devices() -> list[dict[str, Any]]:
    with store(write=False) as d:
        return [{k: x[k] for k in ("id", "name", "created", "last_seen")} | {"pending": bool(x.get("pending"))}
                for x in d["devices"]]


def remove(dev_id: str) -> None:
    with store() as d:
        d["devices"] = [x for x in d["devices"] if x["id"] != dev_id]


# ---- deck-pair: pair a device from the host itself ----

def _print_qr(link: str) -> None:
    try:
        import qrcode  # noqa: PLC0415  (optional for minimal CLI installs)
    except ImportError:
        return
    q = cast(Any, qrcode).QRCode(border=1)
    q.add_data(link)
    q.print_ascii(invert=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="deck-pair", description="Pair a phone or browser with this Deck.")
    ap.add_argument("url", nargs="?", help="this Deck's address (default: first DECK_ORIGINS entry)")
    a = ap.parse_args(argv)
    base = a.url or os.environ.get("DECK_ORIGINS", "").split(",")[0] or "http://127.0.0.1:8787"
    c = new_code("host")
    link = f"{base.rstrip('/')}/#pair={c['code']}"
    # With deck-iroh running the link also carries the host's iroh key: the page's "Pair the Deck app instead" then
    # pairs the app over iroh.
    try:
        iroh_key = config.IROH_ID.read_text(encoding="utf-8").strip()
        if iroh_key:
            link += f"&iroh={quote(iroh_key, safe='')}&name={quote(config.HOST_NAME, safe='')}"
    except OSError:
        pass
    _print_qr(link)
    print(f"\nScan, or open on the device: {link}\nValid 5 minutes, once. Waiting for the device…")
    while time.time() < c["expires"]:
        p = pending(c["code"])
        if p:
            ok = input(f'Allow "{p["name"]}"? [y/N] ').strip().lower() == "y"
            decide(c["code"], "host", ok)
            print("Paired." if ok else "Refused.")
            return 0 if ok else 1
        time.sleep(1)
    print("Code expired.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
