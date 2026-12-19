"""The aiohttp application: middlewares, every route module, and the background loops."""
import asyncio

import aiohttp
from aiohttp import web

from .. import alerts
from .. import links as linked_pcs
from .. import plugins as plugin_mgr
from .. import screen as screen_mod
from .. import site as site_state
from . import access, git, host, plugins, sessions, shelf_board, site_peers, terminal, transcribe, web_proxy

# Register `transcribe` before `terminal` so literal `/ws/transcribe` is never shadowed by `/ws/{name}` on aiohttp 3.8.x.
ROUTE_MODULES = (sessions, site_state, site_peers, shelf_board, git, web_proxy, transcribe, screen_mod, host, terminal,
                 plugins, access)


def make_app() -> web.Application:
    app = web.Application(middlewares=[access.origin_guard, access.auth_guard, access.site_forward, access.revalidate],
                          client_max_size=32 * 1024 * 1024)
    app["origins"] = access.allowed_origins()
    app.add_routes([r for m in ROUTE_MODULES for r in m.routes()])

    async def start(app: web.Application) -> None:
        loop = asyncio.get_running_loop()
        app["peer_http"] = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
        app["peerstate"] = {"wanted": 0.0, "seen": {}, "pushed": {}, "changed": 0.0}
        app["livestate"] = {"sessions": [], "key": "", "version": 0, "ready": asyncio.Event(),
                            "poke": asyncio.Event(), "notify": asyncio.Event(), "clients": 0, "wanted": 0.0}
        app["phonestate"] = {"seen": None, "lock": asyncio.Lock()}
        app["vncstate"] = {"streams": 0, "idle": float("inf"), "lock": asyncio.Lock()}
        app["sttstate"] = {"started": None, "lock": asyncio.Lock()}
        app["bg_tasks"] = {loop.create_task(asyncio.to_thread(host.running_commit))}
        for _t in app["bg_tasks"]:
            _t.add_done_callback(app["bg_tasks"].discard)
        app["tasks"] = [loop.create_task(t) for t in (
            sessions.list_loop(app),
            alerts.watch(app),
            site_peers.peers_loop(app),
            site_state.loop(app),
            linked_pcs.loop(app),
            screen_mod.phone_idle_loop(app),
            screen_mod.vnc_idle_loop(app),
            plugin_mgr.idle_loop(app),
        )]

    async def stop(app: web.Application) -> None:
        bg = list(app.get("bg_tasks") or ())
        for t in [*app["tasks"], *bg]:
            t.cancel()
        await asyncio.gather(*app["tasks"], *bg, return_exceptions=True)
        await plugin_mgr.stop_all()
        linked_pcs.stop_all()
        await app["peer_http"].close()

    async def first_list(app: web.Application) -> None:
        try:
            await asyncio.wait_for(app["livestate"]["ready"].wait(), 10)
        except TimeoutError:
            pass

    app.on_startup.append(start)
    app.on_startup.append(first_list)
    app.on_cleanup.append(stop)
    return app
