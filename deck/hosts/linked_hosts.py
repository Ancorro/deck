"""Permanent hosts connected from the Hosts dialog, synced across the Deck site."""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import threading
from typing import Any, cast
from urllib.parse import urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult
from aiohttp.resolver import ThreadedResolver

from ..core import changes, config, store

FILE = "linked-hosts.json"
MAX_HOSTS = 32
_NAME = re.compile(r"[a-z0-9]([a-z0-9._-]{0,62}[a-z0-9])?")
_KEY = re.compile(r"[0-9a-f]{64}")
_HEX = re.compile(r"#[0-9a-f]{6}")
_BARE_HOST = re.compile(r"(\[[0-9a-fA-F:]+\]|[A-Za-z0-9.-]+)(:\d+)?")
_IPV4_LABEL = re.compile(r"(?:0[xX][0-9a-fA-F]+|\d+)")
_BLOCKED_HOSTS = frozenset({
    "localhost", "metadata", "metadata.google.internal", "metadata.goog", "instance-data",
})
_TAILSCALE_V4 = ipaddress.ip_network("100.64.0.0/10")
_TAILSCALE_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL_96 = ipaddress.ip_network("64:ff9b:1::/96")
_ALIYUN_META = ipaddress.ip_address("100.100.100.200")
_METADATA_IPS = frozenset({
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("169.254.170.2"),
    _ALIYUN_META,
    ipaddress.ip_address("fd00:ec2::254"),
})
_lock = threading.Lock()
_CACHE: store.FileCache[dict[str, Any]] = store.FileCache()


def _has_bad_url_chars(url: str) -> bool:
    return any(ord(c) < 0x20 or ord(c) == 0x7F or c.isspace() for c in url) or "\\" in url or ";" in url


def _validate_ipv4_canonical(host: str) -> None:
    if ":" in host:
        return
    labels = host.rstrip(".").split(".")
    if labels and all(_IPV4_LABEL.fullmatch(lb) for lb in labels):
        try:
            canon = str(ipaddress.IPv4Address(host))
        except ValueError as e:
            raise ValueError("Use a standard dotted IPv4 address or hostname") from e
        if canon != host:
            raise ValueError("Use a standard dotted IPv4 address or hostname")


def _parse_port(parts: Any) -> int | None:
    try:
        port = parts.port
    except ValueError as e:
        raise ValueError("Invalid port") from e
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Invalid port")
    return port


