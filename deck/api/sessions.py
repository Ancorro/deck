"""Sessions, script keys, live session stream, and inter-agent session endpoints."""
import asyncio
import json
import time
from typing import Any, cast

import aiohttp
from aiohttp import WSMsgType, web

from .. import agents, auth, buttons, config, git, session_move, session_trash, sessions, settings, site
from . import bad_request, host_only, read_json_obj, site_peers

LIST_EVERY = 1.0
LIST_IDLE = 5.0
PAGE_EVERY = 1.0
RUN_FILE_HEADERS = {"Content-Type": "application/octet-stream", "X-Content-Type-Options": "nosniff",
                    "Cache-Control": "no-store"}


def state(app: web.Application) -> dict[str, Any]:
    return cast(dict[str, Any], app["livestate"])


def local(app: web.Application) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], state(app)["sessions"])


def poke(app: web.Application) -> None:
    if "livestate" in app:
        app["livestate"]["poke"].set()


def _schedule_push(app: web.Application) -> None:
    st = state(app)
    st["push_dirty"] = True
    t = st.get("push_task")
    if t and not t.done():
        return

    async def runner() -> None:
        while st.get("push_dirty"):
            st["push_dirty"] = False
            await push_to_peers(app, list(st["sessions"]))

    task = asyncio.get_running_loop().create_task(runner())
    st["push_task"] = task
    if (bg := app.get("bg_tasks")) is not None:
        bg.add(task)
        task.add_done_callback(bg.discard)


async def list_loop(app: web.Application) -> None:
    loop = asyncio.get_running_loop()
    st = state(app)
    while True:
        st["poke"].clear()
        try:
            got = await loop.run_in_executor(None, sessions.list_sessions)
            key = json.dumps([{k: v for k, v in s.items() if k != "activity"} for s in got], sort_keys=True)
            st["sessions"] = got
            if key != st["key"]:
                st["key"], st["version"] = key, int(st["version"]) + 1
                st["ready"].set()
                if "notify" in st:
                    st["notify"].set()
                _schedule_push(app)
        except (OSError, ValueError, RuntimeError) as e:
            print(f"live: {e!r}", flush=True)
        active = int(st.get("clients", 0)) > 0 or (time.time() - float(st.get("wanted", 0.0)) < 20)
        try:
            await asyncio.wait_for(st["poke"].wait(), LIST_EVERY if active else LIST_IDLE)
        except TimeoutError:
            pass


async def push_to_peers(app: web.Application, got: list[dict[str, Any]]) -> None:
    key = auth.host_key()
    if not key:
        return
    me = next((str(h["name"]) for h in settings.hosts()["hosts"] if h["current"]), "")
    body = {"host": me, "sessions": got}

    async def one(h: dict[str, Any]) -> None:
        try:
            async with app["peer_http"].post(str(h["url"]).rstrip("/") + "/api/sessions/peer", json=body,
                                             headers={"Authorization": f"Bearer {key}"},
                                             timeout=aiohttp.ClientTimeout(total=4, sock_connect=2)) as r:
                await r.read()
        except (TimeoutError, aiohttp.ClientError, OSError):
            pass

    await asyncio.gather(*(one(h) for h in settings.hosts()["hosts"] if not h["current"]))


async def peer_push(request: web.Request) -> web.Response:
    host_only(request)
    body = await read_json_obj(request)
    name = str(body.get("host", ""))
    if not any(h["name"] == name and not h["current"] for h in settings.hosts()["hosts"]):
        raise web.HTTPNotFound(text="not one of this site's hosts")
    request.app["peerstate"]["seen"][name] = {"online": True, "sessions": body.get("sessions") or [], "misses": 0}
    request.app["peerstate"].setdefault("pushed", {})[name] = time.time()
    request.app["peerstate"]["changed"] = time.time()
    if "livestate" in request.app and "notify" in request.app["livestate"]:
        request.app["livestate"]["notify"].set()
    return web.json_response({"ok": True})


