"""The models each agent offers on this host, remembered between starts."""
# ruff: noqa: E501
import asyncio
import json
import subprocess
import time
from pathlib import Path
from typing import Any, cast

from ..bridge import codex as bridge_codex
from ..bridge import util as bridge_util
from ..core import config, store
from . import agent_catalog, agent_programs


def _model_row(kind: agent_catalog.AgentKind, line: str) -> dict[str, str] | None:
    cols = line.split("\t") if kind == "agy" else line.split()
    if kind == "pi":
        if len(cols) < 2 or cols[0] == "provider":
            return None
        cols = [f"{cols[0]}/{cols[1]}"]
    mid = cols[0].strip() if cols else ""
    if not agent_catalog.valid_model(kind, mid) or (kind in ("opencode", "pi") and "/" not in mid):
        return None
    return {"model": mid, "displayName": cols[1].strip() if len(cols) > 1 else mid}


def _claude_label(model: str) -> str:
    family, *version = model.removeprefix("claude-").split("-")
    return f"{family.capitalize()} {'.'.join(version)}".strip()


def _claude_live_rows(argv0: list[str]) -> list[dict[str, str]]:
    """Claude Code's own picker rows, read from its startup answer (no prompt is sent)."""
    ask = json.dumps({"type": "control_request", "request_id": "models", "request": {"subtype": "initialize"}})
    try:
        out = subprocess.run([*argv0, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                              "--no-session-persistence", "--strict-mcp-config", "--settings", '{"disableAllHooks":true}'],
                             input=ask + "\n", capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=30, **config.OWN_CONSOLE).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    for line in out.splitlines():
        try:
            row = json.loads(line)
            if row.get("type") == "control_response":
                return [{"model": str(m["value"]), "id": str(m.get("resolvedModel") or "")}
                        for m in row["response"]["response"]["models"]
                        if m["value"] != "default" and agent_catalog.valid_model("claude", m["value"])]
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return []


def claude_models(argv0: list[str] | None = None) -> list[dict[str, str]]:
    """Every Claude model: an alias carries the version it runs now; other versions follow by full ID."""
    if argv0 is None:
        try:
            argv0 = bridge_util.resolve("claude")
        except SystemExit:
            argv0 = []
    live = _claude_live_rows(argv0) if argv0 else []
    ids = {r["model"]: r["id"] for r in live}
    aliases = [m for m in agent_catalog.CLAUDE_MODELS if not m.startswith("claude-")]
    current = [m for m in aliases if m in ids] if live else aliases
    current += [m for m in ids if m not in current]
    shown = {*current, *ids.values()}
    return [{"model": m, "displayName": _claude_label(i if (i := ids.get(m, "")).startswith("claude-") else m)}
            for m in (*current, *(m for m in agent_catalog.CLAUDE_MODELS if m not in aliases and m not in shown))]


def cli_models(kind: agent_catalog.AgentKind, argv0: list[str] | None = None) -> list[dict[str, str]] | None:
    s = agent_catalog.SPECS[kind]
    if kind == "claude":
        return claude_models(argv0)
    if not s.model_list:
        return None
    if argv0 is None:
        try:
            argv0 = bridge_util.resolve(kind)
        except SystemExit:
            return None
    try:
        out = subprocess.run([*argv0, *s.model_list], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=30, stdin=subprocess.DEVNULL, **config.OWN_CONSOLE).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return [r for line in out.splitlines() if (r := _model_row(kind, line))] or None


model_cache: dict[str, tuple[float, list[dict[str, Any]], str]] = {}
_models_empty_at: dict[str, float] = {}
_models_inflight: dict[str, asyncio.Task[list[dict[str, Any]]]] = {}
_models_disk_loaded: Path | None = None
MODELS_TTL = 1800.0
MODELS_EMPTY_TTL = 300.0


async def local_models(kind: str) -> list[dict[str, Any]] | None:
    if kind == "codex":
        raw = await asyncio.to_thread(cast(Any, bridge_codex).live_models, [])
        data = cast(list[Any], cast(dict[str, Any], raw).get("data") or []) if isinstance(raw, dict) else []
        return [cast(dict[str, Any], m) for m in data if isinstance(m, dict) and not cast(dict[str, Any], m).get("hidden")] or None
    s = agent_catalog.spec(kind)
    return await asyncio.to_thread(cli_models, s.id) if s else None