def normalize_url(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError("URL must be a string")
    url = raw.strip().rstrip("/")
    if not url:
        return ""
    if _has_bad_url_chars(url):
        raise ValueError("URL contains invalid characters")
    if "://" not in url:
        if not _BARE_HOST.fullmatch(url):
            raise ValueError("Host URL must use https:// (or connect with an iroh key)")
        url = f"https://{url}"
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("Host URL must use https:// (or connect with an iroh key)")
    if "@" in parts.netloc or parts.query or parts.fragment or parts.path not in ("", "/"):
        raise ValueError("URL must be an origin without credentials, path, query, or fragment")
    port = _parse_port(parts)
    host = parts.hostname.lower().rstrip(".")
    _validate_ipv4_canonical(host)
    shown_host = f"[{host}]" if ":" in host else host
    return f"https://{shown_host}{f':{port}' if port and port != 443 else ''}"


def _iter_unwrapped_ips(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    out: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            out.append(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            out.append(ip.sixtofour)
        if ip.teredo is not None:
            out.extend(ip.teredo)
        if ip in _NAT64_WELL_KNOWN or ip in _NAT64_LOCAL_96:
            out.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return out


def _single_ip_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if ip == _ALIYUN_META:
        return True
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in _TAILSCALE_V4:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip in _TAILSCALE_V6:
        return False
    return not ip.is_global


def is_blocked_ip(raw_ip: str) -> bool:
    clean = raw_ip.strip().split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(clean)
    except ValueError:
        return True
    return any(_single_ip_blocked(cand) for cand in _iter_unwrapped_ips(ip))


def is_metadata_ip(raw_ip: str) -> bool:
    clean = raw_ip.strip().split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(clean)
    except ValueError:
        return True
    return any(cand in _METADATA_IPS for cand in _iter_unwrapped_ips(ip))


def is_blocked_metadata_url(url: str) -> bool:
    if not url:
        return False
    host = (urlsplit(url).hostname or "").strip().lower().rstrip(".")
    if not host or host in _BLOCKED_HOSTS or host.endswith((".localhost", ".internal")):
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return is_blocked_ip(host)


class PinnedResolver(AbstractResolver):
    def __init__(self, entries: list[ResolveResult]) -> None:
        self._entries = entries

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_UNSPEC,
    ) -> list[ResolveResult]:
        hl = host.lower().rstrip(".")
        named = [e for e in self._entries if e["hostname"].lower().rstrip(".") == hl]
        if not named:
            raise OSError(f"host resolution mismatch for {host}")
        hits = [e for e in named if family in (socket.AF_UNSPEC, e["family"])] or named
        return [cast(ResolveResult, {**e, "port": port or e["port"]}) for e in hits]

    async def close(self) -> None:
        return None


class SafePeerResolver(ThreadedResolver):
    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_UNSPEC,
    ) -> list[ResolveResult]:
        hl = host.strip().lower().rstrip(".")
        entries = await super().resolve(host, port, family)
        if hl in ("127.0.0.1", "::1", "localhost"):
            return entries
        linked_names = {
            (urlsplit(str(h["deck_url"])).hostname or "").strip().lower().rstrip(".")
            for h in all_hosts().values() if h.get("deck_url")
        }
        for e in entries:
            addr = str(e["host"])
            if is_metadata_ip(addr):
                raise OSError(f"blocked metadata address resolved for {host}")
            if hl in linked_names and is_blocked_ip(addr):
                raise OSError(f"blocked internal address resolved for linked host {host}")
        return entries


async def _deny_redirect(
    _session: aiohttp.ClientSession,
    _ctx: Any,
    params: aiohttp.TraceRequestRedirectParams,
) -> None:
    params.response.close()
    raise aiohttp.ClientError(f"blocked peer redirect ({params.response.status})")


def no_redirect_trace() -> aiohttp.TraceConfig:
    tc = aiohttp.TraceConfig()
    tc.on_request_redirect.append(_deny_redirect)
    return tc


async def resolve_and_check_url(url: str) -> list[ResolveResult]:
    if not url:
        return []
    if is_blocked_metadata_url(url):
        raise ValueError("Metadata and internal addresses are not allowed")
    parts = urlsplit(url)
    host = (parts.hostname or "").strip().lower().rstrip(".")
    port = parts.port or 443
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not infos:
        raise OSError(f"could not resolve {host}")
    resolved: list[ResolveResult] = []
    seen: set[tuple[int, str]] = set()
    for fam, _, proto, _, addr in infos:
        ip_str = str(addr[0]).split("%", 1)[0]
        if is_blocked_ip(ip_str):
            raise ValueError("Host resolves to a blocked internal or metadata address")
        key = (fam, ip_str)
        if key not in seen:
            seen.add(key)
            resolved.append({
                "hostname": host, "host": ip_str, "port": port,
                "family": fam, "proto": proto or socket.IPPROTO_TCP, "flags": socket.AI_NUMERICHOST,
            })
    return resolved


def _clean_stored_url(raw: Any) -> str:
    if not isinstance(raw, str) or not raw:
        return ""
    try:
        norm = normalize_url(raw)
    except ValueError:
        return ""
    return "" if is_blocked_metadata_url(norm) else norm


def all_hosts() -> dict[str, dict[str, Any]]:
    """Inventory-shaped rows for UI-linked hosts."""
    out: dict[str, dict[str, Any]] = {}
    for name, raw in _CACHE.get(config.DATA / FILE, store.read_dict).items():
        if not isinstance(raw, dict) or not _NAME.fullmatch(name):
            continue
        row = cast(dict[str, Any], raw)
        url = _clean_stored_url(row.get("deck_url"))
        iroh_raw = row.get("iroh")
        iroh = iroh_raw.strip().lower() if isinstance(iroh_raw, str) else ""
        if not url and not _KEY.fullmatch(iroh):
            continue
        entry: dict[str, Any] = {"deck_url": url, "linked": True}
        if _KEY.fullmatch(iroh):
            entry["iroh"] = iroh
        if isinstance(aka := row.get("aka"), str) and (aka_clean := aka.strip()[:24]):
            entry["aka"] = aka_clean
        if isinstance(led := row.get("led"), str) and (led_clean := led.strip().lower()) and _HEX.fullmatch(led_clean):
            entry["led"] = led_clean
        out[name] = entry
    return out


def _save(rows: dict[str, dict[str, Any]]) -> None:
    payload: dict[str, dict[str, str]] = {}
    for name, r in rows.items():
        item: dict[str, str] = {}
        for k in ("deck_url", "iroh", "aka", "led"):
            if v := str(r.get(k) or ""):
                item[k] = v
        payload[name] = item
    store.write_json(config.DATA / FILE, payload)
    _CACHE.clear()
    changes.saved(FILE)


def _check_str(val: Any, field: str) -> str:
    if not isinstance(val, str):
        raise ValueError(f"{field} must be a string")
    return val


def _check_conflicts(
    clean_name: str,
    clean_url: str,
    clean_iroh: str,
    *,
    existing_hosts: dict[str, dict[str, Any]] | None,
    self_iroh: str,
    self_urls: set[str] | None,
) -> None:
    norm_self_urls = {_clean_stored_url(u) for u in (self_urls or set()) if u}
    if (clean_iroh and self_iroh and clean_iroh == self_iroh.strip().lower()) or (clean_url and clean_url in norm_self_urls):
        raise ValueError("Cannot connect this host to itself")
    for other, info in (existing_hosts or {}).items():
        if other.lower() == clean_name:
            continue
        other_url = _clean_stored_url(info.get("deck_url"))
        other_iroh = str(info.get("iroh") or "").strip().lower()
        if clean_url and other_url and clean_url == other_url:
            raise ValueError(f"URL is already configured for {other}")
        if clean_iroh and other_iroh and clean_iroh == other_iroh:
            raise ValueError(f"iroh key is already configured for {other}")


def validate_entry(
    name: Any,
    *,
    url: Any = "",
    iroh: Any = "",
    aka: Any = "",
    led: Any = "",
    fixed_names: set[str] | None = None,
    existing_hosts: dict[str, dict[str, Any]] | None = None,
    self_iroh: str = "",
    self_urls: set[str] | None = None,
) -> tuple[str, dict[str, Any]]:
    clean_name = _check_str(name, "name").strip().lower()
    if not _NAME.fullmatch(clean_name):
        raise ValueError("Host name must be lowercase letters, digits, dots, underscores, or hyphens")
    blocked = {n.lower() for n in (fixed_names or ())} | {config.HOST_NAME.lower()}
    if clean_name in blocked:
        raise ValueError(f"{clean_name} is already configured in inventory.toml, live, or is this host")
    clean_url = normalize_url(_check_str(url, "url"))
    if is_blocked_metadata_url(clean_url):
        raise ValueError("Metadata and internal addresses are not allowed")
    clean_iroh = _check_str(iroh, "iroh").strip().lower()
    if clean_iroh and not _KEY.fullmatch(clean_iroh):
        raise ValueError("iroh key must be 64 lowercase hexadecimal characters")
    if not clean_url and not clean_iroh:
        raise ValueError("Provide an https:// host URL or a 64-character iroh key")
    clean_led = _check_str(led, "led").strip().lower()
    if clean_led and not _HEX.fullmatch(clean_led):
        raise ValueError("Colour must look like #ff4f12")
    clean_aka = _check_str(aka, "aka").strip()[:24]
    _check_conflicts(
        clean_name, clean_url, clean_iroh,
        existing_hosts=existing_hosts, self_iroh=self_iroh, self_urls=self_urls,
    )
    row: dict[str, Any] = {
        "deck_url": clean_url,
        "linked": True,
        **{k: v for k, v in (("iroh", clean_iroh), ("aka", clean_aka), ("led", clean_led)) if v},
    }
    return clean_name, row


def add(
    name: Any,
    *,
    url: Any = "",
    iroh: Any = "",
    aka: Any = "",
    led: Any = "",
    fixed_names: set[str] | None = None,
    existing_hosts: dict[str, dict[str, Any]] | None = None,
    self_iroh: str = "",
    self_urls: set[str] | None = None,
) -> dict[str, Any]:
    with _lock:
        rows = all_hosts()
        merged_existing = {**rows, **(existing_hosts or {})}
        clean_name, row = validate_entry(
            name, url=url, iroh=iroh, aka=aka, led=led, fixed_names=fixed_names,
            existing_hosts=merged_existing, self_iroh=self_iroh, self_urls=self_urls,
        )
        if clean_name not in rows and len(rows) >= MAX_HOSTS:
            raise ValueError(f"At most {MAX_HOSTS} linked hosts")
        rows[clean_name] = row
        _save(rows)
    return {"name": clean_name, **row}


def remove(name: str) -> dict[str, Any]:
    clean_name = name.strip().lower()
    with _lock:
        rows = all_hosts()
        found = rows.pop(clean_name, None) is not None
        if found:
            _save(rows)
    return {"ok": True, "removed": found}


changes.on_synced(FILE, _CACHE.clear)