def stamp(app: web.Application) -> tuple[int, float, str, int]:
    peers = cast(dict[str, Any], app["peerstate"])
    seen = cast(dict[str, dict[str, Any]], peers["seen"])
    return (int(state(app)["version"]), float(peers.get("changed", 0.0)),
            json.dumps({k: v.get("online") for k, v in seen.items()}, sort_keys=True), site.rev())


async def stream(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=25)
    await ws.prepare(request)
    app = request.app
    st = state(app)
    notify = cast(asyncio.Event, st.setdefault("notify", asyncio.Event()))
    st["clients"] = int(st.get("clients", 0)) + 1
    if st["clients"] == 1:
        poke(app)
    sent: tuple[int, float, str, int] | None = None
    reader = asyncio.ensure_future(ws.receive())
    try:
        while not ws.closed:
            app["peerstate"]["wanted"] = st["wanted"] = time.time()
            now = stamp(app)
            if now != sent:
                sent = now
                await ws.send_str(json.dumps(await site_peers.all_sessions(app, local(app))))
            notify.clear()
            if stamp(app) != sent:
                continue
            waiter = asyncio.ensure_future(notify.wait())
            done, _ = await asyncio.wait([reader, waiter], timeout=PAGE_EVERY, return_when=asyncio.FIRST_COMPLETED)
            if not waiter.done():
                waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)
            if reader in done:
                m = reader.result()
                if m.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
                    break
                reader = asyncio.ensure_future(ws.receive())
    except (ConnectionResetError, RuntimeError):
        pass
    finally:
        st["clients"] = max(0, int(st.get("clients", 1)) - 1)
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
    return ws


async def get_buttons(_request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(buttons.load_buttons))


