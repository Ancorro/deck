"""Routes for each agent's models and the recently used ones."""
import asyncio

from aiohttp import web

from ..agents import agent_catalog, agent_models, model_prefs
from ..hosts import peer_models
from . import bad_request, read_json_obj


async def all_models(request: web.Request) -> web.Response:
    return web.json_response(await agent_models.all_models_payload(fresh=request.query.get("fresh") == "1"))


async def record_recent_model(request: web.Request) -> web.Response:
    body = await read_json_obj(request)
    agent = str(body.get("agent") or "").strip()
    model = str(body.get("model") or "").strip()
    effort = str(body.get("effort") or "").strip().lower()
    if agent not in agent_catalog.AGENTS:
        return bad_request("valid agent is required")
    if model:
        if not agent_catalog.valid_model(agent, model):
            return bad_request("valid agent and model are required")
        if agent == "opencode" and ("/" not in model or not all(model.split("/", 1))):
            return bad_request("OpenCode model must use provider/model")
    if effort and effort not in agent_models.allowed_efforts(agent):
        return bad_request(f"invalid effort for {agent}: {effort}")
    set_default = bool(body.get("set_default", True))
    return web.json_response(
        await asyncio.to_thread(model_prefs.record_model_use, agent, model, effort=effort, set_default=set_default)
    )


async def one_agent(request: web.Request) -> web.Response:
    payload, status = await peer_models.agent_models_payload(
        request.match_info["kind"], request.app["peer_http"], here=request.query.get("here") == "1",
    )
    return web.json_response(payload, status=status)


def routes() -> list[web.AbstractRouteDef]:
    return [
        web.get("/api/models", all_models),
        web.post("/api/models/recent", record_recent_model),
        web.get("/api/models/{kind}", one_agent),
    ]
