"""Who sent a request: this computer, a paired device, another Deck host or the tunnel."""
import asyncio
import json
import os
import shutil
import subprocess
import time
from typing import Any

from aiohttp import web

from ..core import auth, config, store

_WHOIS: dict[str, tuple[str, float]] = {}


def via_tunnel(request: web.Request) -> bool:
    sock = request.transport and request.transport.get_extra_info("sockname")
    return bool(sock) and int(sock[1]) == config.TUNNEL_PORT


def on_self_mirror_port(request: web.Request) -> bool:
    port = request.app.get("self_mirror_port")
    if not port:
        return False
    sock = request.transport and request.transport.get_extra_info("sockname")
    return bool(sock) and int(sock[1]) == int(port)


def is_self_mirror(request: web.Request) -> bool:
    return (
        on_self_mirror_port(request)
        and request.remote in ("127.0.0.1", "::1")
        and request.headers.get("X-Forwarded-For") is None
    )


def is_local(request: web.Request) -> bool:
    if request.remote not in ("127.0.0.1", "::1") or via_tunnel(request) or on_self_mirror_port(request):
        return False
    xff = request.headers.get("X-Forwarded-For")
    if xff is None:
        return "Tailscale-User-Login" not in request.headers
    own = {ip.strip() for ip in os.environ.get("DECK_LOCAL_IPS", "").split(",") if ip.strip()}
    return xff.split(",")[-1].strip() in own


def tailnet_device(ip: str) -> str:
    name, at = _WHOIS.get(ip, ("", 0.0))
    if time.time() - at < 3600:
        return name
    ts = shutil.which("tailscale") or (r"C:\Program Files\Tailscale\tailscale.exe" if config.WINDOWS else "")
    if not ts or not os.path.isfile(ts):
        return ""
    try:
        out = subprocess.run([ts, "whois", "--json", ip], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=3, **config.OWN_CONSOLE)
        name = str(json.loads(out.stdout)["Node"].get("ComputedName", "")) if out.returncode == 0 else ""
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        name = ""
    if len(_WHOIS) >= 256:
        cutoff = time.time() - 3600
        for k in [k for k, (_, t) in _WHOIS.items() if t < cutoff]:
            _WHOIS.pop(k, None)
        while len(_WHOIS) >= 256:
            _WHOIS.pop(next(iter(_WHOIS)))
    _WHOIS[ip] = (name, time.time())
    return name


async def alocal_name(request: web.Request) -> str:
    if not is_local(request):
        return ""
    xff = request.headers.get("X-Forwarded-For")
    name = await asyncio.to_thread(tailnet_device, xff.split(",")[-1].strip()) if xff else ""
    return name if name and name.lower() != config.HOST_NAME.lower() else "this PC"


async def asender(request: web.Request, via: Any = None) -> str:
    dev = request.get("device", {}).get("name") or await alocal_name(request)
    if not dev and auth.is_host(request.headers.get("Authorization")):
        dev = request.headers.get("X-Deck-Device", "")
    return ", ".join(x for x in (str(dev)[:40], str(via or "")[:20]) if x)


def from_internal_host(request: web.Request) -> bool:
    return auth.is_host(request.headers.get("Authorization")) and not request.headers.get("X-Deck-Proxy")


def require_host_admin(request: web.Request) -> web.Response | None:
    if config.TEMP:
        return web.json_response({"error": "Temporary hosts cannot manage permanent Deck hosts"}, status=403)
    if request.headers.get("X-Deck-Proxy"):
        return web.json_response({"error": "Host management cannot be proxied"}, status=403)
    if is_local(request) or from_internal_host(request):
        return None
    dev = store.as_dict(request.get("device"))
    if auth.enforced() and dev and not dev.get("pending"):
        return None
    return web.json_response({"error": "Host management requires local access or a paired device"}, status=403)
