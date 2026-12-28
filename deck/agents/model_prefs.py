"""Saved agent, model, effort and sampling choices: their checks, recent models and model levels."""
import copy
import re
from typing import Any, cast

from ..core import changes, settings, store
from . import agent_catalog, agent_models

SAMPLING: dict[str, tuple[float, float]] = {"temperature": (0.0, 2.0), "top_p": (0.0, 1.0), "top_k": (0, 1000)}
SAMPLING_AGENTS = ("plan", "build")
MODEL_LEVELS = ("weak", "medium", "big")
MAX_RECENT_MODELS = 30
EFFORT_SUFFIX_RE = re.compile(r"-(low|medium|high|xhigh|max)$", re.I)


def workflow_agent() -> str:
    return settings.scalar("workflow_agent") or settings.scalar("agent", settings.DEFAULTS["agent"])


def _merge_effort(cur: dict[str, Any], v: Any) -> dict[str, str]:
    if not isinstance(v, dict):
        raise ValueError("effort must be an object of agent: level")
    eff: dict[str, str] = dict(cur.get("effort") or {})
    for kind, level in cast(dict[str, Any], v).items():
        efforts = agent_models.allowed_efforts(kind)
        if not efforts or level not in ("", *efforts):
            raise ValueError(f"{kind} effort must be one of {efforts}")
        if level:
            eff[kind] = str(level)
        else:
            eff.pop(kind, None)
    return eff


def _merge_model(cur: dict[str, Any], v: Any) -> dict[str, str]:
    if not isinstance(v, dict):
        raise ValueError("model must be an object of agent: model")
    models: dict[str, str] = dict(cur.get("model") or {})
    for kind, model in cast(dict[str, Any], v).items():
        if kind not in agent_catalog.MODEL_ROWS or (model != "" and not agent_catalog.valid_model(kind, model)):
            raise ValueError(f"{kind} model must be a model ID or blank for the agent default")
        if model and kind == "opencode" and ("/" not in str(model) or not all(str(model).split("/", 1))):
            raise ValueError("OpenCode model must use provider/model")
        if model:
            models[kind] = str(model)
        else:
            models.pop(kind, None)
    return models


def _workflow_model(cur: dict[str, Any], v: Any) -> str:
    model = str(v or "").strip()
    kind = str(cur.get("workflow_agent") or "")
    if model and not kind:
        raise ValueError("workflow_model needs a workflow_agent")
    if model and not _valid_recent_model(kind, model):
        raise ValueError(f"workflow_model must be a {kind} model ID or blank")
    return model


def _clean_model_level(level: str, raw_e: Any) -> dict[str, str] | None:
    if raw_e is None:
        return None
    if not isinstance(raw_e, dict):
        raise ValueError(f"{level} model level must be an object or null")
    ed = cast(dict[str, Any], raw_e)
    raw_agent, raw_model, raw_effort = ed.get("agent", ""), ed.get("model", ""), ed.get("effort", "")
    if not all(x is None or isinstance(x, str) for x in (raw_agent, raw_model, raw_effort)):
        raise ValueError(f"{level} model level fields must be strings")
    agent, model, effort = (raw_agent or "").strip(), (raw_model or "").strip(), (raw_effort or "").strip()
    if not agent and not model and not effort:
        return None
    if agent not in agent_catalog.AGENTS:
        raise ValueError(f"{level} agent must be one of {agent_catalog.AGENTS}")
    if model and (not agent_catalog.valid_model(agent, model)
                  or (agent == "opencode" and ("/" not in model or not all(model.split("/", 1))))):
        raise ValueError("OpenCode model must use provider/model" if agent == "opencode"
                         else f"{level} model must be a model ID or blank")
    if effort:
        efforts = agent_models.allowed_efforts(agent, model)
        if not efforts or effort not in efforts:
            raise ValueError(f"{level} {agent} effort must be one of {efforts}")
    return {"agent": agent, **({"model": model} if model else {}), **({"effort": effort} if effort else {})}


def _merge_model_levels(cur: dict[str, Any], v: Any) -> dict[str, dict[str, str]]:
    if not isinstance(v, dict):
        raise ValueError("model_levels must be an object of weak|medium|big: {agent, model, effort?}")
    levels: dict[str, dict[str, str]] = {
        k: dict(cast(dict[str, str], val)) for k, val in cast(dict[str, Any], cur.get("model_levels") or {}).items()
        if k in MODEL_LEVELS and isinstance(val, dict)
    }
    for level, raw_e in cast(dict[Any, Any], v).items():
        if level not in MODEL_LEVELS:
            raise ValueError(f"model level must be one of {MODEL_LEVELS}")
        entry = _clean_model_level(str(level), raw_e)
        if entry:
            levels[str(level)] = entry
        else:
            levels.pop(str(level), None)
    return levels


def resolve_model_level(level: str) -> dict[str, str] | None:
    """Saved {agent, model?, effort?} for a model level ('weak', 'medium', 'big'), or None if unset/invalid."""
    if level not in MODEL_LEVELS:
        return None
    entry = store.as_dict(settings.load_settings().get("model_levels")).get(level)
    try:
        return _clean_model_level(level, entry)
    except ValueError:
        return None


def _clean_samp(k: str, v: Any) -> int | float:
    lo, hi = SAMPLING[k]
    try:
        n = settings.number(v, as_float=k != "top_k")
    except (TypeError, ValueError):
        raise ValueError(f"{k} must be a number") from None
    if not lo <= n <= hi:
        raise ValueError(f"{k} must be from {lo} to {hi}")
    return n