async def put_button(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    try:
        return web.json_response(await asyncio.to_thread(buttons.upsert_button, body))
    except ValueError as e:
        return bad_request(e)


async def del_button(request: web.Request) -> web.Response:
    await asyncio.to_thread(buttons.delete_button, request.match_info["id"])
    return web.json_response({"ok": True})


async def run_key(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    try:
        b = {**buttons.clean_button(body), "host": "", **buttons.run_arg(body)}
        return web.json_response({"session": await asyncio.to_thread(sessions.start_run, b)})
    except (ValueError, RuntimeError) as e:
        return bad_request(e)


async def run_button(request: web.Request) -> web.Response:
    loaded = await asyncio.to_thread(buttons.load_buttons)
    b = next((x for x in loaded if x["id"] == request.match_info["id"]), None)
    if b is None:
        raise web.HTTPNotFound()
    body = await read_json_obj(request, optional=True)
    b = {**b, **{k: str(body[k]).strip() for k in ("text", "cwd") if body.get(k)}}
    if b["type"] != "shell":
        for k in ("yolo", "clean", "wsl"):
            if k in body:
                b[k] = bool(body[k])
        if body.get("bin"):
            b["bin"] = str(body["bin"]).strip()
    b = {**b, **buttons.run_arg(body)}
    try:
        if body.get("worktree") and b["type"] != "shell":
            wt = await asyncio.to_thread(git.create_worktree, str(b.get("cwd") or settings.default_folder()), str(b["type"]))
            b["cwd"] = wt["path"]
        return web.json_response({"session": await asyncio.to_thread(sessions.start_run, b)})
    except (OSError, ValueError, RuntimeError) as e:
        return bad_request(e)


async def new_agent(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    try:
        agent, cwd = str(body.get("agent", "claude")), str(body.get("cwd", "")).strip()
        worktree_info = None
        if body.get("worktree"):
            worktree_info = await asyncio.to_thread(git.create_worktree, cwd or settings.default_folder(), agent)
            cwd = str(worktree_info["path"])
        b = buttons.new_agent_button(
            agent, str(body.get("text", "")).strip(), cwd,
            bool(body.get("yolo", settings.settings()["yolo"])), bool(body.get("computer")),
            clean=bool(body.get("clean")), wsl=bool(body.get("wsl")), bin_name=str(body.get("bin", "")).strip(),
        )
        if body.get("label"):
            b["label"] = str(body["label"]).strip()[:60] or b["label"]
        if model := str(body.get("model") or "").strip():
            if not settings.valid_model(agent, model):
                return bad_request(f"invalid model for {agent}: {model}")
            b["model"] = model
        if (effort := str(body.get("effort") or "").strip()) and (s := agents.spec(agent)) and effort in s.efforts:
            b["effort"] = effort
        name = await asyncio.to_thread(sessions.start_run, b)
        poke(request.app)
        out: dict[str, Any] = {"session": name}
        if await asyncio.to_thread(sessions.bridges.exists, name):
            out["row"] = await asyncio.to_thread(sessions.bridge_row, name)
        if worktree_info:
            out["worktree"] = worktree_info
        return web.json_response(out)
    except (OSError, ValueError, RuntimeError) as e:
        return bad_request(e)


async def build_key(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    try:
        b = buttons.builder_button(str(body.get("request", "")), str(body.get("agent", "claude")))
        return web.json_response({"session": await asyncio.to_thread(sessions.start_run, b)})
    except (ValueError, RuntimeError) as e:
        return bad_request(e)


async def report_bug(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    try:
        b = buttons.bug_button(str(body.get("report", "")), str(body.get("agent", "")).strip() or None)
        return web.json_response({"session": await asyncio.to_thread(sessions.start_run, b)})
    except (ValueError, RuntimeError) as e:
        return bad_request(e)


async def get_folders(_request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(settings.folders))


async def get_sessions(request: web.Request) -> web.Response:
    state(request.app)["wanted"] = time.time()
    return web.json_response(local(request.app))


async def del_session(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    await asyncio.to_thread(session_trash.keep, name)
    try:
        await asyncio.to_thread(sessions.kill_session, name)
    except ValueError as e:
        return bad_request(e)
    poke(request.app)
    return web.json_response({"ok": True})


async def get_session_trash(_request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(session_trash.load))


async def restore_session(request: web.Request) -> web.Response:
    try:
        name = await asyncio.to_thread(session_trash.restore, request.match_info["id"])
    except (StopIteration, KeyError):
        raise web.HTTPNotFound() from None
    except (ValueError, RuntimeError) as e:
        return bad_request(e)
    return web.json_response({"session": name})


async def forget_session(request: web.Request) -> web.Response:
    await asyncio.to_thread(session_trash.delete, request.match_info["id"])
    return web.json_response({"ok": True})


async def clear_session_trash(_request: web.Request) -> web.Response:
    await asyncio.to_thread(session_trash.clear)
    return web.json_response({"ok": True})


async def session_text(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    if not await asyncio.to_thread(sessions.session_exists, name):
        raise web.HTTPNotFound()
    text = await asyncio.to_thread(sessions.session_output, name)
    files = await asyncio.to_thread(sessions.run_files, name)
    return web.json_response({"text": text, **({"files": files} if files else {})})


async def session_file(request: web.Request) -> web.FileResponse:
    f = await asyncio.to_thread(sessions.run_file, request.match_info["name"], request.match_info["file"])
    if f is None:
        raise web.HTTPNotFound()
    return web.FileResponse(f, headers={**RUN_FILE_HEADERS, "Content-Disposition": f'attachment; filename="{f.name}"'})


async def session_file_saved(request: web.Request) -> web.Response:
    if not await asyncio.to_thread(sessions.run_file_saved, request.match_info["name"], request.match_info["file"]):
        raise web.HTTPNotFound()
    return web.json_response({"ok": True})


async def restart_session(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    if not await asyncio.to_thread(sessions.session_exists, name):
        raise web.HTTPNotFound()
    try:
        await asyncio.to_thread(sessions.restart_agent, name)
    except (ValueError, RuntimeError) as e:
        return bad_request(e)
    return web.json_response({"ok": True})


async def swap_session_agent(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    if not await asyncio.to_thread(sessions.session_exists, name):
        raise web.HTTPNotFound()
    body = await read_json_obj(request)
    agent, model = str(body.get("agent") or "").strip(), str(body.get("model") or "").strip()
    if not agent:
        return bad_request("agent is required")
    loop = asyncio.get_running_loop()
    try:
        res = await asyncio.to_thread(
            sessions.swap_agent, name, agent, model, background=True,
            on_done=lambda: loop.call_soon_threadsafe(poke, request.app),
        )
    except (ValueError, RuntimeError) as e:
        return bad_request(e)
    poke(request.app)
    row = await asyncio.to_thread(sessions.bridge_row, name) if await asyncio.to_thread(sessions.bridges.exists, name) else None
    return web.json_response({**res, **({"row": row} if row else {})})


async def shell_session(request: web.Request) -> web.Response:
    body = await read_json_obj(request, optional=True)
    try:
        return web.json_response({"session": await asyncio.to_thread(sessions.ensure_shell, new=bool(body.get("new")))})
    except RuntimeError as e:
        return bad_request(e)


async def move_session(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    if not await asyncio.to_thread(sessions.session_exists, name):
        raise web.HTTPNotFound()
    body = await read_json_obj(request)
    try:
        return web.json_response(await session_move.send(name, str(body.get("host", ""))))
    except ValueError as e:
        return bad_request(e)


async def move_in(request: web.Request) -> web.Response:
    host_only(request)
    try:
        return web.json_response(await asyncio.to_thread(session_move.receive, await request.read()))
    except (ValueError, RuntimeError) as e:
        return bad_request(e)


async def project_session(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    if not await asyncio.to_thread(sessions.session_exists, name):
        raise web.HTTPNotFound()
    body = await read_json_obj(request)
    try:
        project = await asyncio.to_thread(sessions.set_session_project, name, str(body.get("folder") or ""),
                                          str(body.get("project") or ""))
    except ValueError as e:
        return bad_request(e)
    return web.json_response({"project": project})


async def rename_session(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    if not await asyncio.to_thread(sessions.session_exists, name):
        raise web.HTTPNotFound()
    body = await read_json_obj(request)
    await asyncio.to_thread(sessions.rename_session, name, str(body.get("title", "")))
    poke(request.app)
    return web.json_response({"ok": True})


async def get_deck_context(_request: web.Request) -> web.Response:
    return web.json_response({"text": agents.deck_context()})


def agent_sessions_gate() -> None:
    if not settings.settings().get("sessionagents"):
        raise web.HTTPForbidden(text="The user hasn't let agents see other sessions "
                                "(Deck: Settings → General → Advanced → Agents can see sessions).\n")


def agent_session_lines(items: list[dict[str, Any]]) -> list[str]:
    return [f"- `{s['name']}`: {s.get('title') or s['label']} ({s['type']}, {s['state']})"
            for s in items if s["type"] != "terminal"] or ["(none)"]


async def agent_sessions(request: web.Request) -> web.Response:
    agent_sessions_gate()
    live_list = await asyncio.to_thread(sessions.list_sessions)
    out = [f"# {config.HOST_NAME} (this host)", "", *agent_session_lines(live_list)]
    if request.query.get("here") == "1" or not auth.host_key():
        return web.Response(text="\n".join(out) + "\n", content_type="text/markdown")

    async def peer(h: dict[str, Any]) -> str:
        try:
            async with request.app["peer_http"].get(str(h["url"]).rstrip("/") + "/api/agent/sessions?here=1",
                                                    headers={"Authorization": f"Bearer {auth.host_key()}"},
                                                    timeout=aiohttp.ClientTimeout(total=5)) as r:
                if r.status == 200:
                    return str((await r.text()).split("\n", 2)[-1]).strip()
                if r.status == 403:
                    return "(that host doesn't let agents see its sessions)"
        except (TimeoutError, aiohttp.ClientError, OSError):
            pass
        return "(offline)"

    peers = [h for h in settings.hosts()["hosts"] if not h["current"]]
    for h, text in zip(peers, await asyncio.gather(*map(peer, peers))):
        out += ["", f"# {h['name']} (reach its sessions at /peer/{h['name']}/api/agent/sessions/NAME)", "", text]
    return web.Response(text="\n".join(out) + "\n", content_type="text/markdown")


async def agent_session_read(request: web.Request) -> web.Response:
    agent_sessions_gate()
    name = request.match_info["name"]
    if not await asyncio.to_thread(sessions.session_exists, name):
        raise web.HTTPNotFound(text=f"no session {name}\n")
    try:
        n = max(200, min(50_000, int(request.query.get("chars") or 6000)))
    except ValueError as e:
        return bad_request(e)
    text = (await asyncio.to_thread(sessions.session_output, name))[-n:]
    return web.Response(text=text, content_type="text/markdown")


def _parse_agent_send_body(body: Any, name: str) -> tuple[str, str]:
    if not isinstance(body, dict):
        raise ValueError(
            'the body isn\'t a JSON object like {"text": "...", "from": "HOST/SESSION"}. PowerShell drops the quotes in '
            "curl.exe -d's JSON: use Invoke-RestMethod -Method Post -ContentType application/json -Uri URL "
            "-Body (@{text='...'; from=\"HOST/$env:DECK_SESSION_NAME\"} | ConvertTo-Json)")
    bd = cast(dict[str, Any], body)
    text = str(bd.get("text", "")).strip()
    frm = " ".join(str(bd.get("from") or "").replace("]", ")").split())[:80]
    if not text:
        raise ValueError("text is empty")
    if text.startswith("/"):
        raise ValueError("text starts with / (a command): reword it")
    if frm in (name, f"{config.HOST_NAME}/{name}"):
        raise ValueError("that's your own session")
    return text, frm


async def agent_session_send(request: web.Request) -> web.Response:
    agent_sessions_gate()
    name = request.match_info["name"]
    if not await asyncio.to_thread(sessions.session_exists, name):
        raise web.HTTPNotFound(text=f"no session {name}\n")
    try:
        raw = await request.json()
    except ValueError:
        raw = None
    try:
        text, frm = _parse_agent_send_body(raw, name)
    except ValueError as e:
        return bad_request(e)
    if (await asyncio.to_thread(sessions.session_meta, name)).get("agent") not in agents.AGENTS:
        return bad_request(f"{name} isn't an agent session")
    if any(s["name"] == name and s["state"] == "needs_you" for s in await asyncio.to_thread(sessions.list_sessions)):
        raise web.HTTPConflict(text=f"{name} is waiting on the user's answer to a question: try again later\n")
    who = f"agent in {frm}" if frm else "another agent"
    if await asyncio.to_thread(sessions.is_chat, name):
        await asyncio.to_thread(sessions.chat_command, name, {"t": "say", "text": text, "from": who, "now": True})
    else:
        await sessions.type_line(name, f"[from {who}, not the user] {text}")
    return web.Response(text=f"sent to {name}\n")


def routes() -> list[web.RouteDef]:
    return [
        web.get("/api/buttons", get_buttons),
        web.post("/api/buttons", put_button),
        web.delete("/api/buttons/{id}", del_button),
        web.post("/api/run/{id}", run_button),
        web.post("/api/run", run_key),
        web.post("/api/agent", new_agent),
        web.post("/api/build", build_key),
        web.post("/api/bug", report_bug),
        web.get("/api/folders", get_folders),
        web.get("/api/sessions/stream", stream),
        web.post("/api/sessions/peer", peer_push),
        web.get("/api/sessions", get_sessions),
        web.delete("/api/sessions/{name}", del_session),
        web.get("/api/session-trash", get_session_trash),
        web.delete("/api/session-trash", clear_session_trash),
        web.post("/api/session-trash/{id}/restore", restore_session),
        web.delete("/api/session-trash/{id}", forget_session),
        web.post("/api/sessions/{name}/restart", restart_session),
        web.post("/api/sessions/{name}/swap", swap_session_agent),
        web.post("/api/sessions/{name}/move", move_session),
        web.post("/api/sessions/{name}/rename", rename_session),
        web.put("/api/sessions/{name}/project", project_session),
        web.post("/api/move-in", move_in),
        web.get("/api/sessions/{name}/text", session_text),
        web.get("/api/sessions/{name}/files/{file}", session_file),
        web.post("/api/sessions/{name}/files/{file}/saved", session_file_saved),
        web.post("/api/shell", shell_session),
        web.get("/api/deck-context", get_deck_context),
        web.get("/api/agent/sessions", agent_sessions),
        web.get("/api/agent/sessions/{name}", agent_session_read),
        web.post("/api/agent/sessions/{name}/send", agent_session_send),
    ]
