"""Routes for agent logins and for copying them to the other hosts."""
import asyncio
from typing import Any, cast

import aiohttp
from aiohttp import web

from ..core import auth, config, store
from ..features import logins, sessions
from ..hosts import host_list, site
from . import bad_request, host_only, json_route, read_json_obj


async def get_logins(request: web.Request) -> web.Response:
    fresh = request.query.get("fresh") == "1"
    if request.query.get("here") == "1" or not auth.host_key():
        return web.json_response(await asyncio.to_thread(logins.status, fresh))

    async def ask(name: str) -> tuple[str, list[dict[str, Any]] | None]:
        h = site.host_of(name)
        if (h and h.get("current")) or (not h and name == config.HOST_NAME):
            return name, await asyncio.to_thread(logins.status, fresh)
        if not h or not h.get("url"):
            return name, None
        q = "?here=1&fresh=1" if fresh else "?here=1"
        try:
            async with request.app["peer_http"].get(
                host_list.peer_url(h, f"/api/logins{q}"), headers=auth.host_headers(),
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=12, sock_connect=3),
            ) as r:
                data = await r.json() if r.status == 200 else None
                return name, cast(list[dict[str, Any]], data) if isinstance(data, list) else None
        except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
            return name, None

    names = site.order() or [config.HOST_NAME]
    got = [(name, items) for name, items in await asyncio.gather(*map(ask, names)) if items]
    return web.json_response(logins.merge(got))


async def _push_login_payload(
    app: web.Application, tool: str = "", payload: dict[str, Any] | None = None,
) -> tuple[list[str], list[str]]:
    synced = [config.HOST_NAME]
    failed: list[str] = []
    if not auth.host_key():
        return synced, failed
    peers = await asyncio.to_thread(host_list.peers)
    body: dict[str, Any] = {"profiles": await asyncio.to_thread(logins.export_profiles_raw)}
    if tool and payload:
        body |= {"tool": tool, "payload": payload}

    async def one(h: dict[str, Any]) -> tuple[str, bool]:
        name = str(h["name"])
        try:
            async with app["peer_http"].post(
                host_list.peer_url(h, "/api/logins/apply"),
                json=body,
                headers=auth.host_headers(),
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=12, sock_connect=3),
            ) as r:
                return name, r.status == 200
        except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
            return name, False

    for name, ok in await asyncio.gather(*(one(h) for h in peers)):
        (synced if ok else failed).append(name)
    return synced, failed


async def _adopt_peer_login(app: web.Application, host_name: str, tool: str) -> dict[str, Any] | None:
    """Fetch a peer's login for one tool, apply and save it here, and return its payload."""
    h = site.host_of(host_name)
    if not h or h.get("current") or not h.get("url") or not auth.host_key():
        return None
    try:
        async with app["peer_http"].get(
            host_list.peer_url(h, f"/api/logins/{tool}/export"),
            headers=auth.host_headers(),
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=12, sock_connect=3),
        ) as r:
            if r.status != 200:
                return None
            data = store.as_dict(await r.json())
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
        return None
    if not isinstance(data.get("payload"), dict):
        return None
    payload = store.as_dict(data["payload"])
    await asyncio.to_thread(logins.apply_payload, tool, payload)
    await asyncio.to_thread(logins.save_profile_payload, tool, str(data.get("account") or ""), payload)
    return payload


async def export_login_payload(request: web.Request) -> web.Response:
    host_only(request)
    if config.TEMP:
        return web.json_response({"error": "a temporary host does not share its logins"}, status=404)
    tool = request.match_info["tool"]
    try:
        account, payload = await asyncio.to_thread(logins.capture_payload, tool)
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=404)
    return web.json_response({"ok": True, "host": config.HOST_NAME, "account": account, "payload": payload})


async def _synced_profile(
    app: web.Application, profile: dict[str, Any], tool: str = "", payload: dict[str, Any] | None = None,
) -> web.Response:
    synced, failed = await _push_login_payload(app, tool, payload)
    return web.json_response({"ok": True, "profile": profile, "synced_hosts": synced, "failed_hosts": failed})


async def start_login_flow(request: web.Request) -> web.Response:
    tool = request.match_info["tool"]
    body = await read_json_obj(request)
    switch = bool(body.get("switch")) or request.query.get("switch") == "1"
    app = request.app
    loop = asyncio.get_running_loop()

    def _on_done(flow: dict[str, Any], done_tool: str, payload: dict[str, Any]) -> None:
        fid = str(flow.get("id") or "")

        async def _push() -> None:
            synced, failed = await _push_login_payload(app, done_tool, payload)
            logins.set_flow_sync_result(fid, synced, failed)

        loop.call_soon_threadsafe(lambda: asyncio.create_task(_push()))

    try:
        return web.json_response(await asyncio.to_thread(logins.start_flow, tool, switch=switch, on_done=_on_done))
    except ValueError as e:
        return bad_request(e)


