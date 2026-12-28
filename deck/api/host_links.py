"""Routes that check, connect and disconnect permanent hosts."""
import asyncio
import base64
import hmac
import re
import secrets
import shlex
from typing import Any
from urllib.parse import quote, urlsplit

import aiohttp
from aiohttp import web
from aiohttp.abc import ResolveResult

from ..core import auth, config, store
from ..hosts import host_list, linked_hosts, links, temp_hosts
from . import bad_request, host_proof, identity, read_json_obj, site_peers

_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
_AUTH_MISMATCH_MSG = (
    "Host answered, but its host-key does not match this Deck. "
    "Copy the join command onto that host first, then test again."
)


def _opt_str(body: dict[str, Any], key: str) -> str:
    val = body.get(key)
    if val is None:
        return ""
    if not isinstance(val, str):
        raise ValueError(f"{key} must be a string")
    return val


async def _do_verify_post(
    session: aiohttp.ClientSession, base_url: str, payload: dict[str, str], expected: str,
) -> str:
    try:
        async with session.post(
            f"{base_url.rstrip('/')}/api/site/verify",
            json=payload,
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=5, sock_connect=3),
        ) as r:
            if r.status == 200:
                proof = store.as_dict(await r.json(content_type=None)).get("proof")
                return "ok" if isinstance(proof, str) and hmac.compare_digest(proof, expected) else "auth_mismatch"
            if r.status in (401, 403):
                return "auth_mismatch"
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
        pass
    return "unreachable"


async def _probe_verify(
    http: aiohttp.ClientSession, base_url: str, key: str, *,
    channel: str, binding: str, resolved: list[ResolveResult] | None = None,
) -> str:
    nonce = secrets.token_hex(24)
    payload = {
        "nonce": nonce,
        "channel": channel,
        "client_proof": host_proof.client_proof(key, nonce, binding),
    }
    expected = host_proof.server_proof(key, nonce, binding)
    if resolved is not None:
        conn = aiohttp.TCPConnector(resolver=linked_hosts.PinnedResolver(resolved))
        async with aiohttp.ClientSession(connector=conn, cookie_jar=aiohttp.DummyCookieJar()) as pinned:
            return await _do_verify_post(pinned, base_url, payload, expected)
    return await _do_verify_post(http, base_url, payload, expected)


def _validate_test_request(body: dict[str, Any]) -> tuple[str, str, str]:
    name = _opt_str(body, "name").strip().lower()
    url = linked_hosts.normalize_url(_opt_str(body, "url"))
    if linked_hosts.is_blocked_metadata_url(url):
        raise ValueError("Metadata and internal addresses are not allowed")
    iroh = _opt_str(body, "iroh").strip().lower()
    if iroh and not re.fullmatch(r"[0-9a-f]{64}", iroh):
        raise ValueError("iroh key must be 64 lowercase hexadecimal characters")
    if not url and not iroh:
        raise ValueError("Provide an https:// host URL or a 64-character iroh key")
    return name, url, iroh


async def _probe_via_iroh(http: aiohttp.ClientSession, iroh: str, key: str) -> str:
    try:
        async with links.ephemeral_forward(iroh, wait=6.0) as fwd:
            if not fwd:
                return "unreachable"
            return await _probe_verify(http, fwd, key, channel="iroh", binding=f"iroh:{iroh}")
    except (OSError, RuntimeError):
        return "unreachable"


def _probe_failure(name: str, results: dict[str, str]) -> dict[str, Any]:
    failed = [(k, v) for k, v in results.items() if v != "ok"]
    label = " and ".join(k for k, _ in failed)
    code = "auth_mismatch" if any(v == "auth_mismatch" for _, v in failed) else "unreachable"
    msg = _AUTH_MISMATCH_MSG if code == "auth_mismatch" else (
        f"Could not verify {label} for {name or 'that host'}. Check that Deck is running there with the same host-key."
    )
    return {"ok": False, "code": code, "error": msg, "failed": [k for k, _ in failed]}


