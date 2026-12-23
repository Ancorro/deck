import asyncio
import json
import time
from typing import Any, cast

import aiohttp
from aiohttp import WSMsgType, web

from .. import agents, auth, buttons, config, git, session_move, session_trash, sessions, settings, site
from . import Fields, answer, bad_request, host_only, json_route, read_json_obj, site_peers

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
    state(app)["poke"].set()


def _wake_subscribers(st: dict[str, Any]) -> None:
    st["notify"].set()
    subs = cast(set[asyncio.Event] | None, st.get("subscribers"))
    if subs:
        for ev in tuple(subs):
            ev.set()


def notify(app: web.Application) -> None:
    app["peerstate"]["changed"] = time.time()
    _wake_subscribers(state(app))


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
            got = await loop.run_in_executor(None, sessions.list_sessions_polled)
            await loop.run_in_executor(None, sessions.record_open_sessions, got)
            key = json.dumps([{k: v for k, v in s.items() if k != "activity"} for s in got], sort_keys=True)
            st["sessions"] = got
            if key != st["key"]:
                st["key"], st["version"] = key, int(st["version"]) + 1
                st["ready"].set()
                _wake_subscribers(st)
                _schedule_push(app)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as e:
            print(f"live: {e!r}", flush=True)
        active = st["clients"] > 0 or time.time() - st["wanted"] < 20
        try:
            await asyncio.wait_for(st["poke"].wait(), LIST_EVERY if active else LIST_IDLE)
        except TimeoutError:
            pass


async def push_to_peers(app: web.Application, got: list[dict[str, Any]]) -> None:
    if not auth.host_key():
        return
    hosts_info = await asyncio.to_thread(settings.hosts)
    hosts_list = cast(list[dict[str, Any]], hosts_info["hosts"])
    me = next((str(h["name"]) for h in hosts_list if h["current"]), "")
    peers = [h for h in hosts_list if not h["current"]]
    body = {"host": me, "sessions": got}

    async def one(h: dict[str, Any]) -> None:
        try:
            async with app["peer_http"].post(settings.peer_url(h, "/api/sessions/peer"), json=body,
                                             headers=auth.host_headers(),
                                             timeout=aiohttp.ClientTimeout(total=4, sock_connect=2)) as r:
                await r.read()
        except (TimeoutError, aiohttp.ClientError, OSError):
            pass

    await asyncio.gather(*map(one, peers))


async def peer_push(request: web.Request) -> web.Response:
    host_only(request)
    body = await read_json_obj(request)
    name = str(body.get("host", ""))
    peers = await asyncio.to_thread(settings.peers)
    if not any(h["name"] == name for h in peers):
        raise web.HTTPNotFound(text="not one of this site's hosts")
    request.app["peerstate"]["seen"][name] = {"online": True, "sessions": body.get("sessions") or [], "misses": 0}
    request.app["peerstate"]["pushed"][name] = time.time()
    notify(request.app)
    return web.json_response({"ok": True})


def stamp(app: web.Application) -> tuple[int, float, tuple[tuple[str, Any], ...], int]:
    peers = cast(dict[str, Any], app["peerstate"])
    seen = cast(dict[str, dict[str, Any]], peers["seen"])
    return (int(state(app)["version"]), float(peers.get("changed", 0.0)),
            tuple(sorted((k, v.get("online")) for k, v in seen.items())), site.rev())


async def _stream_payload(app: web.Application, cur_stamp: tuple[int, float, tuple[tuple[str, Any], ...], int]) -> str:
    st = state(app)
    cached = cast(tuple[Any, str] | None, st.get("stream_cache"))
    if cached is not None and cached[0] == cur_stamp:
        return cached[1]
    payload = json.dumps(await site_peers.all_sessions(app, local(app)))
    st["stream_cache"] = (cur_stamp, payload)
    return payload


async def stream(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=25)
    await ws.prepare(request)
    app = request.app
    st = state(app)
    my_event = asyncio.Event()
    subs = cast(set[asyncio.Event], st.setdefault("subscribers", set()))
    subs.add(my_event)
    st["clients"] += 1
    if st["clients"] == 1:
        poke(app)
    sent: tuple[int, float, tuple[tuple[str, Any], ...], int] | None = None
    reader = asyncio.ensure_future(ws.receive())
    try:
        while not ws.closed:
            app["peerstate"]["wanted"] = st["wanted"] = time.time()
            my_event.clear()
            now = stamp(app)
            if now != sent:
                sent = now
                await ws.send_str(await _stream_payload(app, now))
            if stamp(app) != sent:
                continue
            waiter = asyncio.ensure_future(my_event.wait())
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
        subs.discard(my_event)
        st["clients"] -= 1
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
    return ws


