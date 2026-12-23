import asyncio
import hashlib
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
from html import escape as html_escape
from pathlib import Path
from typing import Any, cast

import aiohttp
from aiohttp import web

from .. import agents, auth, chrome_window, config, logins, sessions, settings, site
from . import access, answer, bad_request, host_only, json_route, read_json_obj

STATIC = Path(__file__).resolve().parent.parent / "static"
APP_PARTS = STATIC / "app"
_assets: tuple[float, str] = (0.0, "")
_index_cache: tuple[str, str, tuple[str, int, int], str] | None = None
APP_LINK_TTL = 600
LAUNCHD_LABEL = "dev.deck.server"
_app_links: dict[str, float] = {}
_running_commit: str | None = None


def assets_version() -> str:
    global _assets
    now = time.time()
    if now - _assets[0] < 10.0 and _assets[1]:
        return _assets[1]
    files = [f for d in (STATIC, APP_PARTS) if d.is_dir() for f in d.iterdir() if f.is_file()]
    _assets = (now, str(max((int(f.stat().st_mtime) for f in files), default=0)))
    return _assets[1]


def _render_index(v: str, hname: str) -> str:
    global _index_cache
    idx_path = STATIC / "index.html"
    try:
        st = idx_path.stat()
        sig = (str(idx_path), st.st_mtime_ns, st.st_size)
    except OSError:
        sig = (str(idx_path), -1, -1)
    if _index_cache is not None and _index_cache[:3] == (v, hname, sig):
        return _index_cache[3]
    metas = f'<meta charset="utf-8">\n<meta name="deck-assets" content="{v}">\n<meta name="deck-host" content="{hname}">'
    html = idx_path.read_text(encoding="utf-8").replace('<meta charset="utf-8">', metas, 1)
    for name in ("style.css", "app/14-start.js", "screen.js", "icon.svg", "manifest.webmanifest"):
        html = html.replace(f'"/static/{name}"', f'"/static/{name}?v={v}"')
    _index_cache = (v, hname, sig, html)
    return html


async def index(_request: web.Request) -> web.Response:
    v, hname = assets_version(), html_escape(config.HOST_NAME)
    return web.Response(text=await asyncio.to_thread(_render_index, v, hname), content_type="text/html")


async def service_worker(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC / "sw.js", headers={"Cache-Control": "no-cache", "Content-Type": "text/javascript"})


def _prune_app_links(now: float) -> None:
    for h in [k for k, exp in _app_links.items() if exp < now]:
        _app_links.pop(h, None)


def app_link_ok(token: str) -> bool:
    _prune_app_links(time.time())
    return bool(token) and hashlib.sha256(token.encode()).hexdigest() in _app_links


async def app_link(request: web.Request) -> web.Response:
    if not (STATIC / "deck.apk").exists():
        msg = "no app build on this host (app/build.sh, or a release's APK at deck/static/deck.apk)"
        return web.json_response({"error": msg}, status=404)
    now = time.time()
    _prune_app_links(now)
    while len(_app_links) >= 256:
        _app_links.pop(next(iter(_app_links)))
    token = secrets.token_urlsafe(24)
    _app_links[hashlib.sha256(token.encode()).hexdigest()] = now + APP_LINK_TTL
    scheme = request.headers.get("X-Forwarded-Proto") or request.scheme
    return web.json_response({"url": f"{scheme}://{request.host}/static/deck.apk?t={token}", "expires": APP_LINK_TTL})


def running_commit() -> str:
    global _running_commit
    if _running_commit is None:
        try:
            r = subprocess.run(["git", "-C", str(config.REPO), "rev-parse", "--short", "HEAD"], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=5, **config.OWN_CONSOLE)
            _running_commit = r.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            _running_commit = ""
    return _running_commit


def _settings_payload() -> dict[str, Any]:
    s = settings.settings()
    return {**s, "fresh": not config.settings_path().exists(),
            "agents": agents.agents_installed(), "agent_specs": agents.client_specs(),
            "notesname": config.NOTES.name, "transcribe": bool(config.TRANSCRIBE_URL),
            "computer": bool(agents.computer_config())}


async def all_models(request: web.Request) -> web.Response:
    return web.json_response(await agents.all_models_payload(fresh=request.query.get("fresh") == "1"))