async def _probe_targets(
    http: aiohttp.ClientSession, name: str, url: str, iroh: str,
) -> dict[str, Any]:
    key = await asyncio.to_thread(auth.host_key)
    if not key:
        return {"ok": False, "code": "no_key", "error": "No host-key configured on this Deck"}
    results: dict[str, str] = {}
    if iroh:
        results["iroh"] = await _probe_via_iroh(http, iroh, key)
    if url:
        try:
            resolved = await linked_hosts.resolve_and_check_url(url)
        except OSError:
            results["url"] = "unreachable"
        else:
            binding = host_proof.canonical_url_binding(urlsplit(url).netloc)
            results["url"] = await _probe_verify(http, url, key, channel="url", binding=binding, resolved=resolved)
    if results and all(v == "ok" for v in results.values()):
        via = "iroh" if "iroh" in results else "url"
        return {"ok": True, "via": via, "name": name}
    return _probe_failure(name, results)


async def test_host_connection(request: web.Request) -> web.Response:
    if denied := identity.require_host_admin(request):
        return denied
    body = await read_json_obj(request)
    try:
        name, url, iroh = _validate_test_request(body)
        return web.json_response(await _probe_targets(request.app["peer_http"], name, url, iroh))
    except ValueError as e:
        return bad_request(e)


def _linked_host_context() -> tuple[set[str], dict[str, dict[str, Any]], str, set[str]]:
    fixed = {k.lower() for k in host_list.inventory_file_hosts()} | {k.lower() for k in temp_hosts.live()}
    existing = host_list.inventory()
    self_iroh = links.iroh_id()
    self_urls: set[str] = set()
    cur = existing.get(config.HOST_NAME) or {}
    if isinstance(raw_url := cur.get("deck_url"), str) and raw_url:
        self_urls.add(raw_url)
    return fixed, existing, self_iroh, self_urls


async def add_linked_host(request: web.Request) -> web.Response:
    if denied := identity.require_host_admin(request):
        return denied
    body = await read_json_obj(request)
    try:
        name, url, iroh = _opt_str(body, "name"), _opt_str(body, "url"), _opt_str(body, "iroh")
        aka, led = _opt_str(body, "aka"), _opt_str(body, "led")
        fixed, existing, self_iroh, self_urls = await asyncio.to_thread(_linked_host_context)
        clean_name, row = linked_hosts.validate_entry(
            name, url=url, iroh=iroh, aka=aka, led=led, fixed_names=fixed,
            existing_hosts=existing, self_iroh=self_iroh, self_urls=self_urls,
        )
        probe = await _probe_targets(request.app["peer_http"], clean_name, str(row["deck_url"]), str(row.get("iroh") or ""))
    except ValueError as e:
        return bad_request(e)
    if not probe.get("ok"):
        return web.json_response(probe, status=400)
    try:
        saved = await asyncio.to_thread(
            linked_hosts.add,
            clean_name, url=url, iroh=iroh, aka=aka, led=led, fixed_names=fixed,
            existing_hosts=existing, self_iroh=self_iroh, self_urls=self_urls,
        )
    except ValueError as e:
        return bad_request(e)
    peers = await asyncio.to_thread(host_list.peers)
    peer = next((p for p in peers if p["name"] == saved["name"] and p.get("url")), None)
    if peer is not None and "peer_http" in request.app:
        task = asyncio.get_running_loop().create_task(site_peers.refresh_peer(request.app, peer))
        if (bg := request.app.get("bg_tasks")) is not None:
            bg.add(task)
            task.add_done_callback(bg.discard)
    return web.json_response({"ok": True, "host": saved, "via": probe.get("via")})


async def remove_linked_host(request: web.Request) -> web.Response:
    if denied := identity.require_host_admin(request):
        return denied
    name = request.match_info["name"].strip().lower()
    fixed_lower = {k.lower() for k in await asyncio.to_thread(host_list.inventory_file_hosts)}
    if name in fixed_lower:
        return bad_request("This host is configured in inventory.toml; edit inventory.toml to remove it")
    res = await asyncio.to_thread(linked_hosts.remove, name)
    if not res["removed"]:
        return web.json_response({"error": f"Linked host not found: {name}"}, status=404)
    return web.json_response(res)