def _opt_str(body: dict[str, Any], key: str) -> str:
    raw = body.get(key)
    if raw is not None and not isinstance(raw, str):
        raise ValueError(f"invalid {key}")
    return (raw or "").strip()


def _check_level(level: str) -> None:
    if level not in settings.MODEL_LEVELS:
        raise ValueError(f"model_level must be one of {settings.MODEL_LEVELS}")


def _opt_level(body: dict[str, Any]) -> str:
    if level := _opt_str(body, "model_level"):
        _check_level(level)
    return level


def _apply_model_level(b: dict[str, Any], level: str, *, explicit_agent: bool = False,
                       explicit_model: bool = False, explicit_effort: bool = False) -> None:
    _check_level(level)
    cfg = settings.resolve_model_level(level)
    if not cfg:
        return
    target_agent = cfg.get("agent", "")
    if not explicit_agent and target_agent:
        b["type"] = target_agent
    if not target_agent or b.get("type") == target_agent:
        if cfg.get("model") and not explicit_model:
            b["model"] = cfg["model"]
        if cfg.get("effort") and not explicit_effort:
            b["effort"] = cfg["effort"]


def _validate_model_for(kind: str, model: str) -> None:
    if not agents.valid_model(kind, model) or (
        kind == "opencode" and ("/" not in model or not all(model.split("/", 1)))
    ):
        raise ValueError(f"invalid model for {kind}: {model}")


def _apply_model_fields(b: dict[str, Any], body: dict[str, Any]) -> None:
    if "model_level" in body:
        if body_level := _opt_level(body):
            b["model_level"] = body_level
            if "model" not in body:
                b.pop("model", None)
        else:
            b.pop("model_level", None)
    if "model" in body:
        body_model = _opt_str(body, "model")
        if body_model:
            b["model"] = body_model
            if "model_level" not in body:
                b.pop("model_level", None)
        else:
            b.pop("model", None)


def _apply_runtime_flags(b: dict[str, Any], body: dict[str, Any]) -> None:
    for k in ("yolo", "clean", "wsl"):
        if k in body:
            b[k] = bool(body[k])
    if "bin" in body:
        custom_bin = str(body.get("bin") or "").strip()
        if not buttons.valid_bin(custom_bin):
            raise ValueError("invalid bin")
        if custom_bin:
            b["bin"] = custom_bin
        else:
            b.pop("bin", None)


def run_key(body: Fields) -> dict[str, str]:
    b = {**buttons.clean_button(body), "host": "", **buttons.run_arg(body)}
    if b["type"] != "shell":
        orig_type = str(b["type"])
        if level := str(b.get("model_level") or "").strip():
            _apply_model_level(b, level, explicit_model=bool(b.get("model")), explicit_effort=bool(b.get("effort")))
        if not b.get("bin") and (resolved := buttons.resolve_bin(b, str(b["type"]), orig_type)):
            b["bin"] = resolved
    return {"session": sessions.start_run(b)}


def _apply_agent_overrides(b: dict[str, Any], body: dict[str, Any]) -> None:
    orig_type = str(b["type"])
    explicit_agent = bool(chosen := str(body.get("agent") or "").strip())
    if explicit_agent:
        if chosen not in agents.AGENTS:
            raise ValueError(f"unknown agent: {chosen}")
        b["type"] = chosen
        if b["type"] != orig_type and "model" not in body:
            b.pop("model", None)
    _apply_model_fields(b, body)
    if level := str(b.get("model_level") or "").strip():
        _apply_model_level(b, level, explicit_agent=explicit_agent,
                           explicit_model=bool(b.get("model")), explicit_effort=bool(b.get("effort")))
    if model := str(b.get("model") or "").strip():
        _validate_model_for(str(b["type"]), model)
    resolved_bin = buttons.resolve_bin(b, str(b["type"]), orig_type)
    if resolved_bin:
        b["bin"] = resolved_bin
    else:
        b.pop("bin", None)
    _apply_runtime_flags(b, body)