def load_model_cache() -> None:
    global _models_disk_loaded
    path = config.DATA / "models_cache.json"
    if _models_disk_loaded == path:
        return
    _models_disk_loaded = path
    for kind, entry in store.read_dict(path).items():
        if kind in model_cache or not isinstance(entry, dict):
            continue
        ed = cast(dict[str, Any], entry)
        ts, data = ed.get("at"), ed.get("data")
        if isinstance(ts, (int, float)) and isinstance(data, list) and data:
            model_cache[kind] = (float(ts), cast(list[dict[str, Any]], data), str(ed.get("host") or config.HOST_NAME))


def save_model_cache() -> None:
    payload = {k: {"at": ts, "data": d, "host": h} for k, (ts, d, h) in list(model_cache.items()) if d}
    try:
        store.write_json(config.DATA / "models_cache.json", payload, indent=None, trailing_newline=False)
    except OSError:
        return


def _refresh_local_models(kind: str) -> asyncio.Task[list[dict[str, Any]]]:
    task = _models_inflight.get(kind)
    if task and not task.done():
        return task

    async def _run() -> list[dict[str, Any]]:
        try:
            data = await local_models(kind) or []
            now = time.time()
            if data:
                model_cache[kind] = (now, data, config.HOST_NAME)
                _models_empty_at.pop(kind, None)
                await asyncio.to_thread(save_model_cache)
            else:
                _models_empty_at[kind] = now
            return data
        finally:
            if _models_inflight.get(kind) is task:
                _models_inflight.pop(kind, None)

    task = asyncio.create_task(_run())
    _models_inflight[kind] = task
    return task


def _entry_efforts(entry: dict[str, Any]) -> tuple[str, ...]:
    raw = entry.get("supportedReasoningEfforts")
    if not isinstance(raw, list):
        return ()
    out: list[str] = []
    for item in store.dict_list(raw):
        val = str(item.get("reasoningEffort") or "").strip().lower()
        if val and val not in out:
            out.append(val)
    return tuple(out)


def catalog_efforts(kind: str, model: str = "") -> tuple[str, ...]:
    """Reasoning efforts advertised by the cached model catalog for `kind`, or one `model`."""
    load_model_cache()
    hit = model_cache.get(kind)
    if not hit:
        return ()
    entries = hit[1]
    if model:
        low = model.strip().lower()
        for entry in entries:
            if str(entry.get("model") or "").strip().lower() == low:
                return _entry_efforts(entry)
        return ()
    seen: list[str] = []
    for entry in entries:
        for eff in _entry_efforts(entry):
            if eff not in seen:
                seen.append(eff)
    return tuple(seen)


def allowed_efforts(kind: str, model: str = "") -> tuple[str, ...]:
    """Accepted effort levels for `kind`, narrowed to `model` when the catalog lists its levels."""
    sp = agent_catalog.spec(kind)
    if not sp or not sp.efforts:
        return ()
    if model and (by_model := catalog_efforts(kind, model)):
        return by_model
    extra = [e for e in catalog_efforts(kind) if e not in sp.efforts]
    return (*sp.efforts, *extra) if extra else sp.efforts


def client_specs() -> list[dict[str, Any]]:
    rows = agent_catalog.client_specs()
    for row in rows:
        if effs := allowed_efforts(str(row["id"])):
            row["effort"] = list(effs)
    return rows


async def all_models_payload(*, fresh: bool = False) -> dict[str, Any]:
    load_model_cache()
    installed = await asyncio.to_thread(agent_programs.agents_installed)
    now = time.time()

    async def load_one(kind: str) -> dict[str, Any]:
        sp = agent_catalog.SPECS[cast(agent_catalog.AgentKind, kind)]
        hit = model_cache.get(kind)
        if not fresh and hit:
            data = hit[1]
            if now - hit[0] >= MODELS_TTL:
                _refresh_local_models(kind)
        elif not fresh and (now - _models_empty_at.get(kind, 0.0) < MODELS_EMPTY_TTL):
            data = []
        else:
            data = await _refresh_local_models(kind)
        return {"id": kind, "name": sp.name, "glyph": sp.glyph, "models": data}

    return {"providers": list(await asyncio.gather(*(load_one(k) for k in installed)))}