def _join_commands(key: str) -> dict[str, str]:
    q_key = shlex.quote(key)
    b64_key = base64.b64encode((key + "\n").encode("utf-8")).decode("ascii")
    unix_cmd = (
        f"(umask 077 && mkdir -p ~/.config/deck && t=$(mktemp ~/.config/deck/.host-key.XXXXXX) "
        f"&& printf '%s\\n' {q_key} > \"$t\" && chmod 600 \"$t\" && mv -f \"$t\" ~/.config/deck/host-key) "
        "&& (([ \"$(uname -s)\" = Darwin ] && launchctl kickstart -k \"gui/$(id -u)/dev.deck.server\") "
        "|| (command -v systemctl >/dev/null && systemctl --user restart deck) || true) "
        '&& h=$(hostname -s | tr "[:upper:]" "[:lower:]") '
        "&& k=$(cat ~/.config/deck/iroh.id 2>/dev/null || true) "
        '&& echo "deck-host://?name=$h${k:+&iroh=$k}"'
    )
    win_cmd = (
        "$ErrorActionPreference='Stop'; "
        "$d=Join-Path $env:USERPROFILE '.config\\deck'; "
        "New-Item -ItemType Directory -Force $d | Out-Null; "
        "$p=Join-Path $d 'host-key'; "
        "$t=Join-Path $d ('.host-key.' + [guid]::NewGuid().ToString('N') + '.tmp'); "
        "$s='*' + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
        "try { "
        "[IO.File]::WriteAllBytes($t, [byte[]]@()); "
        '& "$env:SystemRoot\\System32\\icacls.exe" $t /inheritance:r /grant:r "${s}:(F)" | Out-Null; '
        "if($LASTEXITCODE -ne 0){throw 'icacls failed'}; "
        f"[IO.File]::WriteAllBytes($t, [Convert]::FromBase64String('{b64_key}')); "
        "Move-Item -Force $t $p "
        "} catch { Remove-Item -Force -ErrorAction SilentlyContinue $t; throw }; "
        "$k=(Get-Content (Join-Path $d 'iroh.id') -ErrorAction SilentlyContinue | Select-Object -First 1); "
        "$h=$env:COMPUTERNAME.ToLower(); "
        'if($k){"deck-host://?name=$h&iroh=$k"}else{"deck-host://?name=$h"}'
    )
    return {"unix": unix_cmd, "windows": win_cmd}


async def host_join_info(request: web.Request) -> web.Response:
    if config.TEMP or request.headers.get("X-Deck-Proxy") or identity.via_tunnel(request):
        return web.json_response(
            {"error": "Join info is unavailable on temporary, proxied, or tunneled connections"},
            status=403, headers=_NO_STORE,
        )
    body = await read_json_obj(request, optional=True)
    include_key = bool(body.get("include_key"))
    local = identity.is_local(request)
    if include_key and not local:
        return web.json_response(
            {"error": "Open Deck locally on this PC to copy the host-key join command"},
            status=403, headers=_NO_STORE,
        )
    me = config.HOST_NAME
    iroh = await asyncio.to_thread(links.iroh_id)
    hosts_list = (await asyncio.to_thread(host_list.hosts))["hosts"]
    url = str(next((h["url"] for h in hosts_list if h["current"]), "") or "")
    params = [f"name={quote(me, safe='')}"]
    if iroh:
        params.append(f"iroh={iroh}")
    if url:
        params.append(f"url={quote(url, safe='')}")
    connect_link = f"deck-host://?{'&'.join(params)}"
    key = await asyncio.to_thread(auth.host_key)
    commands = _join_commands(key) if (include_key and key) else {}
    return web.json_response(
        {"name": me, "iroh": iroh, "url": url, "connect_link": connect_link,
         "has_key": bool(key), "local_only": not local, "commands": commands},
        headers=_NO_STORE,
    )


def routes() -> list[web.AbstractRouteDef]:
    return [
        web.post("/api/hosts/test", test_host_connection),
        web.post("/api/hosts/join-info", host_join_info),
        web.post("/api/linked-hosts", add_linked_host),
        web.delete("/api/linked-hosts/{name}", remove_linked_host),
    ]