async def run_button(request: web.Request) -> web.Response:
    loaded = await asyncio.to_thread(buttons.load_buttons)
    b = next((x for x in loaded if x["id"] == request.match_info["id"]), None)
    if b is None:
        raise web.HTTPNotFound()
    body = await read_json_obj(request, optional=True)
    b = {**b, **{k: str(body[k]).strip() for k in ("text", "cwd") if body.get(k)}}
    try:
        if b["type"] != "shell":
            _apply_agent_overrides(b, body)
        b = {**b, **buttons.run_arg(body)}
        if body.get("worktree") and b["type"] != "shell":
            wt = await asyncio.to_thread(git.create_worktree, str(b.get("cwd") or settings.default_folder()), str(b["type"]))
            b["cwd"] = wt["path"]
        return web.json_response({"session": await asyncio.to_thread(sessions.start_run, b)})
    except (OSError, ValueError, RuntimeError) as e:
        return bad_request(e)


def _record_session_model(agent: str, model: str, effort: str = "") -> None:
    eff = model
    if not eff:
        saved = settings.load_settings().get("model")
        if isinstance(saved, dict):
            eff = str(saved.get(agent) or "").strip()
    if eff or effort:
        settings.record_model_use(agent, eff, effort=effort)


def _resolve_new_agent_spec(body: dict[str, Any]) -> tuple[str, bool, str, str, str, dict[str, str] | None]:
    explicit_agent = bool(raw_agent := _opt_str(body, "agent"))
    agent = raw_agent or "claude"
    model = _opt_str(body, "model")
    effort = _opt_str(body, "effort").lower()
    model_level = _opt_level(body)
    level_cfg = settings.resolve_model_level(model_level) if (model_level and not model) else None
    if level_cfg and not explicit_agent and level_cfg.get("agent"):
        agent = level_cfg["agent"]
    return agent, explicit_agent, model, effort, model_level, level_cfg


def _apply_new_agent_model(
    b: dict[str, Any], body: dict[str, Any], spec: tuple[str, bool, str, str, str, dict[str, str] | None],
) -> str:
    agent, explicit_agent, model, effort, model_level, level_cfg = spec
    if body.get("label"):
        b["label"] = str(body["label"]).strip()[:60] or b["label"]
    if model_level:
        b["model_level"] = model_level
    if model:
        _validate_model_for(agent, model)
        b["model"] = model
    if effort and (s := agents.spec(agent)) and effort in s.efforts:
        b["effort"] = effort
    else:
        effort = ""
    if level_cfg:
        _apply_model_level(b, model_level, explicit_agent=explicit_agent,
                           explicit_model=bool(model), explicit_effort=bool(b.get("effort")))
    return effort


