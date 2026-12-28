"""One directory for local and peer mirrors. Only hosts probe their own sites."""
import asyncio
import html
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

import aiohttp
from aiohttp import web

from ..core import auth, config, store
from ..hosts import host_list

Row = dict[str, Any]


async def describe(client: aiohttp.ClientSession, port: int, name: str, mount: str,
                   target: str | dict[str, str] | None) -> Row:
    up = False
    title = ""
    if isinstance(target, dict):
        path = Path(target["dir"])
        up = await asyncio.to_thread(path.is_dir)
        title = path.name
    elif target:
        try:
            async with client.get(target, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=2)) as response:
                up = response.status < 400 or response.status in (401, 403)
                if up and not name and response.content_type == "text/html":
                    buf = bytearray()
                    async for chunk in response.content.iter_chunked(4096):
                        buf.extend(chunk)
                        if b"</title>" in buf.lower() or len(buf) >= 32768:
                            break
                    match = re.search(r"<title[^>]*>(.*?)</title>", buf.decode(errors="replace"), re.I | re.S)
                    if match:
                        title = " ".join(html.unescape(match[1]).split())[:100]
        except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
            up = False
    return {"port": port, "mount": mount, "name": name or title or mount.strip("/") or f"Port {port}", "up": up}


async def _remote(client: aiohttp.ClientSession, peer: Row) -> list[Row] | None:
    if peer.get("via") != "iroh" or not peer.get("url"):
        return None
    try:
        async with client.get(host_list.peer_url(peer, "/api/mirror/sites?directory=1"),
                              headers=auth.host_headers(), allow_redirects=False,
                              timeout=aiohttp.ClientTimeout(total=4)) as response:
            if response.status != 200:
                return None
            doc = store.as_dict(await response.json())
            if not isinstance(doc.get("entries"), list):
                return None
            return [store.as_dict(item) for item in doc["entries"]]
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
        return None


def _link(row: Row, prefix: str, host: str) -> tuple[str, str] | None:
    port = row.get("port")
    mount = str(row.get("mount", "/"))
    if not isinstance(port, int) or not 1 <= port <= 65535 or not mount.startswith("/"):
        return None
    if any(part in (".", "..") for part in mount.split("/")) or "\\" in mount:
        return None
    label = str(row.get("name") or f"Port {port}")
    href = html.escape(f"{prefix}/mirror/{port}{quote(mount, safe='/')}")
    text = f"<strong>{html.escape(label)}</strong><small>{html.escape(host)}</small>"
    tag = f'<a href="{href}">{text}</a>' if row.get("up") else f"<div>{text}</div>"
    return label.casefold(), f"<li>{tag}</li>"


async def render(app: web.Application, describe_local: Callable[[web.Application], Awaitable[list[Row]]],
                 *, local: bool) -> web.Response:
    peers = await asyncio.to_thread(host_list.peers)
    groups = await asyncio.gather(describe_local(app), *(_remote(app["peer_http"], peer) for peer in peers))
    deck = f"http://127.0.0.1:{config.PORT}" if local else ""
    own = f"http://127.0.0.1:{app['self_mirror_port']}" if local and app.get("self_mirror_port") else ""
    sources = [(config.HOST_NAME, own), *((str(p["name"]), f"{deck}/peer/{quote(str(p['name']), safe='')}") for p in peers)]
    live: list[tuple[str, str]] = []
    down: list[tuple[str, str]] = []
    missing: list[str] = []
    for (host, prefix), rows in zip(sources, groups, strict=True):
        if rows is None:
            missing.append(html.escape(host))
            continue
        for row in rows:
            if item := _link(row, prefix, host):
                (live if row.get("up") else down).append(item)
    items = "".join(tag for _, tag in sorted(live)) or "<li>No sites are online.</li>"
    offline = "".join(tag for _, tag in sorted(down))
    note = f"<p>Could not reach {', '.join(missing)}.</p>" if missing else ""
    more = f"<details><summary>Unavailable ({len(down)})</summary><ul>{offline}</ul></details>" if down else ""
    return web.Response(content_type="text/html", headers={
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
    }, text=f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Sites · Deck</title>
<style>{_CSS}</style><main><header><span>DECK</span><a href="{deck}/">Open Deck ↗</a></header>
<h1>Sites</h1><ul>{items}</ul>{more}{note}</main></html>""")


_CSS = """
:root{color-scheme:light dark;--ink:#162923;--line:#ced9d3;--accent:#00654f;--muted:#566b63;--paper:#f7f9f6}
@media(prefers-color-scheme:dark){:root{--ink:#edf7f1;--line:#30413b;--accent:#76dfb8;--muted:#a7bdb4;--paper:#12201b}}
body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.45 system-ui,sans-serif}
main{max-width:44rem;margin:0 auto;padding:clamp(20px,6vw,64px) 6vw}
header,li a,li div{display:flex;align-items:center;gap:1rem}header{justify-content:space-between;font-size:.9rem}
span{font-weight:800;letter-spacing:.17em}h1{font-size:clamp(2.5rem,7vw,4rem);letter-spacing:-.055em;margin:.7em 0 .4em}
ul{margin:0;padding:0;list-style:none;border-top:1px solid var(--line)}
li{border-bottom:1px solid var(--line)}li a,li div{padding:1.15rem .2rem;color:inherit}
strong{flex:1;font-weight:570;overflow-wrap:anywhere}a{color:var(--accent);text-decoration:none}
li a:after{content:'↗';color:var(--accent)}a:hover strong,header a:hover{text-decoration:underline}
small,details,p{color:var(--muted)}summary{padding:1.5rem 0;cursor:pointer}details,p{font-size:.9rem}
@media(max-width:520px){li a,li div{display:grid;grid-template-columns:1fr auto;gap:.25rem}
small{grid-row:2}li a:after{grid-row:1/3;grid-column:2}}
"""