async def poll_login_flow(request: web.Request) -> web.Response:
    try:
        flow, payload = await asyncio.to_thread(logins.get_flow, request.match_info["id"])
    except KeyError as e:
        return web.json_response({"error": str(e)}, status=404)
    if payload:
        synced, failed = await _push_login_payload(request.app, flow["tool"], payload)
        logins.set_flow_sync_result(flow["id"], synced, failed)
        flow["synced_hosts"] = synced
        flow["failed_hosts"] = failed
    return web.json_response(flow)


async def input_login_flow(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    try:
        flow = await asyncio.to_thread(logins.send_flow_input, request.match_info["id"], str(body.get("text") or ""))
    except KeyError as e:
        return web.json_response({"error": str(e)}, status=404)
    except (ValueError, OSError) as e:
        return bad_request(e)
    return web.json_response(flow)


async def cancel_login_flow(request: web.Request) -> web.Response:
    await asyncio.to_thread(logins.cancel_flow, request.match_info["id"])
    return web.json_response({"ok": True})


async def login_with_token(request: web.Request) -> web.Response:
    tool = request.match_info["tool"]
    body = await read_json_obj(request)
    try:
        profile, payload = await asyncio.to_thread(
            logins.token_login, tool, str(body.get("token") or ""),
            str(body.get("label") or ""), str(body.get("provider") or ""),
        )
    except ValueError as e:
        return bad_request(e)
    return await _synced_profile(request.app, profile, tool, payload)


async def save_login_profile(request: web.Request) -> web.Response:
    tool = request.match_info["tool"]
    body = await read_json_obj(request)
    try:
        profile, _payload = await asyncio.to_thread(logins.save_current_profile, tool, str(body.get("label") or ""))
    except ValueError as e:
        return bad_request(e)
    return await _synced_profile(request.app, profile)


async def use_login_profile(request: web.Request) -> web.Response:
    tool, pid = request.match_info["tool"], request.match_info["id"]
    try:
        profile, payload = await asyncio.to_thread(logins.activate_profile, tool, pid)
    except ValueError as e:
        return bad_request(e)
    return await _synced_profile(request.app, profile, tool, payload)


async def delete_login_profile(request: web.Request) -> web.Response:
    await asyncio.to_thread(logins.delete_profile, request.match_info["tool"], request.match_info["id"])
    await _push_login_payload(request.app)
    return web.json_response({"ok": True})


async def sync_all_logins(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    only_tool = str(body.get("tool") or "").strip()
    source_host = str(body.get("source_host") or "").strip()
    targets = [only_tool] if only_tool else list(logins.TOOLS.keys())
    items: list[tuple[str, dict[str, Any]]] = []
    if source_host and source_host != config.HOST_NAME:
        items = [(tool, payload) for tool in targets
                 if (payload := await _adopt_peer_login(request.app, source_host, tool))]
    else:
        local_map = dict(await asyncio.to_thread(logins.active_payloads))
        peer_names = [n for n in (site.order() or []) if n != config.HOST_NAME]
        for tool in targets:
            if tool in local_map:
                items.append((tool, local_map[tool]))
                continue
            if source_host == config.HOST_NAME:
                continue
            for pname in peer_names:
                if payload := await _adopt_peer_login(request.app, pname, tool):
                    items.append((tool, payload))
                    break
    results: dict[str, dict[str, list[str]]] = {}
    for tool, payload in items:
        synced, failed = await _push_login_payload(request.app, tool, payload)
        results[tool] = {"synced": synced, "failed": failed}
    return web.json_response({"ok": True, "results": results})


async def apply_login_payload(request: web.Request) -> web.Response:
    host_only(request)
    body = await read_json_obj(request)
    tool = str(body.get("tool") or "")
    payload = body.get("payload")
    profiles = body.get("profiles")
    account = ""
    try:
        if isinstance(profiles, dict):
            await asyncio.to_thread(logins.replace_profiles_raw, store.as_dict(profiles))
        if tool:
            if not isinstance(payload, dict):
                return bad_request("payload must be an object")
            account = await asyncio.to_thread(logins.apply_payload, tool, store.as_dict(payload))
        elif not isinstance(profiles, dict):
            return bad_request("tool/payload or profiles required")
    except ValueError as e:
        return bad_request(e)
    return web.json_response({"ok": True, "host": config.HOST_NAME, "account": account})


def routes() -> list[web.AbstractRouteDef]:
    return [
        web.get("/api/logins", get_logins),
        web.post("/api/logins/sync", sync_all_logins),
        web.post("/api/logins/apply", apply_login_payload),
        web.get("/api/logins/{tool}/export", export_login_payload),
        web.get("/api/logins/flow/{id}", poll_login_flow),
        web.post("/api/logins/flow/{id}/input", input_login_flow),
        web.post("/api/logins/flow/{id}/cancel", cancel_login_flow),
        web.post("/api/logins/{tool}/flow", start_login_flow),
        web.post("/api/logins/{tool}/token", login_with_token),
        web.post("/api/logins/{tool}/profiles/save", save_login_profile),
        web.post("/api/logins/{tool}/profiles/{id}/use", use_login_profile),
        web.delete("/api/logins/{tool}/profiles/{id}", delete_login_profile),
        json_route("POST", "/api/logins/{tool}",
                   lambda b: {"session": sessions.start_run(logins.login_key(b["tool"], b.get("switch") == "1"))}),
    ]
