"""Authenticated external Web view probe and sandboxed HTML proxy for framing-restricted pages."""
from __future__ import annotations

import asyncio
import html
import ipaddress
import json
import re
import socket
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp import web

MAX_REDIRECTS = 5
MAX_BODY_BYTES = 5 * 1024 * 1024
PROBE_TIMEOUT = aiohttp.ClientTimeout(total=10, sock_connect=5)
PROXY_TIMEOUT = aiohttp.ClientTimeout(total=15, sock_connect=5)
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".ts.net")
INLINE_MEDIA_TYPES = {
    "text/plain",
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "image/avif",
}
HTML_TYPES = {"text/html", "application/xhtml+xml"}
PROXY_SANDBOX_CSP = "sandbox allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox; frame-ancestors 'self'"
STATIC_SANDBOX_CSP = "sandbox; default-src 'none'; frame-ancestors 'self'"

_HEAD_RE = re.compile(rb"<head\b[^>]*>", re.I)
_BASE_RE = re.compile(rb"<base\b[^>]*>", re.I)
_BASE_HREF_RE = re.compile(rb"""href\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I)
_META_POLICY_RE = re.compile(
    rb"<meta\b[^>]*\bhttp-equiv\s*=\s*(?:[\"']?(?:content-security-policy|x-frame-options)[\"']?)\b[^>]*>",
    re.I,
)


def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    eff = getattr(ip, "ipv4_mapped", None) or ip
    return bool(
        eff.is_global
        and not (
            eff.is_private
            or eff.is_loopback
            or eff.is_link_local
            or eff.is_multicast
            or eff.is_reserved
            or eff.is_unspecified
        )
    )


def _is_blocked_hostname(hostname: str) -> bool:
    low = hostname.rstrip(".").lower()
    if not low or low == "localhost":
        return True
    return any(low.endswith(sfx) for sfx in BLOCKED_HOST_SUFFIXES)


class _PinnedResolver(aiohttp.abc.AbstractResolver):
    """Pins aiohttp connections strictly to pre-validated public IPs (prevents DNS rebinding)."""

    def __init__(self, entries: list[dict]):
        self._entries = entries

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_UNSPEC
    ) -> list[dict]:
        hl = host.lower()
        hits = [
            {**e, "port": port or e["port"]}
            for e in self._entries
            if e["hostname"].lower() == hl and family in (socket.AF_UNSPEC, 0, e["family"])
        ]
        if not hits:
            hits = [{**e, "port": port or e["port"]} for e in self._entries if e["hostname"].lower() == hl]
        if not hits:
            raise OSError(f"host resolution mismatch for {host}")
        return hits

    async def close(self) -> None:
        return None


async def _validate_external_url(raw_url: str) -> tuple[str, list[dict]]:
    """Validate an external http(s) URL against SSRF rules and resolve public IP addresses."""
    url = str(raw_url or "").strip()
    if not url:
        raise ValueError("url is required")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as e:
        raise ValueError(f"invalid url: {e}") from None
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("only http and https URLs are supported")
    if parsed.username or parsed.password:
        raise ValueError("URLs with embedded credentials are not supported")
    hostname = parsed.hostname or ""
    if _is_blocked_hostname(hostname):
        raise ValueError("local and tailnet addresses load directly without proxy")
    target_port = port or (443 if scheme == "https" else 80)

    resolved: list[dict] = []
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None
    if ip is not None:
        if not _is_public_ip(ip):
            raise ValueError("private or local IP addresses cannot be proxied")
        fam = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        resolved.append({
            "hostname": hostname,
            "host": str(ip),
            "port": target_port,
            "family": fam,
            "proto": socket.IPPROTO_TCP,
            "flags": socket.AI_NUMERICHOST,
        })
    else:
        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(hostname, target_port, type=socket.SOCK_STREAM)
        except OSError as e:
            raise ValueError(f"could not resolve host {hostname}: {e}") from None
        if not infos:
            raise ValueError(f"could not resolve host {hostname}")
        seen: set[tuple[int, str]] = set()
        for fam, _, proto, _, addr in infos:
            ip_str = addr[0].split("%", 1)[0]
            try:
                parsed_ip = ipaddress.ip_address(ip_str)
            except ValueError:
                raise ValueError(f"invalid resolved address for {hostname}") from None
            if not _is_public_ip(parsed_ip):
                raise ValueError("private or local IP addresses cannot be proxied")
            key = (fam, ip_str)
            if key in seen:
                continue
            seen.add(key)
            resolved.append({
                "hostname": hostname,
                "host": ip_str,
                "port": target_port,
                "family": fam,
                "proto": proto or socket.IPPROTO_TCP,
                "flags": socket.AI_NUMERICHOST,
            })
        if not resolved:
            raise ValueError(f"could not resolve host {hostname}")
    return url, resolved


def framing_blocked(headers) -> tuple[bool, str]:
    """Return (blocked, reason) when X-Frame-Options or CSP frame-ancestors prevents foreign framing."""
    xfo_vals = headers.getall("X-Frame-Options", []) if hasattr(headers, "getall") else (
        [headers["X-Frame-Options"]] if "X-Frame-Options" in headers else []
    )
    for raw in xfo_vals:
        val = str(raw).strip().lower()
        if not val:
            continue
        if val in ("deny", "sameorigin") or val.startswith("allow-from") or val:
            return True, "x-frame-options"

    csp_vals = headers.getall("Content-Security-Policy", []) if hasattr(headers, "getall") else (
        [headers["Content-Security-Policy"]] if "Content-Security-Policy" in headers else []
    )
    for csp in csp_vals:
        for directive in str(csp).split(";"):
            parts = directive.strip().split()
            if parts and parts[0].lower() == "frame-ancestors":
                sources = [s.lower() for s in parts[1:]]
                if not sources or "*" not in sources:
                    return True, "csp-frame-ancestors"
    return False, ""


async def _fetch_hop(method: str, url: str, entries: list[dict], timeout: aiohttp.ClientTimeout,
                     *, read_body: bool) -> tuple[int, dict | object, str, bytes]:
    connector = aiohttp.TCPConnector(resolver=_PinnedResolver(entries))
    req_headers = {
        "User-Agent": BROWSER_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    async with (
        aiohttp.ClientSession(connector=connector, cookie_jar=aiohttp.DummyCookieJar()) as client,
        client.request(method, url, headers=req_headers, allow_redirects=False, timeout=timeout) as r,
    ):
            loc = r.headers.get("Location", "") if r.status in (301, 302, 303, 307, 308) else ""
            if loc or not read_body:
                return r.status, r.headers, loc, b""
            buf = bytearray()
            async for chunk in r.content.iter_chunked(65536):
                buf.extend(chunk)
                if len(buf) > MAX_BODY_BYTES:
                    raise ValueError("page exceeds 5 MB Web view proxy limit")
            return r.status, r.headers, loc, bytes(buf)


async def _fetch_validated(raw_url: str, method: str, timeout: aiohttp.ClientTimeout, *, read_body: bool):
    cur_url, entries = await _validate_external_url(raw_url)
    for _ in range(MAX_REDIRECTS + 1):
        status, headers, loc, body = await _fetch_hop(method, cur_url, entries, timeout, read_body=read_body)
        if loc:
            nxt = urljoin(cur_url, loc)
            cur_url, entries = await _validate_external_url(nxt)
            continue
        return cur_url, status, headers, body
    raise ValueError("too many redirects")


def _nav_script_bytes(base_url: str) -> bytes:
    safe_base = html.escape(base_url, quote=True)
    # Minimal capture-phase link/form bridge posting only http(s) URLs to Deck; runs inside opaque sandbox.
    js = (
        "(function(){var BASE=" + json.dumps(base_url).replace("</", "<\\/") + ";"
        'function emit(u){if(!u)return;try{var p=new URL(u,document.baseURI);'
        'if(p.protocol==="http:"||p.protocol==="https:")window.parent.postMessage({type:"deck-web-nav",url:p.href},"*");}'
        'catch(_e){}}'
        'document.addEventListener("click",function(e){'
        'if(e.defaultPrevented||e.button!==0||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;'
        'var a=e.target&&e.target.closest?e.target.closest("a[href]"):null;'
        'if(!a||a.hasAttribute("download"))return;'
        'var tgt=(a.getAttribute("target")||"").toLowerCase();'
        'if(tgt==="_blank")return;'
        'var raw=(a.getAttribute("href")||"").trim();'
        'if(!raw||raw.charAt(0)==="#"){if(raw.length>1){var el=document.getElementById(raw.slice(1));'
        'if(el){e.preventDefault();el.scrollIntoView();}}return;}'
        'if(/^javascript:/i.test(raw))return;'
        'try{var u=new URL(a.href,BASE);if(u.protocol==="http:"||u.protocol==="https:"){e.preventDefault();emit(u.href);}}'
        'catch(_e){}},true);'
        'document.addEventListener("submit",function(e){'
        'var f=e.target;if(!f||f.tagName!=="FORM")return;'
        'var m=(f.getAttribute("method")||"get").trim().toLowerCase();'
        'var tgt=(f.getAttribute("target")||"").toLowerCase();'
        'if(m!=="get"||tgt==="_blank")return;'
        'try{var act=f.getAttribute("action")||BASE;'
        'var u=new URL(act,document.baseURI);'
        'var q=new URLSearchParams(new FormData(f)).toString();'
        'if(q){u.search=(u.search?u.search+"&":"")+q;}'
        'if(u.protocol==="http:"||u.protocol==="https:"){e.preventDefault();emit(u.href);}}'
        'catch(_e){}},true);})();'
    )
    return (
        f'<base href="{safe_base}">'
        f'<script>{js}</script>'
    ).encode()


def rewrite_proxy_html(body: bytes, final_url: str) -> bytes:
    """Strip page-level framing/CSP meta tags and inject resolved <base> + link-navigation bridge."""
    cleaned = _META_POLICY_RE.sub(b"", body)
    # Preserve any existing <base href> resolved against final_url before replacing it.
    base_url = final_url
    bm = _BASE_RE.search(cleaned)
    if bm:
        hm = _BASE_HREF_RE.search(bm.group(0))
        if hm:
            raw_href = (hm.group(1) or hm.group(2) or hm.group(3) or b"").decode("utf-8", "replace").strip()
            if raw_href:
                base_url = urljoin(final_url, raw_href)
        cleaned = _BASE_RE.sub(b"", cleaned)
    inject = _nav_script_bytes(base_url)
    hm = _HEAD_RE.search(cleaned)
    if hm:
        idx = hm.end()
        return cleaned[:idx] + inject + cleaned[idx:]
    return inject + cleaned


def _proxy_error_html(title: str, detail: str, url: str = "") -> web.Response:
    esc_url = html.escape(url, quote=True) if url else ""
    link = (
        f'<p><a href="{esc_url}" target="_blank" rel="noopener noreferrer">Open in browser tab ↗</a></p>'
        if esc_url else ""
    )
    doc = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<style>body{font-family:system-ui,sans-serif;padding:24px;color:#222;background:#fafafa;line-height:1.5}"
        "a{color:#0969da}</style></head><body>"
        f"<h3>{html.escape(title)}</h3><p>{html.escape(detail)}</p>{link}</body></html>"
    )
    return web.Response(
        text=doc,
        content_type="text/html",
        charset="utf-8",
        headers={
            "X-Frame-Options": "SAMEORIGIN",
            "Content-Security-Policy": (
                "sandbox allow-popups allow-popups-to-escape-sandbox; "
                "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'self'"
            ),
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
        },
    )


async def web_probe(request):
    raw_url = request.query.get("url", "")
    try:
        final_url, status, headers, _ = await _fetch_validated(raw_url, "HEAD", PROBE_TIMEOUT, read_body=False)
        if status in (400, 403, 405, 501):
            final_url, status, headers, _ = await _fetch_validated(final_url, "GET", PROBE_TIMEOUT, read_body=False)
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    except (TimeoutError, aiohttp.ClientError, OSError) as e:
        return web.json_response({"url": raw_url, "frameable": False, "reason": "fetch-error", "error": str(e)})
    blocked, reason = framing_blocked(headers)
    ctype = str(headers.get("Content-Type", "")).split(";", 1)[0].strip().lower()
    return web.json_response({
        "url": final_url,
        "status": status,
        "content_type": ctype,
        "frameable": not blocked,
        "reason": reason,
    })


async def web_proxy(request):
    raw_url = request.query.get("url", "")
    try:
        final_url, status, headers, body = await _fetch_validated(raw_url, "GET", PROXY_TIMEOUT, read_body=True)
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    except (TimeoutError, aiohttp.ClientError, OSError) as e:
        return _proxy_error_html("Could not load page", str(e), raw_url)

    raw_ct = str(headers.get("Content-Type", ""))
    ctype = raw_ct.split(";", 1)[0].strip().lower()
    if ctype in HTML_TYPES or (not ctype and body.lstrip()[:15].lower().startswith((b"<!doctype", b"<html"))):
        charset = "utf-8"
        if "charset=" in raw_ct.lower():
            m = re.search(r"charset=([^\s;]+)", raw_ct, re.I)
            if m:
                charset = m.group(1).strip("\"'")
        # Normalize non-UTF-8 pages to UTF-8 so injected script/base bytes stay valid UTF-8.
        if charset.lower().replace("_", "-") not in ("utf-8", "utf8"):
            try:
                body = body.decode(charset, errors="replace").encode("utf-8")
                charset = "utf-8"
            except LookupError:
                charset = "utf-8"
        rewritten = rewrite_proxy_html(body, final_url)
        return web.Response(
            body=rewritten,
            status=status,
            content_type="text/html",
            charset=charset,
            headers={
                "X-Frame-Options": "SAMEORIGIN",
                "Content-Security-Policy": PROXY_SANDBOX_CSP,
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-store",
            },
        )
    if ctype in INLINE_MEDIA_TYPES:
        return web.Response(
            body=body,
            status=status,
            content_type=ctype,
            headers={
                "X-Frame-Options": "SAMEORIGIN",
                "Content-Security-Policy": STATIC_SANDBOX_CSP,
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-store",
            },
        )
    return _proxy_error_html("Cannot display this file type inline", f"Content type: {ctype or 'unknown'}", final_url)


def routes() -> list:
    return [
        web.get("/api/web/probe", web_probe),
        web.get("/api/web/proxy", web_proxy),
    ]