def _merge_sampling(cur: dict[str, Any], v: Any) -> dict[str, dict[str, int | float]]:
    if not isinstance(v, dict) or not all(isinstance(x, dict) for x in cast(dict[str, Any], v).values()):
        raise ValueError("sampling must be an object of agent: {param: number}")
    prev = cast(dict[str, dict[str, int | float]], cur.get("sampling") or {})
    samp: dict[str, dict[str, int | float]] = {a: dict(p) for a, p in prev.items()}
    for agent, params in cast(dict[str, dict[str, Any]], v).items():
        if agent not in SAMPLING_AGENTS:
            raise ValueError(f"sampling agent must be one of {SAMPLING_AGENTS}")
        for k, pv in params.items():
            if k not in SAMPLING:
                raise ValueError(f"sampling setting must be one of {tuple(SAMPLING)}")
            if pv in ("", None):
                samp.get(agent, {}).pop(k, None)
            else:
                samp.setdefault(agent, {})[k] = _clean_samp(k, pv)
    return {a: p for a, p in samp.items() if p}


def _recent_key(agent: str, model: str) -> tuple[str, str]:
    low = model.lower()
    if agent == "agy":
        low = EFFORT_SUFFIX_RE.sub("", low)
    return (agent, low)


def _valid_recent_model(agent: str, model: str) -> bool:
    if agent not in agent_catalog.AGENTS or not agent_catalog.valid_model(agent, model):
        return False
    return agent != "opencode" or ("/" in model and all(model.split("/", 1)))


def _recent_models(_c: dict[str, Any], v: Any) -> list[dict[str, str]]:
    if not isinstance(v, list):
        raise ValueError("recent_models must be a list of {p, m} objects")
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in cast(list[Any], v):
        if not isinstance(item, dict):
            continue
        ed = cast(dict[str, Any], item)
        p, m = str(ed.get("p") or "").strip(), str(ed.get("m") or "").strip()
        if not _valid_recent_model(p, m):
            continue
        key = _recent_key(p, m)
        if key in seen:
            continue
        seen.add(key)
        out.append({"p": p, "m": m})
        if len(out) >= MAX_RECENT_MODELS:
            break
    return out


def _prepend_recent(cur: Any, agent: str, model: str) -> list[dict[str, str]]:
    items = _recent_models({}, cur if isinstance(cur, list) else [])
    key = _recent_key(agent, model)
    return [{"p": agent, "m": model}, *(x for x in items if _recent_key(x["p"], x["m"]) != key)][:MAX_RECENT_MODELS]


def _valid_effort(agent: str, effort: str) -> bool:
    return effort in agent_models.allowed_efforts(agent)


def _apply_last_model(s: dict[str, Any], agent: str, model: str = "", effort: str = "") -> None:
    if not s.get("modellast"):
        return
    s["agent"] = agent
    if model:
        models: dict[str, str] = dict(s.get("model") or {})
        models[agent] = model
        s["model"] = models
    if effort and _valid_effort(agent, effort):
        effs: dict[str, str] = dict(s.get("effort") or {})
        effs[agent] = effort
        s["effort"] = effs
    elif agent == "agy" and model and (m := EFFORT_SUFFIX_RE.search(model)):
        effs = dict(s.get("effort") or {})
        effs["agy"] = m.group(1).lower()
        s["effort"] = effs


def record_model_use(agent: str, model: str = "", *, effort: str = "", set_default: bool = True) -> dict[str, Any]:
    changed = False
    with settings.lock:
        s = settings.load_for_write()
        clean_model = model.strip()
        clean_effort = effort.strip().lower()
        valid_model = bool(clean_model) and _valid_recent_model(agent, clean_model)
        valid_effort = bool(clean_effort) and _valid_effort(agent, clean_effort)
        agent_only = not clean_model and not clean_effort and agent in agent_catalog.AGENTS
        if valid_model or valid_effort or agent_only:
            before = copy.deepcopy(s)
            if valid_model:
                s["recent_models"] = _prepend_recent(s.get("recent_models"), agent, clean_model)
            if set_default:
                _apply_last_model(s, agent, clean_model if valid_model else "", clean_effort if valid_effort else "")
            if s != before:
                s = settings.write_locked(s)
                changed = True
        out = {
            "agent": s.get("agent", settings.DEFAULTS["agent"]),
            "model": dict(s.get("model") or {}),
            "effort": dict(s.get("effort") or {}),
            "recent_models": list(s.get("recent_models") or []),
        }
    if changed:
        changes.saved("settings.json")
    return out


def _reset_workflow_model(s: dict[str, Any], raw: dict[str, Any]) -> None:
    if "workflow_agent" in raw and raw["workflow_agent"] != s.get("workflow_agent", ""):
        s.pop("workflow_model", None)


def _remember_chosen_models(s: dict[str, Any], raw: dict[str, Any], previous: dict[str, Any]) -> None:
    if "recent_models" in raw or not isinstance(raw.get("model"), dict):
        return
    before = cast(dict[str, str], previous.get("model") or {})
    for kind, model in cast(dict[str, Any], raw["model"]).items():
        if isinstance(model, str) and model and model != before.get(kind) and _valid_recent_model(kind, model):
            s["recent_models"] = _prepend_recent(s.get("recent_models"), kind, model)


settings.register(
    agent=settings.choice("agent", lambda: agent_catalog.AGENTS),
    workflow_agent=settings.choice("workflow_agent", lambda: ("", *agent_catalog.AGENTS)),
    workflow_model=_workflow_model, recent_models=_recent_models, effort=_merge_effort, model=_merge_model,
    model_levels=_merge_model_levels, sampling=_merge_sampling,
)
settings.before_save(_reset_workflow_model)
settings.after_checks(_remember_chosen_models)
