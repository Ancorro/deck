"""The live session list: refreshing it, streaming it to pages and pushing it to other hosts."""
import asyncio
import functools
import json
import time
from typing import Any, cast

import aiohttp
from aiohttp import WSMsgType, web

from ..core import auth, config
from ..features import open_sessions, session_info
from ..hosts import host_list, site
from . import host_only, read_json_obj

LIST_EVERY = 1.0
LIST_IDLE = 5.0
PAGE_EVERY = 1.0


def state(app: web.Application) -> dict[str, Any]:
    return cast(dict[str, Any], app["livestate"])


def local(app: web.Application) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], state(app)["sessions"])


async def all_sessions(app: web.Application, local_list: list[dict[str, Any]]) -> dict[str, Any]:
    hosts_list = cast(list[dict[str, Any]], (await asyncio.to_thread(host_list.hosts))["hosts"])
    seen = cast(dict[str, dict[str, Any]], app["peerstate"]["seen"])
    out: list[dict[str, Any]] = [
        {"name": h["name"], "online": True, "sessions": local_list} if h["current"]
        else {"name": h["name"], **seen.get(h["name"], {"online": None, "sessions": []})}
        for h in hosts_list
    ]
    for name in site.nodes(hosts_list):
        if not any(h["name"] == name for h in out) and name != config.HOST_NAME:
            out.append({"name": name, "online": False, "sessions": seen.get(name, {}).get("sessions", [])})
    if not any(h["name"] == config.HOST_NAME for h in out):
        out.insert(0, {"name": config.HOST_NAME, "online": True, "sessions": local_list})
    site_st = await asyncio.to_thread(site.status, hosts_list)
    return {"current": config.HOST_NAME, "hosts": out, "sync": {"rev": site.rev(), "role": site.role()},
            "site": site_st}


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
            got = await loop.run_in_executor(None, functools.partial(session_info.list_sessions, polled=True))
            await loop.run_in_executor(None, open_sessions.record, got)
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
    hosts_info = await asyncio.to_thread(host_list.hosts)
    hosts_list = cast(list[dict[str, Any]], hosts_info["hosts"])
    me = next((str(h["name"]) for h in hosts_list if h["current"]), "")
    peers = [h for h in hosts_list if not h["current"]]
    body = {"host": me, "sessions": got}

    async def one(h: dict[str, Any]) -> None:
        try:
            async with app["peer_http"].post(host_list.peer_url(h, "/api/sessions/peer"), json=body,
                                             headers=auth.host_headers(), allow_redirects=False,
                                             timeout=aiohttp.ClientTimeout(total=4, sock_connect=2)) as r:
                await r.read()
        except (TimeoutError, aiohttp.ClientError, OSError):
            pass

    await asyncio.gather(*map(one, peers))


async def peer_push(request: web.Request) -> web.Response:
    host_only(request)
    body = await read_json_obj(request)
    name = str(body.get("host", ""))
    peers = await asyncio.to_thread(host_list.peers)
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
    payload = json.dumps(await all_sessions(app, local(app)))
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


def routes() -> list[web.AbstractRouteDef]:
    return [
        web.get("/api/sessions/stream", stream),
        web.post("/api/sessions/peer", peer_push),
    ]