async def record_recent_model(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    agent = str(body.get("agent") or "").strip()
    model = str(body.get("model") or "").strip()
    effort = str(body.get("effort") or "").strip().lower()
    if agent not in agents.AGENTS:
        return bad_request("valid agent is required")
    if model:
        if not agents.valid_model(agent, model):
            return bad_request("valid agent and model are required")
        if agent == "opencode" and ("/" not in model or not all(model.split("/", 1))):
            return bad_request("OpenCode model must use provider/model")
    sp = agents.spec(agent)
    if effort and (not sp or effort not in sp.efforts):
        return bad_request(f"invalid effort for {agent}: {effort}")
    if not model and not effort:
        return bad_request("model or effort is required")
    set_default = bool(body.get("set_default", True))
    return web.json_response(
        await asyncio.to_thread(settings.record_model_use, agent, model, effort=effort, set_default=set_default)
    )


async def agent_models(request: web.Request) -> web.Response:
    payload, status = await agents.agent_models_payload(
        request.match_info["kind"], request.app["peer_http"], here=request.query.get("here") == "1",
    )
    return web.json_response(payload, status=status)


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
                settings.peer_url(h, f"/api/logins{q}"), headers=auth.host_headers(),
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
    peers = await asyncio.to_thread(settings.peers)
    body: dict[str, Any] = {"profiles": await asyncio.to_thread(logins.export_profiles_raw)}
    if tool and payload:
        body |= {"tool": tool, "payload": payload}

    async def one(h: dict[str, Any]) -> tuple[str, bool]:
        name = str(h["name"])
        try:
            async with app["peer_http"].post(
                settings.peer_url(h, "/api/logins/apply"),
                json=body,
                headers=auth.host_headers(),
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
            settings.peer_url(h, f"/api/logins/{tool}/export"),
            headers=auth.host_headers(),
            timeout=aiohttp.ClientTimeout(total=12, sock_connect=3),
        ) as r:
            if r.status != 200:
                return None
            data = await r.json()
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("payload"), dict):
        return None
    payload = cast(dict[str, Any], data["payload"])
    await asyncio.to_thread(logins.apply_payload, tool, payload)
    await asyncio.to_thread(logins.save_profile_payload, tool, str(data.get("account") or ""), payload)
    return payload


async def export_login_payload(request: web.Request) -> web.Response:
    host_only(request)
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
            await asyncio.to_thread(logins.replace_profiles_raw, profiles)
        if tool:
            if not isinstance(payload, dict):
                return bad_request("payload must be an object")
            account = await asyncio.to_thread(logins.apply_payload, tool, payload)
        elif not isinstance(profiles, dict):
            return bad_request("tool/payload or profiles required")
    except ValueError as e:
        return bad_request(e)
    return web.json_response({"ok": True, "host": config.HOST_NAME, "account": account})


def _this_pc(request: web.Request) -> None:
    if not access.is_local(request):
        raise web.HTTPForbidden()


async def get_chrome(request: web.Request) -> web.Response:
    _this_pc(request)
    return web.json_response(await asyncio.to_thread(chrome_window.status))


async def chrome_signin(request: web.Request) -> web.Response:
    _this_pc(request)
    return await answer(chrome_window.open_signin)


async def update(_request: web.Request) -> web.Response:
    async def git(*args: str) -> tuple[int | None, str]:
        p = await asyncio.create_subprocess_exec("git", "-C", str(config.REPO), *args, stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.STDOUT, **config.OWN_CONSOLE)
        out = (await p.communicate())[0].decode("utf-8", "replace").strip()
        return p.returncode, out

    old = _running_commit if _running_commit is not None else (await git("rev-parse", "--short", "HEAD"))[1]
    code, out = await git("pull", "--ff-only", "-q")
    if code:
        return web.json_response({"error": out or "git pull failed"}, status=500)
    new = (await git("rev-parse", "--short", "HEAD"))[1]
    body: dict[str, Any] = {"host": config.HOST_NAME, "old": old, "new": new, "restarting": new != old}
    if new != old:
        asyncio.get_running_loop().call_later(0.5, restart_windows if config.WINDOWS else restart_unix)
    elif installing := await asyncio.to_thread(agents.ensure_acp_adapters_bg):
        body["installing_acp"] = installing
    return web.json_response(body)


def restart_unix() -> None:
    if os.environ.get("XPC_SERVICE_NAME") == LAUNCHD_LABEL:
        signal.raise_signal(signal.SIGINT)
    elif sys.platform != "win32" and shutil.which("systemctl"):
        os.spawnlp(os.P_NOWAIT, "systemctl", "systemctl", "--user", "restart", "deck")


def restart_windows() -> None:
    if not os.environ.get("DECK_SUPERVISED"):
        uv = config.REPO.parent / "uv.exe"
        log_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "deck"
        log_dir.mkdir(parents=True, exist_ok=True)
        with open(log_dir / "server.log", "a", encoding="utf-8") as log:
            subprocess.Popen([str(uv) if uv.exists() else "uv", "run", "--no-project", "--python", "3.12", "--with",
                              "aiohttp", "--with", "qrcode", "--with", "pywinpty", "python", "-m", "deck.server"],
                             cwd=config.REPO, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)
    signal.raise_signal(signal.SIGINT)


def routes() -> list[web.AbstractRouteDef]:
    return [
        json_route("GET", "/api/settings", lambda _b: _settings_payload()),
        json_route("PUT", "/api/settings", settings.save_settings),
        web.get("/api/models", all_models),
        web.post("/api/models/recent", record_recent_model),
        web.get("/api/models/{kind}", agent_models),
        json_route("GET", "/api/hosts", lambda _b: settings.hosts()),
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
        web.get("/api/chrome", get_chrome),
        web.post("/api/chrome/signin", chrome_signin),
        web.post("/api/update", update),
        web.get("/", index),
        web.get("/sw.js", service_worker),
        web.post("/api/app/link", app_link),
        web.static("/static", STATIC),
    ]
