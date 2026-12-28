import asyncio
from typing import Any

from aiohttp import web

from ..agents import agent_context, agent_models, agent_programs
from ..core import config, settings, store
from ..features import chrome_window, custom_ui
from ..hosts import host_list, temp_hosts, temp_launch
from . import (
    answer,
    identity,
    json_route,
)


def _agy_orchestrator_split() -> dict[str, str]:
    raw = store.as_dict(store.read_dict(config.CHAT_DIR / ".agy-orchestrator-split.json").get("orchestrator"))
    return {k: v for k in ("planner", "executor") if isinstance((v := raw.get(k)), str) and v}


def _settings_payload() -> dict[str, Any]:
    s = settings.settings()
    return {**s, "fresh": not config.settings_path().exists(),
            "agents": agent_programs.agents_installed(), "agent_specs": agent_models.client_specs(),
            "notesname": config.NOTES.name, "transcribe": bool(config.TRANSCRIBE_URL),
            "custom_uis": custom_ui.listing(), "computer": bool(agent_context.computer_config()),
            "brain": agent_context.brain_ready(), "agy_orchestrator": _agy_orchestrator_split(),
            "temphosts": temp_launch.ready()}


def _this_pc(request: web.Request) -> None:
    if not identity.is_local(request):
        raise web.HTTPForbidden()


async def get_chrome(request: web.Request) -> web.Response:
    _this_pc(request)
    return web.json_response(await asyncio.to_thread(chrome_window.status))


async def chrome_signin(request: web.Request) -> web.Response:
    _this_pc(request)
    return await answer(chrome_window.open_signin)


def routes() -> list[web.AbstractRouteDef]:
    return [
        json_route("GET", "/api/settings", lambda _b: _settings_payload()),
        json_route("PUT", "/api/settings", settings.save_settings),
        json_route("GET", "/api/hosts", lambda _b: host_list.hosts()),
        json_route("POST", "/api/temp-hosts", lambda b: temp_hosts.add(
            str(b.get("name") or ""), str(b.get("iroh") or ""), b.get("expires"), set(host_list.permanent_hosts()),
            until=b.get("until"), spot=b.get("spot") is not False)),
        json_route("POST", "/api/temp-hosts/{name}/extend", lambda b: temp_hosts.extend(b["name"], b.get("hours"))),
        json_route("DELETE", "/api/temp-hosts/{name}", lambda b: temp_hosts.remove(b["name"])),
        json_route("GET", "/api/temp-launch", lambda b: temp_launch.overview(b.get("fresh") == "1")),
        json_route("POST", "/api/temp-launch", lambda b: temp_launch.start(b.get("hours"), keep=b.get("keep") is True)),
        json_route("POST", "/api/temp-launch/{name}/resume", lambda b: temp_launch.resume(b["name"], b.get("hours"))),
        json_route("POST", "/api/temp-launch/{name}/stop", lambda b: temp_launch.power_off(b["name"], set(temp_hosts.live()))),
        json_route("DELETE", "/api/temp-launch/{name}", lambda b: temp_launch.stop(b["name"], set(temp_hosts.live()))),
        web.get("/api/chrome", get_chrome),
        web.post("/api/chrome/signin", chrome_signin),
    ]
