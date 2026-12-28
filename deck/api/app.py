import asyncio

import aiohttp
from aiohttp import web

from ..features import alerts, plugin_runtime
from ..hosts import host_list, linked_hosts, temp_launch
from ..hosts import links as linked_pcs
from ..hosts import site as site_state
from . import (
    access,
    assets,
    custom_ui,
    git,
    host,
    host_links,
    live,
    logins,
    mirror,
    models,
    plugins,
    screen,
    sessions,
    shelf,
    site_peers,
    terminal,
    transcribe,
    update,
    web_proxy,
)

ROUTE_MODULES = (live, sessions, site_peers, shelf, git, web_proxy, transcribe, screen, host, host_links, models, logins,
                 update, assets, terminal, plugins, custom_ui, access, mirror)


def make_app(*, self_mirror_port: int = 0) -> web.Application:
    app = web.Application(middlewares=[mirror.guard, access.origin_guard, access.auth_guard, access.site_forward,
                                       access.revalidate],
                          client_max_size=32 * 1024 * 1024)
    app["origins"] = access.allowed_origins()
    app["self_mirror_port"] = self_mirror_port
    mirror.set_self_mirror_port(self_mirror_port)
    app.add_routes([r for m in ROUTE_MODULES for r in m.routes()])

    async def start(app: web.Application) -> None:
        loop = asyncio.get_running_loop()
        app["peer_http"] = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(resolver=linked_hosts.SafePeerResolver()),
            cookie_jar=aiohttp.DummyCookieJar(),
            trace_configs=[linked_hosts.no_redirect_trace()],
        )
        app["peerstate"] = {"wanted": 0.0, "seen": {}, "pushed": {}, "changed": 0.0}
        app["livestate"] = {"sessions": [], "key": "", "version": 0, "ready": asyncio.Event(),
                            "poke": asyncio.Event(), "notify": asyncio.Event(),
                            "subscribers": set(), "stream_cache": None, "clients": 0, "wanted": 0.0}
        app["phonestate"] = {"seen": None, "lock": asyncio.Lock()}
        app["vncstate"] = {"streams": 0, "idle": float("inf"), "lock": asyncio.Lock()}
        app["sttstate"] = {"started": None, "lock": asyncio.Lock()}
        app["bg_tasks"] = {loop.create_task(asyncio.to_thread(update.running_commit))}
        for _t in app["bg_tasks"]:
            _t.add_done_callback(app["bg_tasks"].discard)
        app["tasks"] = [loop.create_task(t) for t in (
            live.list_loop(app),
            alerts.watch(app),
            site_peers.peers_loop(app),
            site_state.loop(app),
            linked_pcs.loop(app, host_list.inventory),
            screen.phone_idle_loop(app),
            screen.vnc_idle_loop(app),
            plugin_runtime.idle_loop(app),
            temp_launch.reap_loop(app),
        )]

    async def stop(app: web.Application) -> None:
        bg = list(app.get("bg_tasks") or ())
        for t in [*app["tasks"], *bg]:
            t.cancel()
        await asyncio.gather(*app["tasks"], *bg, return_exceptions=True)
        await plugin_runtime.stop_all()
        await linked_pcs.stop_all()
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