async def new_agent(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    try:
        spec = _resolve_new_agent_spec(body)
        agent, _, model, _, _, level_cfg = spec
        cwd = str(body.get("cwd", "")).strip()
        worktree_info = None
        if body.get("worktree"):
            worktree_info = await asyncio.to_thread(git.create_worktree, cwd or settings.default_folder(), agent)
            cwd = str(worktree_info["path"])
        b = buttons.new_agent_button(
            agent, str(body.get("text", "")).strip(), cwd,
            bool(body.get("yolo", settings.settings()["yolo"])), bool(body.get("computer")),
            clean=bool(body.get("clean")), wsl=bool(body.get("wsl")), bin_name=str(body.get("bin", "")).strip(),
        )
        effort = _apply_new_agent_model(b, body, spec)
        name = await asyncio.to_thread(sessions.start_run, b)
        if not body.get("background_launch") and not bool(body.get("clean")) and not level_cfg:
            await asyncio.to_thread(_record_session_model, agent, model, effort)
        poke(request.app)
        out: dict[str, Any] = {"session": name}
        if await asyncio.to_thread(sessions.bridges.exists, name):
            out["row"] = await asyncio.to_thread(sessions.bridge_row, name)
        if worktree_info:
            out["worktree"] = worktree_info
        return web.json_response(out)
    except (OSError, ValueError, RuntimeError) as e:
        return bad_request(e)


def build_key(body: Fields) -> dict[str, str]:
    b = buttons.builder_button(str(body.get("request", "")), str(body.get("agent", "claude")))
    return {"session": sessions.start_run(b)}


def report_bug(body: Fields) -> dict[str, str]:
    b = buttons.bug_button(str(body.get("report", "")), str(body.get("agent", "")).strip() or None)
    return {"session": sessions.start_run(b)}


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


def restore_session(body: Fields) -> dict[str, str]:
    try:
        return {"session": session_trash.restore(body["id"])}
    except (StopIteration, KeyError):
        raise FileNotFoundError("no such closed session") from None


async def _existing(request: web.Request) -> str:
    name = request.match_info["name"]
    if not await asyncio.to_thread(sessions.session_exists, name):
        raise web.HTTPNotFound()
    return name


async def session_text(request: web.Request) -> web.Response:
    name = await _existing(request)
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


async def fork_session(request: web.Request) -> web.Response:
    return await answer(session_trash.fork, await _existing(request))


async def restart_session(request: web.Request) -> web.Response:
    return await answer(sessions.restart_agent, await _existing(request))


async def swap_session_agent(request: web.Request) -> web.Response:
    name = await _existing(request)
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
    await asyncio.to_thread(_record_session_model, agent, model)
    poke(request.app)
    row = await asyncio.to_thread(sessions.bridge_row, name) if await asyncio.to_thread(sessions.bridges.exists, name) else None
    return web.json_response({**res, **({"row": row} if row else {})})


async def move_session(request: web.Request) -> web.Response:
    name = await _existing(request)
    body = await read_json_obj(request)
    try:
        return web.json_response(await session_move.send(name, str(body.get("host", ""))))
    except ValueError as e:
        return bad_request(e)


async def move_in(request: web.Request) -> web.Response:
    host_only(request)
    return await answer(session_move.receive, await request.read())


async def project_session(request: web.Request) -> web.Response:
    name = await _existing(request)
    body = await read_json_obj(request)
    return await answer(lambda: {"project": sessions.set_session_project(name, str(body.get("folder") or ""),
                                                                         str(body.get("project") or ""))})


async def rename_session(request: web.Request) -> web.Response:
    name = await _existing(request)
    body = await read_json_obj(request)
    await asyncio.to_thread(sessions.rename_session, name, str(body.get("title", "")))
    poke(request.app)
    return web.json_response({"ok": True})


def agent_sessions_gate() -> None:
    if not settings.flag("sessionagents"):
        raise web.HTTPForbidden(text="The user hasn't let agents see other sessions "
                                "(Deck: Settings → General → Advanced → Agents can see sessions).\n")


def agent_session_lines(items: list[dict[str, Any]]) -> list[str]:
    return [f"- `{s['name']}`: {s.get('title') or s['label']} ({s['type']}, {s['state']})"
            for s in items if s["type"] != "terminal"] or ["(none)"]


async def _current_sessions(app: web.Application) -> list[dict[str, Any]]:
    st = state(app)
    st["wanted"] = time.time()
    if sessions.is_default_list_sessions() and int(st.get("version") or 0) > 0:
        return local(app)
    return await asyncio.to_thread(sessions.list_sessions)


async def agent_sessions(request: web.Request) -> web.Response:
    agent_sessions_gate()
    live_list = await _current_sessions(request.app)
    out = [f"# {config.HOST_NAME} (this host)", "", *agent_session_lines(live_list)]
    if request.query.get("here") == "1" or not auth.host_key():
        return web.Response(text="\n".join(out) + "\n", content_type="text/markdown")

    async def peer(h: dict[str, Any]) -> str:
        try:
            async with request.app["peer_http"].get(settings.peer_url(h, "/api/agent/sessions?here=1"),
                                                    headers=auth.host_headers(),
                                                    timeout=aiohttp.ClientTimeout(total=5)) as r:
                if r.status == 200:
                    return str((await r.text()).split("\n", 2)[-1]).strip()
                if r.status == 403:
                    return "(that host doesn't let agents see its sessions)"
        except (TimeoutError, aiohttp.ClientError, OSError):
            pass
        return "(offline)"

    peers = await asyncio.to_thread(settings.peers)
    for h, text in zip(peers, await asyncio.gather(*map(peer, peers))):
        out += ["", f"# {h['name']} (reach its sessions at /peer/{h['name']}/api/agent/sessions/NAME)", "", text]
    return web.Response(text="\n".join(out) + "\n", content_type="text/markdown")


async def _agent_target(request: web.Request) -> str:
    agent_sessions_gate()
    name = request.match_info["name"]
    if not await asyncio.to_thread(sessions.session_exists, name):
        raise web.HTTPNotFound(text=f"no session {name}\n")
    return name


async def agent_session_read(request: web.Request) -> web.Response:
    name = await _agent_target(request)
    try:
        n = max(200, min(50_000, int(request.query.get("chars") or 6000)))
    except ValueError as e:
        return bad_request(e)
    text = (await asyncio.to_thread(sessions.session_output, name))[-n:]
    return web.Response(text=text, content_type="text/markdown")


def _parse_agent_send_body(body: Any, name: str) -> tuple[str, str, bool]:
    if not isinstance(body, dict):
        raise ValueError(
            'the body isn\'t a JSON object like {"text": "...", "from": "HOST/SESSION"}. PowerShell drops the quotes in '
            "curl.exe -d's JSON: use irm -Method Post URL -ContentType 'application/json; charset=utf-8' "
            "-Body (@{text='...'; from=\"HOST/$env:DECK_SESSION_NAME\"} | ConvertTo-Json -Compress)")
    bd = cast(dict[str, Any], body)
    text = str(bd.get("text", "")).strip()
    frm = " ".join(str(bd.get("from") or "").replace("]", ")").split())[:80]
    attach = bool(bd.get("attach"))
    if not text:
        raise ValueError("text is empty")
    if text.startswith("/"):
        raise ValueError("text starts with / (a command): reword it")
    if frm in (name, f"{config.HOST_NAME}/{name}"):
        raise ValueError("that's your own session")
    return text, frm, attach


async def agent_session_send(request: web.Request) -> web.Response:
    name = await _agent_target(request)
    try:
        raw = json.loads((await request.read()).decode("utf-8-sig"))
    except ValueError:
        raw = None
    try:
        text, frm, attach = _parse_agent_send_body(raw, name)
    except ValueError as e:
        return bad_request(e)
    if (await asyncio.to_thread(sessions.session_meta, name)).get("agent") not in agents.AGENTS:
        return bad_request(f"{name} isn't an agent session")
    if not attach and any(s["name"] == name and s["state"] == "needs_you" for s in await _current_sessions(request.app)):
        raise web.HTTPConflict(text=f"{name} is waiting on the user's answer to a question: try again later\n")
    who = f"agent in {frm}" if frm else "another agent"
    if await asyncio.to_thread(sessions.is_chat, name):
        if attach:
            await asyncio.to_thread(sessions.chat_command, name, {"t": "attach", "text": text, "from": who})
            return web.Response(text=f"attached to next message in {name}\n")
        await asyncio.to_thread(sessions.chat_command, name, {"t": "say", "text": text, "from": who, "now": True})
    else:
        if attach:
            return bad_request(f"{name} isn't a chat session (attach requires chat)")
        await sessions.type_line(name, f"[from {who}, not the user] {text}")
    return web.Response(text=f"sent to {name}\n")


def routes() -> list[web.RouteDef]:
    return [
        json_route("GET", "/api/buttons", lambda _b: buttons.load_buttons()),
        json_route("POST", "/api/buttons", buttons.upsert_button),
        json_route("DELETE", "/api/buttons/{id}", lambda b: buttons.delete_button(b["id"])),
        web.post("/api/run/{id}", run_button),
        json_route("POST", "/api/run", run_key),
        web.post("/api/agent", new_agent),
        json_route("POST", "/api/build", build_key),
        json_route("POST", "/api/bug", report_bug),
        json_route("GET", "/api/folders", lambda _b: settings.folders()),
        web.get("/api/sessions/stream", stream),
        web.post("/api/sessions/peer", peer_push),
        web.get("/api/sessions", get_sessions),
        web.delete("/api/sessions/{name}", del_session),
        json_route("GET", "/api/session-trash", lambda _b: session_trash.load()),
        json_route("DELETE", "/api/session-trash", lambda _b: session_trash.clear()),
        json_route("POST", "/api/session-trash/{id}/restore", restore_session),
        json_route("DELETE", "/api/session-trash/{id}", lambda b: session_trash.delete(b["id"])),
        web.post("/api/sessions/{name}/fork", fork_session),
        web.post("/api/sessions/{name}/restart", restart_session),
        web.post("/api/sessions/{name}/swap", swap_session_agent),
        web.post("/api/sessions/{name}/move", move_session),
        web.post("/api/sessions/{name}/rename", rename_session),
        web.put("/api/sessions/{name}/project", project_session),
        web.post("/api/move-in", move_in),
        web.get("/api/sessions/{name}/text", session_text),
        web.get("/api/sessions/{name}/files/{file}", session_file),
        web.post("/api/sessions/{name}/files/{file}/saved", session_file_saved),
        json_route("POST", "/api/shell",
                   lambda b: {"session": sessions.ensure_shell(new=bool(b.get("new")), cwd=str(b.get("cwd") or "").strip())}),
        json_route("GET", "/api/deck-context", lambda _b: {"text": agents.deck_context()}),
        web.get("/api/agent/sessions", agent_sessions),
        web.get("/api/agent/sessions/{name}", agent_session_read),
        web.post("/api/agent/sessions/{name}/send", agent_session_send),
    ]
