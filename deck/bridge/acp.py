import importlib
import json
import os
import re
import shlex
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from . import util
from .adapter import JsonRpcAdapter, Side, btw_prompt, fuzzy, read_text
from .bridge import GOAL_SET, Bridge
from .protocol import Abort, Answer, Command, Json, Rename, Say, text_block, tool_block
from .util import WINDOWS

EFFORT_SUFFIX_RE = re.compile(r"^(.*)-(low|medium|high|xhigh|max|ultra|persistent)$", re.I)


def fuzzy_models(query: str, models: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return fuzzy(query, models, lambda name, _: name, lambda _, mid: mid)


def split_cmd(cmd: str) -> list[str]:
    cmd = cmd.strip()
    if not cmd:
        return []
    parts = shlex.split(cmd, posix=not WINDOWS)
    return [p[1:-1] if WINDOWS and len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'") else p for p in parts]


def _safe_path(cwd: str, raw_path: str) -> Path:
    base, p = Path(cwd).resolve(), Path(raw_path)
    target = p.resolve() if p.is_absolute() else (base / p).resolve()
    if target != base and not target.is_relative_to(base):
        raise PermissionError(f"path outside workspace: {raw_path}")
    return target


def _is_custom_answer_prop(key: str, prop: Json, props: Json) -> bool:
    if key.endswith(("_other", "_note")) or (key.endswith("_custom") and key.removesuffix("_custom") in props):
        return True
    meta = util.obj(prop.get("_meta"))
    air = util.obj(util.obj(meta.get("jetbrains")).get("air"))
    return bool(meta.get("_askUserQuestionCustomAnswer") or air.get("customAnswer"))


def _question_text(key: str, prop: Json, other_key: str, message: str) -> str:
    """Claude puts a short header in `title` and the question in `description`, or in the form's message when alone."""
    if other_key.endswith("_custom") and (text := str(prop.get("description") or message)):
        return text
    return str(prop.get("title") or prop.get("description") or key)


def _parse_elicitation(schema: Json, message: str = "") -> list[Json]:
    props = util.obj(schema.get("properties"))
    out: list[Json] = []
    for key, raw_prop in props.items():
        if not (prop := util.obj(raw_prop)) or _is_custom_answer_prop(key, prop, props):
            continue
        other_key = next((cand for cand in (f"{key}_other", f"{key}_note", f"{key}_custom") if cand in props), "")
        is_multi = prop.get("type") == "array" and isinstance(prop.get("items"), dict)
        src = util.obj(prop.get("items")) if is_multi else prop
        choices = [c for raw in util.arr(src.get("anyOf") or src.get("oneOf")) if (c := util.obj(raw))]
        cmap = {str(c.get("title") or c.get("const")): c.get("const", c.get("title")) for c in choices}
        by_name = {str(c.get("title") or c.get("const")): str(c.get("description") or "") for c in choices}
        hints = [by_name[name] for name in cmap]
        out.append({"key": key, "other_key": other_key, "question": _question_text(key, prop, other_key, message),
                    "options": list(cmap), "hints": hints if any(hints) else None,
                    "multi": is_multi, "other": bool(other_key) or (not is_multi and not cmap),
                    "map": cmap})
    return out


def _tool_meta_output(u: Json, prev_out: str) -> str:
    meta = util.obj(u.get("_meta"))
    if (delta := util.obj(meta.get("terminal_output_delta")).get("data")) is not None:
        return util.clip(prev_out + str(delta))
    if (full := util.obj(meta.get("terminal_output")).get("data")) is not None:
        return util.clip(str(full))
    return prev_out


def _elicitation_content(specs: list[Json], answers: list[list[str]]) -> Json:
    content: Json = {}
    for spec, ans in zip(specs, answers):
        cmap = util.obj(spec["map"])
        if spec["multi"]:
            if picked := [cmap[x] for x in ans if x in cmap]:
                content[spec["key"]] = picked
            if (extra := [x for x in ans if x not in cmap]) and spec["other_key"]:
                content[spec["other_key"]] = ", ".join(extra)
        elif val := (ans[0] if ans else ""):
            k = spec["key"] if val in cmap or not spec["other_key"] else spec["other_key"]
            content[k] = cmap.get(val, val)
    return content


def unwrap_mcp_call(name: str, args: Json) -> tuple[str, Json]:
    def pick(*ks: str) -> Any:
        return next((args[k] for k in ks if args.get(k) is not None), None)

    tool = str(pick("ToolName", "toolName", "tool_name") or "").strip()
    if name != "call_mcp_tool" or not tool:
        return name, args
    server = str(pick("ServerName", "serverName", "server_name") or "").strip()
    inner = pick("Arguments", "arguments")
    if isinstance(inner, str):
        try:
            inner = json.loads(inner)
        except ValueError:
            pass
    return (f"{server}.{tool}" if server else tool), (
        util.obj(inner) if isinstance(inner, dict) else {} if inner is None else {"value": inner})


def _permission_prompt(tc: Json) -> str:
    name, args = unwrap_mcp_call(str(tc.get("name") or tc.get("kind") or ""), util.obj(tc.get("rawInput") or tc.get("args")))
    title = str(tc.get("title") or "")
    detail = str(args.get("CommandLine") or args.get("Path") or args.get("Url") or "")
    if len(edits := util.arr(args.get("Edits") or args.get("edits"))) > 1:
        detail = f"{detail or title} ({len(edits)} edits)"
    return f"Allow {name}? {detail or title or name}".strip() if name else (title or "Allow tool action?")


def _format_quota_pools(pools: list[Any]) -> list[str]:
    chips: list[str] = []
    for raw_pool in pools:
        pool = util.obj(raw_pool)
        pid = str(pool.get("poolId") or "")
        if pid in ("credits", "extra_usage"):
            continue
        meters = [util.obj(m) for m in util.arr(pool.get("meters"))]
        for m in meters:
            if m.get("usedPercent") is None:
                continue
            try:
                pct = round(float(m["usedPercent"]))
            except (TypeError, ValueError):
                continue
            win = str(m.get("window") or "")
            lbl = {"PT5H": "5h", "P7D": "wk"}.get(win, str(m.get("label") or m.get("meterId") or pid))
            chips.append(util.limit_chip(f"{lbl} {pct}% used", m.get("resetsAt")))
        if chips:
            break
    return chips


class Acp(JsonRpcAdapter):
    YOLO = "--yolo"
    YOLO_MODE = ""

    ALLOW_ALL_LABEL = "Allow all for session"
    DEFAULT_LABEL = "ACP"
    QUOTA_CACHE = ""
    STRIP_TOOL_HEADERS = False
    REQUIRE_FORK_CAP = True
    goal = ""
    CLIENT_CAPS: Json = {"fs": {"readTextFile": True, "writeTextFile": True}, "elicitation": {"form": {}}}

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str) -> None:
        super().__init__(b, args, resume, cwd)
        self.session_id = self.b.prev_resume if self.resume else ""
        default_model = self.flag("--model")
        self.model = str(self.b.prefs.get("model") or default_model)
        self.effort = str(self.b.prefs.get("effort") or self.flag("--effort") or "")
        self.mode = str(self.b.prefs.get("mode") or "")
        self.yolo = True if self.mode == "yolo" else self.yolo
        self.allow_all = False
        self.cmd_str = self.flag("--acp-cmd") or os.environ.get("DECK_ACP_CMD", "").strip()
        self.instructions = read_text(self.flag("--deck-context")).strip()
        self.mcp_servers: list[Json] = [
            *util.load_mcp_servers(self.flag("--mcp-config")),
            *util.load_mcp_servers(self.flag("--computer-mcp")),
        ]
        self.context_sent = bool(self.resume and self.session_id)
        self.ready = self.replaying = False
        self.qlock = threading.RLock()
        self.queue: list[str] = []
        self.asks: dict[str, tuple[Any, dict[str, Any]]] = {}
        self.capabilities: Json = {}
        self.config_options: dict[str, Json] = {}
        self.available_models: list[tuple[str, str]] = []
        self.available_modes: list[tuple[str, str]] = []
        self.current_model = self.current_mode = ""
        self.active_turns = self.seq = self.tool_seq = self.steps_turn = 0
        self.cur_kind = self.cur_key = self.cur_buf = self.user_buf = ""
        self.tools: dict[str, Json] = {}
        self.ctx_used: int | None = None
        self.ctx_size: int | None = None
        self.cost_usd: float | None = None
        self._effort_cfg_id = "thought_level"
        self.steering_supported = False
        self.quota_chips: list[str] = []
        self._quota_at = self._quota_ts = 0.0
        self._quota_cache = util.JsonCache(self.b.out_path.parent / self.QUOTA_CACHE) if self.QUOTA_CACHE else None
        self._btw_conv_ids: set[str] = set()
        self._shown_first = ""
        self._resume_failed = False
        self._mode_sync_error = ""
        self._want_effort = ""

    def spawn(self) -> None:
        parts = split_cmd(self.cmd_str)
        if not parts:
            raise SystemExit("No ACP agent command configured (Settings → General → Advanced → ACP agent command)")
        exe = shutil.which(parts[0]) or (parts[0] if Path(parts[0]).is_file() else "")
        if not exe:
            raise SystemExit(f"ACP agent binary not found: {parts[0]}")
        self.start([exe, *parts[1:], *self.args])

    def _session_meta(self) -> Json:
        return {}

    def _has_system_prompt_cap(self) -> bool:
        return "systemPrompt" in util.obj(self.capabilities.get("sessionCapabilities"))

    def _wrap_prompt(self, text: str) -> str:
        if not self.context_sent:
            self.context_sent = True
            if self.instructions and not self._has_system_prompt_cap():
                return f"<deck_context>\n{self.instructions}\n</deck_context>\n\n{text}"
        return text

    def _apply_quota(self, res: Any) -> None:
        chips = _format_quota_pools(util.arr(util.obj(res).get("pools")))
        if not chips:
            return
        self.quota_chips = chips
        self._quota_at = self._quota_ts = time.time()
        if self._quota_cache is not None:
            self._quota_cache.save({"ts": self._quota_ts, "chips": chips})
        self.bar()

    def fetch_quota(self, *, force: bool = False) -> None:
        if "quota" not in self.capabilities:
            return
        now = time.time()
        if not force and now - self._quota_at < 60.0:
            return
        self._quota_at = now
        self.request("quota/status", {}, self._apply_quota, lambda _: None)

    def bar(self) -> None:
        if self._quota_cache is not None:
            cached = self._quota_cache.load()
            if (ts := float(cached.get("ts") or 0.0)) > self._quota_ts and (raw := util.arr(cached.get("chips"))):
                self._quota_ts, self._quota_at = ts, max(self._quota_at, ts)
                self.quota_chips = [str(c) for c in raw]
        parts = split_cmd(self.cmd_str)
        fallback = Path(parts[0]).stem if parts else self.DEFAULT_LABEL
        items: list[str] = [self.model or fallback]
        if self.effort:
            items.append(self.effort)
        if self.ctx_size and self.ctx_used is not None:
            items.append(f"Context {round(100 * self.ctx_used / self.ctx_size)}% used")
        if self.cost_usd is not None and self.cost_usd >= 0.005:
            items.append(f"${self.cost_usd:.2f}")
        items.extend(self.quota_chips)
        if self.goal:
            items.append(self.goal)
        self.b.bar(*items, mode=self._display_mode())

    def _display_mode(self) -> str:
        actual = self.current_mode
        if self.YOLO_MODE and actual:
            mode = "yolo" if actual == self.YOLO_MODE or self.yolo else actual
        elif self.yolo:
            mode = "yolo"
        else:
            mode = actual or self.mode or "ask"
        return "ask" if mode == "default" else mode

    def _sync_actual_mode(self, mode_id: str) -> None:
        self.current_mode = mode_id
        if self.YOLO_MODE and mode_id:
            self.mode = mode_id
            self.yolo = mode_id == self.YOLO_MODE

    def set_goal(self, goal: Any) -> None:
        if isinstance(goal, dict):
            goal = cast(dict[str, Any], goal)
            status = str(goal.get("status") or "")
            if status == "complete" and self.goal:
                self.b.note("Goal met")
            if not goal or status == "complete":
                text = ""
            else:
                obj = str(goal.get("objective") or "").strip()
                st = "" if status in ("", "active") else f" {status}"
                text = f"Goal{st}: {obj[:60]}{'…' if len(obj) > 60 else ''}" if obj else ""
        else:
            s = str(goal or "").strip()
            text = f"Goal: {s[:60]}{'…' if len(s) > 60 else ''}" if s else ""
        if text != self.goal:
            self.goal = text
            self.bar()

    def slash_compact(self, arg: str) -> None:
        if self.busy:
            self.b.note("Stop the current turn before compacting")
        elif not self.ready or not self.session_id:
            self.b.note("Nothing to compact yet")
        else:
            self.b.note("Compacting the conversation…")
            self._send_prompt(f"/compact {arg}".strip(), show_user=False)

    def _init_acp(self) -> None:
        with self.qlock:
            self.ready, self.active_turns = False, 0
            self.asks.clear()
        self.request("initialize", {"protocolVersion": 1, "clientCapabilities": self.CLIENT_CAPS,
                                    "clientInfo": {"name": "deck", "version": "1.0"}},
                     self._on_init, self._on_init_err)

    def _on_init_err(self, err: Json) -> None:
        self.b.note(f"ACP initialize failed: {err.get('message', err)}", err=True)
        self.working(False)

    def run(self, first: str) -> int:
        if first:
            with self.qlock:
                self.queue.append(first)
        if self.p is None:
            self.spawn()
        self.bar()
        if first.strip() and not first.strip().startswith("/"):
            self._shown_first = first
            self.steps_turn += 1
            self.b.steps([])
            self.b.user(first)
            self.working(True)
        self._init_acp()
        while True:
            code = self.pump(self.event)
            if not self.restarting:
                return code
            self.restarting = False
            self._flush_cur()
            self.working(False)
            self.b.new_log()
            self.resume = bool(self.session_id)
            self.spawn()
            self._init_acp()

    def _open_session(self, load: bool) -> None:
        self.replaying = load
        method = "session/load" if load else "session/new"
        sp = ({"systemPrompt": {"mode": "append", "content": [{"type": "text", "text": self.instructions}]}}
              if self.instructions and self._has_system_prompt_cap() else {})
        params: Json = {"cwd": self.cwd, "mcpServers": self.mcp_servers, **sp, **self._session_meta(),
                        **({"sessionId": self.session_id} if load else {})}
        self.request(method, params, self.session_ready, self._on_session_err)

    def _on_init(self, res: Any) -> None:
        data = util.obj(res)
        self.capabilities = util.obj(data.get("agentCapabilities"))
        self.steering_supported = bool(util.obj(util.obj(data.get("_meta")).get("steering")).get("supported"))
        if self.resume and not self.session_id and (convs := self.conversations()):
            self.session_id = convs[0][1]
        can_load = not self.REQUIRE_FORK_CAP or bool(self.capabilities.get("loadSession"))
        if self.resume and self.session_id and not can_load:
            self._fail_resume("agent does not support resuming sessions", can_retry=False)
            return
        self._open_session(bool(self.resume and self.session_id and can_load))

    def _fail_resume(self, msg: str, *, can_retry: bool) -> None:
        failed_sid = self.session_id
        self._resume_failed = True
        with self.qlock:
            dropped, self.queue = self.queue, []
        self._shown_first = ""
        if dropped:
            self.b.clear_waiting()
        self.working(False)
        extra = (f" Did not send {len(dropped)} queued message(s) without prior context."
                 if dropped else "")
        self.b.note(f"Couldn't resume previous conversation ({msg}).{extra}", err=True)
        opts: list[tuple[str, str]] = [("Retry resume", "retry")] if (can_retry and failed_sid) else []
        opts.append(("Start new conversation", "new"))

        def choose(action: str) -> None:
            self._resume_failed = False
            if action == "retry" and failed_sid:
                self.session_id, self.resume, self.context_sent = failed_sid, True, True
                self._open_session(True)
            else:
                self.session_id, self.resume, self.context_sent = "", False, False
                self._open_session(False)

        self.pick("Previous conversation could not be resumed:", opts, choose)

    def _on_session_err(self, err: Json) -> None:
        self.replaying = False
        self._flush_user()
        self._flush_cur()
        msg = str(err.get("message") or "Failed to start ACP session")
        if self.resume and self.session_id:
            self._fail_resume(msg, can_retry=True)
            return
        with self.qlock:
            self.queue.clear()
        self._shown_first = ""
        self.b.clear_waiting()
        self.working(False)
        self.b.note(msg, err=True)
        self.b.state("failed")

    def _apply_one_option(self, opt: Json) -> str:
        if not (oid := str(opt.get("id") or "")):
            return ""
        self.config_options[oid] = opt
        val = str(opt.get("currentValue") or "")
        if oid == "model":
            if val:
                self.model = val
            if items := util.arr(opt.get("options")):
                self.available_models = [(str(o.get("name") or o.get("value")), str(o.get("value")))
                                         for o in map(util.obj, items) if o.get("value")]
        elif opt.get("category") == "thought_level" or oid in ("thought_level", "effort", "reasoning_effort"):
            self._effort_cfg_id = oid
            if val:
                self.effort = val
        elif oid == "mode" and val:
            if self.ready:
                self._sync_actual_mode(val)
            else:
                self.current_mode = val
        return oid

    def _apply_config_options(self, opts: list[Any]) -> None:
        seen = {oid for opt in map(util.obj, opts) if (oid := self._apply_one_option(opt))}
        for old_id in [k for k in self.config_options if seen and k not in seen]:
            self.config_options.pop(old_id, None)
            if old_id == self._effort_cfg_id:
                self.effort = ""

    def _on_config_reply(self, res: Any) -> None:
        if isinstance(res, dict):
            self._apply_config_options(util.arr(util.obj(res).get("configOptions")))
            self.bar()

    def _desired_mode(self) -> str:
        return self.mode if self.mode and self.mode != "yolo" and any(c == self.mode for _, c in self.available_modes) else ""

    def _on_pref_mode_err(self, target: str, err: Json) -> None:
        if self.current_mode:
            self._sync_actual_mode(self.current_mode)
        elif not self.yolo:
            self.mode = ""
        actual = self._display_mode()
        self._mode_sync_error = f"Couldn't switch mode to {target} ({err.get('message', err)}); still in {actual}"

    def _on_pref_model_err(self, target: str, err: Json) -> None:
        if self.model == target:
            self.model = self.current_model
            self.b.pref(model=self.model)
        self.b.note(f"Couldn't set model to {target}: {err.get('message', err)}", err=True)

    def _normalize_startup_model_effort(self, want_effort: str) -> str:
        live_ids = {mid for _, mid in self.available_models}
        if live_ids and self.model and self.model not in live_ids:
            base, maybe_eff = self.split_model_effort(self.model)
            if maybe_eff and base in live_ids:
                self.model = base
                want_effort = want_effort or maybe_eff
        if not want_effort and (m := EFFORT_SUFFIX_RE.match(self.model)):
            want_effort = m.group(2).lower()
        if want_effort:
            self.effort = want_effort
        return want_effort

    def _model_pref_call(self) -> tuple[str, Json, Callable[[Any], object], Callable[[Json], object] | None] | None:
        sid = self.session_id
        if not sid or not self.model:
            return None
        if "model" in self.config_options:
            if self.model != str(self.config_options["model"].get("currentValue") or ""):
                return ("session/set_config_option", {"sessionId": sid, "configId": "model", "value": self.model},
                        self._on_config_reply, None)
            return None
        if self.model != self.current_model and (
                not self.available_models or any(m == self.model for _, m in self.available_models)):
            return ("session/set_model", {"sessionId": sid, "modelId": self.model},
                    lambda _r, target=self.model: setattr(self, "current_model", target),
                    lambda e, target=self.model: self._on_pref_model_err(target, e))
        return None

    def _tail_pref_calls(
        self, want_e: str,
    ) -> list[tuple[str, Json, Callable[[Any], object], Callable[[Json], object] | None]]:
        if not self.session_id:
            return []
        calls: list[tuple[str, Json, Callable[[Any], object], Callable[[Json], object] | None]] = []
        sid, ecid = self.session_id, self._effort_cfg_id
        if ecid in self.config_options:
            cur_e = str(self.config_options[ecid].get("currentValue") or "")
            avail = {str(o.get("value")) for o in map(util.obj, util.arr(self.config_options[ecid].get("options")))}
            if want_e and want_e != cur_e and (not avail or want_e in avail):
                calls.append(("session/set_config_option", {"sessionId": sid, "configId": ecid, "value": want_e},
                              self._on_config_reply, None))
            elif avail and want_e and want_e not in avail:
                self.effort = cur_e
        if (wm := self._desired_mode()) and wm != self.current_mode:
            calls.append((
                "session/set_mode",
                {"sessionId": sid, "modeId": wm},
                lambda _r, target=wm: (self._sync_actual_mode(target), self.bar()),
                lambda e, target=wm: self._on_pref_mode_err(target, e),
            ))
        return calls

    def _run_pref_calls(
        self,
        calls: list[tuple[str, Json, Callable[[Any], object], Callable[[Json], object] | None]],
        done: Callable[[], object],
    ) -> None:
        if not calls:
            done()
            return
        left, lock = [len(calls)], threading.Lock()

        def step() -> None:
            with lock:
                left[0] -= 1
                is_last = left[0] == 0
            if is_last:
                done()

        for method, params, fn, fail_fn in calls:
            def ok(res: Any, f: Callable[[Any], object] = fn) -> None:
                try:
                    f(res)
                finally:
                    step()

            def fail(err: Json, f: Callable[[Json], object] | None = fail_fn) -> None:
                try:
                    if f is not None:
                        f(err)
                finally:
                    step()

            self.request(method, params, ok, fail)

    def _sync_session_prefs(self, done: Callable[[], object]) -> None:
        self._mode_sync_error = ""
        want_e = self._normalize_startup_model_effort(self._want_effort)
        model_call = self._model_pref_call()
        if model_call is None:
            self._run_pref_calls(self._tail_pref_calls(want_e), done)
            return
        self._run_pref_calls([model_call], lambda: self._run_pref_calls(self._tail_pref_calls(want_e), done))

    def session_ready(self, res: Any) -> None:
        self.replaying = False
        self._flush_user()
        self._flush_cur()
        data = util.obj(res)
        if sid := str(data.get("sessionId") or self.session_id or ""):
            self.session_id = sid
            self.b.save(resume=sid)
        models, modes = util.obj(data.get("models")), util.obj(data.get("modes"))
        if raw_m := util.arr(models.get("availableModels")):
            self.available_models = [(str(m.get("name") or m.get("modelId")), str(m.get("modelId")))
                                     for m in map(util.obj, raw_m) if m.get("modelId")]
        if cur_m := str(models.get("currentModelId") or ""):
            self.current_model, self.model = cur_m, self.model or cur_m
        if raw_mo := util.arr(modes.get("availableModes")):
            self.available_modes = [(str(m.get("name") or m.get("id")), str(m.get("id")))
                                    for m in map(util.obj, raw_mo) if m.get("id")]
        self.current_mode = str(modes.get("currentModeId") or self.current_mode)
        want_model, self._want_effort = self.model, self.effort
        if "configOptions" in data:
            self._apply_config_options(util.arr(data.get("configOptions")))
        self.model = want_model or self.model
        self._sync_session_prefs(self._finish_ready)

    def _finish_ready(self) -> None:
        mode_err, self._mode_sync_error = self._mode_sync_error, ""
        if not mode_err and self.current_mode:
            self._sync_actual_mode(self.current_mode)
        self.bar()
        if mode_err:
            with self.qlock:
                self.ready, dropped, self.queue = True, self.queue, []
            self._shown_first = ""
            if dropped:
                self.b.clear_waiting()
            self.working(False)
            extra = (f" Did not send {len(dropped)} queued message(s) under the wrong permission mode."
                     if dropped else "")
            self.b.note(f"{mode_err}.{extra}", err=True)
            self.b.state("your_turn")
            self.fetch_quota()
            return
        with self.qlock:
            self.ready, queued, self.queue = True, self.queue, []
        for text in queued:
            self.command(Say(text))
        with self.qlock:
            idle = self.active_turns == 0 and not self.asks
        if idle and not self.quiz:
            self.b.state("your_turn")
        self.fetch_quota()

    def _flush_user(self) -> None:
        if text := self.user_buf:
            self.user_buf = ""
            if g := GOAL_SET.search(text):
                self.set_goal(g[1])
            if text.strip():
                self.steps_turn += 1
                self.b.user(text)

    def _flush_cur(self) -> None:
        kind, key, text = self.cur_kind, self.cur_key, self.cur_buf
        self.cur_kind = self.cur_key = self.cur_buf = ""
        if kind in ("text", "think") and text.strip():
            self.b.msg(key, [text_block(text.strip(), "think" if kind == "think" else "text")])

    def _send_prompt(self, text: str, *, show_user: bool = True) -> None:
        if show_user and self._shown_first and text == self._shown_first:
            self._shown_first = ""
            show_user = False
        if show_user:
            self.steps_turn += 1
            self.b.steps([])
            self.b.user(text)
        with self.qlock:
            self.active_turns += 1
        self.working(True)

        def done(res: Any, err: Json | None) -> None:
            self._flush_cur()
            with self.qlock:
                self.active_turns = max(0, self.active_turns - 1)
                active, has_asks = self.active_turns, bool(self.asks)
            if err is not None:
                if not self._on_turn_error(text, err):
                    self.b.note(str(err.get("message") or "ACP turn failed"), err=True)
                    self.unhold()
                    self.b.clear_waiting()
            elif (stop := util.obj(res).get("stopReason")) == "cancelled":
                self.b.note("Stopped")
            elif stop and stop not in ("end_turn", "max_tokens", "refusal"):
                self.b.note(f"Agent stopped: {stop}")
            if active == 0 and not self.quiz and not has_asks:
                self.working(False)
            self._after_turn()

        self.request("session/prompt", {"sessionId": self.session_id,
                                        "prompt": [{"type": "text", "text": self._wrap_prompt(text)}]},
                     lambda r: done(r, None), lambda e: done(None, e))

    def _steer_prompt(self, text: str) -> None:
        self.steps_turn += 1
        self.b.user(text)

        def on_reply(res: Any) -> None:
            if str(util.obj(res).get("outcome") or "") in ("promptRequired", "failed"):
                self._send_prompt(text, show_user=False)

        self.request(
            "_session/steering",
            {"sessionId": self.session_id,
             "prompt": [{"type": "text", "text": self._wrap_prompt(text)}],
             "_meta": {"steering": {"idleBehavior": "promptRequired"}}},
            on_reply,
            lambda _: self._send_prompt(text, show_user=False),
        )

    def _on_turn_error(self, _text: str, _err: Json) -> bool:
        return False

    def _after_turn(self) -> None:
        self.fetch_quota()

    def _append_chunk(self, kind: str, delta: str) -> None:
        if not delta:
            return
        if self.cur_kind != kind:
            self._flush_cur()
            self.seq += 1
            self.cur_kind, self.cur_key, self.cur_buf = kind, f"acp-{self.seq}", ""
        self.cur_buf += delta
        if not self.replaying:
            self.b.delta(self.cur_key, 0, kind, delta)

    def _on_tool_update(self, kind: str, u: Json) -> None:
        self._flush_cur()
        if not u.get("toolCallId") and (kind == "tool_call" or not self.tool_seq):
            self.tool_seq += 1
        tid = str(u.get("toolCallId") or f"tool-{self.tool_seq}")
        prev = self.tools.get(tid) or {}
        name = str(u.get("name") or prev.get("name") or u.get("title") or u.get("kind") or "tool")
        raw_in = u.get("rawInput") or u.get("args")
        args = (util.obj(raw_in) if isinstance(raw_in, dict) else
                {"value": raw_in} if raw_in is not None else util.obj(prev.get("args")))
        name, args = unwrap_mcp_call(name, args)
        if name == "call_mcp_tool" and prev.get("name"):
            name = str(prev["name"])
        if name.lower().replace("_", "").replace(" ", "") == "updatesteps":
            if raw_steps := util.arr(args.get("steps")):
                self.steps_turn = self.steps_turn or 1
                self.b.steps(raw_steps, msg_key=f"steps-{self.steps_turn}")
            return
        merged = {**util.obj(prev.get("args")), **args} if prev else args
        streamed = _tool_meta_output(u, str(prev.get("out") or ""))
        self.tools[tid] = {"name": name, "args": merged, "out": streamed}
        status = str(u.get("status") or "in_progress").lower()
        done = status in ("completed", "failed", "error", "cancelled")
        self.b.msg(f"tool-{tid}", [tool_block(tid, name, merged)], final=done)
        out = util.acp_tool_output(u, strip_headers=self.STRIP_TOOL_HEADERS) or streamed
        if done or out:
            self.b.tool_end(tid, out, err=status in ("failed", "error", "cancelled"))
        if done:
            self.tools.pop(tid, None)

    def _on_update(self, u: Json) -> None:
        kind = str(u.get("sessionUpdate") or u.get("type") or "")
        if kind == "user_message_chunk":
            self._flush_cur()
            self.user_buf += util.extract_text(u.get("content"))
            return
        self._flush_user()
        match kind:
            case "agent_message_chunk" | "agent_thought_chunk":
                self._append_chunk("think" if "thought" in kind else "text", util.extract_text(u.get("content")))
            case "tool_call" | "tool_call_update":
                self._on_tool_update(kind, u)
            case "plan":
                self.steps_turn = self.steps_turn or 1
                self.b.steps(util.arr(u.get("entries")), msg_key=f"steps-{self.steps_turn}")
            case "usage_update":
                self._on_usage_update(u)
            case "available_commands_update":
                pass
            case _:
                self._on_meta_update(kind, u)

    def _on_meta_update(self, kind: str, u: Json) -> None:
        match kind:
            case "session_info_update":
                if u.get("title"):
                    self.b.name(str(u["title"]))
                air = util.obj(util.obj(util.obj(u.get("_meta")).get("jetbrains")).get("air"))
                if "goal" in air:
                    self.set_goal(air["goal"])
            case "current_mode_update" if u.get("currentModeId"):
                self._sync_actual_mode(str(u["currentModeId"]))
                self.bar()
            case "config_option_update":
                self._apply_config_options(util.arr(u.get("configOptions")))
                self.bar()
            case "compaction_update":
                self._on_compaction_update(u)
            case "notice":
                title, desc = str(u.get("title") or "").strip(), str(u.get("description") or "").strip()
                if title or desc:
                    msg = f"{title}: {desc}" if title and desc else (title or desc)
                    self.b.note(msg, err=str(u.get("severity") or "") == "error")
            case _:
                self.b.hidden(f"acp {kind}", u)

    def _on_compaction_update(self, u: Json) -> None:
        status = str(u.get("status") or "")
        if status == "completed":
            self.b.note("Conversation compacted")
        elif status == "failed":
            self.b.note(str(u.get("error") or "Compaction failed"), err=True)

    def _on_usage_update(self, u: Json) -> None:
        if u.get("used") is not None:
            self.ctx_used = int(u["used"])
        if u.get("size") is not None:
            self.ctx_size = int(u["size"])
        cost = util.obj(u.get("cost"))
        if isinstance(amt := cost.get("amount"), (int, float)):
            self.cost_usd = float(amt)
        self.bar()

    def _on_permission(self, rid: Any, params: Json) -> None:
        opts = [o for raw in util.arr(params.get("options")) if (o := util.obj(raw)) and o.get("optionId")]
        allow_opt = next((o["optionId"] for o in opts if "allow" in str(o.get("kind") or o.get("optionId")).lower()),
                         opts[0]["optionId"] if opts else None)
        if self.yolo or self.allow_all:
            self.reply(rid, {"outcome": {"outcome": "selected", "optionId": allow_opt} if allow_opt is not None
                             else {"outcome": "cancelled"}})
            return
        opt_map = {str(o.get("name") or o["optionId"]): o["optionId"] for o in opts}
        if allow_opt is not None:
            opt_map.setdefault(self.ALLOW_ALL_LABEL, allow_opt)
        aid = f"acp-perm-{rid}"
        with self.qlock:
            self.asks[aid] = (rid, opt_map)
        self.b.ask(aid, _permission_prompt(util.obj(params.get("toolCall"))), list(opt_map), skip=True)

    def _on_elicitation(self, rid: Any, params: Json) -> None:
        if not (specs := _parse_elicitation(util.obj(params.get("requestedSchema")), str(params.get("message") or ""))):
            self.reply(rid, {"action": "decline"})
            return
        qs: list[Json] = [{"question": s["question"], "options": s["options"], "hints": s["hints"],
                           "multi": s["multi"], "other": s["other"]} for s in specs]
        self.questions(f"acp-elicit-{rid}", qs, lambda ans: self.reply(
            rid, {"action": "decline"} if ans is None else {"action": "accept", "content": _elicitation_content(specs, ans)}))

    def _on_fs(self, rid: Any, write: bool, params: Json) -> None:
        try:
            p = _safe_path(self.cwd, str(params.get("path", "")))
            if write:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(str(params.get("content", "")), encoding="utf-8")
                self.reply(rid, {})
                return
            text = p.read_text(encoding="utf-8", errors="replace")
            if params.get("line") is not None or params.get("limit") is not None:
                lines = text.splitlines(keepends=True)
                start = max(0, int(params.get("line") or 1) - 1)
                end = start + int(params["limit"]) if params.get("limit") is not None else len(lines)
                text = "".join(lines[start:end])
            self.reply(rid, {"content": text})
        except (OSError, ValueError) as e:
            self.reply(rid, error=str(e), code=-32000)

    def _on_server_request(self, rid: Any, method: str, params: Json) -> None:
        match method:
            case "session/request_permission":
                self._on_permission(rid, params)
            case "elicitation/create":
                self._on_elicitation(rid, params)
            case "fs/read_text_file" | "fs/write_text_file":
                self._on_fs(rid, method.startswith("fs/write"), params)
            case _:
                self.reply(rid, error=f"Unsupported client method: {method}", code=-32601)

    def run_btw(self, bid: str, question: str) -> None:
        with self.qlock:
            ready, sid = self.ready, self.session_id
        if not ready or not sid:
            Side(bid).finish(self.b, "Wait for the session to start before using /btw.")
            return
        scaps = util.obj(self.capabilities.get("sessionCapabilities") or self.capabilities.get("session_capabilities"))
        if self.REQUIRE_FORK_CAP and "fork" not in scaps:
            Side(bid).finish(self.b, "This ACP agent does not advertise session/fork for /btw.")
            return

        def on_fork(res: Any) -> None:
            if not (fork_sid := str(util.obj(res).get("sessionId") or "")):
                Side(bid).finish(self.b, "Could not fork session.")
                return
            side = Side(bid)
            self._btw_conv_ids.add(fork_sid)
            self.btw_side(fork_sid, side)

            def finish(pres: Any, perr: Json | None) -> None:
                cur = self.btw_end(fork_sid) or side
                if not self.REQUIRE_FORK_CAP or "close" in scaps:
                    self.request("session/close", {"sessionId": fork_sid})
                if util.obj(pres).get("stopReason") == "cancelled":
                    cur.aborted = True
                cur.finish(self.b, str(perr.get("message") or "ACP /btw failed") if perr else None)

            self.request("session/prompt",
                         {"sessionId": fork_sid, "prompt": [{"type": "text", "text": btw_prompt(question)}]},
                         lambda r: finish(r, None), lambda e: finish(None, e))

        self.request("session/fork", {"sessionId": sid, "cwd": self.cwd, "mcpServers": []},
                     on_fork, lambda e: Side(bid).finish(self.b, str(e.get("message") or "ACP /btw fork failed")))

    def btw_cancel(self, key: str, side: Side) -> None:
        del side
        self.notify("session/cancel", {"sessionId": key})

    def _btw_request(self, rid: Any, method: str) -> None:
        if method == "session/request_permission":
            self.reply(rid, {"outcome": {"outcome": "cancelled"}})
        elif method == "elicitation/create":
            self.reply(rid, {"action": "decline"})
        else:
            self.reply(rid, error="Disabled during /btw", code=-32601)

    def event(self, msg: Json) -> None:
        params = util.obj(msg.get("params"))
        sid = params.get("sessionId")
        if "method" in msg and "id" in msg:
            if sid and self.btw_get(sid):
                self._btw_request(msg["id"], str(msg["method"]))
            else:
                self._on_server_request(msg["id"], str(msg["method"]), params)
        elif "id" in msg:
            self.response(msg)
        elif msg.get("method") == "quota/status_update":
            self._apply_quota(params)
        elif msg.get("method") == "session/update":
            upd = util.obj(params.get("update")) if isinstance(params.get("update"), dict) else params
            if sid and (side := self.btw_get(sid)):
                if str(upd.get("sessionUpdate") or upd.get("type") or "") == "agent_message_chunk":
                    side.add(self.b, util.extract_text(upd.get("content")))
                return
            if not (sid and self.session_id and sid != self.session_id):
                self._on_update(upd)
        else:
            self.b.hidden("acp event", msg)

    def asking(self) -> bool:
        with self.qlock:
            return bool(self.asks) or super().asking()

    def _say_command(self, text: str) -> None:
        if self._resume_failed:
            self.b.clear_waiting()
            self.b.note(
                "Previous conversation failed to resume — pick an option above or run /new before sending messages.",
                err=True,
            )
            if not self.picks:
                self.b.state("your_turn")
            return
        with self.qlock:
            if not self.ready or not self.session_id:
                self.queue.append(text)
                return
            steer = self.active_turns > 0 and self.steering_supported
        if steer:
            self._steer_prompt(text)
        else:
            self._send_prompt(text)

    def command(self, c: Command) -> None:
        match c:
            case Rename(title=title) if self.session_id and "title" in util.obj(self.capabilities.get("sessionCapabilities")):
                self.request("session/set_title", {"sessionId": self.session_id, "title": title})
            case Say(text=text) if text.strip():
                self._say_command(text)
            case Abort():
                self.quiz_cancel()
                with self.qlock:
                    cancelled = list(self.asks.items())
                    self.asks.clear()
                for aid, (rid, _) in cancelled:
                    self.reply(rid, {"outcome": {"outcome": "cancelled"}})
                    self.b.answered(aid, "Cancelled")
                if self.session_id:
                    self.notify("session/cancel", {"sessionId": self.session_id})
            case Answer(id=aid, value=val):
                self._answer_acp(str(aid), val)
            case _:
                pass

    def _answer_acp(self, aid: str, val: Any) -> None:
        with self.qlock:
            entry = self.asks.pop(aid, None)
        if entry is not None:
            rid, opt_map = entry
            if val == self.ALLOW_ALL_LABEL:
                self.allow_all = True
            opt_id = opt_map.get(val)
            self.reply(rid, {"outcome": {"outcome": "selected", "optionId": opt_id} if opt_id is not None
                             else {"outcome": "cancelled"}})
            self.b.answered(aid, value=val)
        with self.qlock:
            active, has_asks = self.active_turns, bool(self.asks)
        if not has_asks and not self.quiz:
            self.b.state("working" if active > 0 else "your_turn")

    def slash_resume(self, arg: str) -> None:
        if not self.ready:
            super().slash_resume(arg)
            return

        def then(res: Any) -> None:
            here = os.path.normcase(os.path.normpath(self.cwd))
            convs = [(str(s.get("title") or s["sessionId"]), str(s["sessionId"]))
                     for s in map(util.obj, util.arr(util.obj(res).get("sessions")))
                     if s.get("sessionId") and s["sessionId"] not in (self.session_id, *self._btw_conv_ids)
                     and (not s.get("cwd") or os.path.normcase(os.path.normpath(str(s["cwd"]))) == here)]
            self.resume_pick(convs or self.conversations(), arg)

        self.request("session/list", {"cwd": self.cwd}, then, lambda _: self.resume_pick(self.conversations(), arg))

    def _fallback_models(self) -> list[tuple[str, str]]:
        return []

    @staticmethod
    def split_model_effort(raw: str) -> tuple[str, str]:
        m = EFFORT_SUFFIX_RE.match(raw.strip())
        return (m.group(1), m.group(2).lower()) if m else (raw.strip(), "")

    def slash_model(self, arg: str) -> None:
        arg = arg.strip()
        if not (models := list(self.available_models) or self._fallback_models()):
            if arg:
                self.set_model(arg)
            else:
                self.b.note("This ACP agent did not advertise selectable models")
            return
        if not arg:
            self.pick("Which model?", models, self.set_model)
            return
        hits = fuzzy_models(arg, models)
        if len(hits) == 1:
            self.set_model(hits[0][1])
            return
        base, eff = self.split_model_effort(arg)
        if eff and len(bh := fuzzy_models(base, models)) == 1:
            self.set_model(bh[0][1])
            self.set_effort(eff)
            return
        self.pick("Which model?", hits or models, self.set_model)

    def set_model(self, model: str) -> None:
        live_ids, eff = {mid for _, mid in self.available_models}, ""
        if live_ids and model not in live_ids:
            base, maybe_eff = self.split_model_effort(model)
            if maybe_eff and base in live_ids:
                model, eff = base, maybe_eff
        previous = self.model

        def refused(e: Json) -> None:
            if self.model == model:
                self.model = previous
                self.b.pref(model=previous)
                self.bar()
            self.b.note(f"Couldn't set model: {e.get('message', e)}", err=True)

        self.model = model
        self.b.pref(model=model)
        if self.session_id:
            if "model" in self.config_options:
                self.request("session/set_config_option",
                             {"sessionId": self.session_id, "configId": "model", "value": model},
                             self._on_config_reply, refused)
            else:
                self.request("session/set_model", {"sessionId": self.session_id, "modelId": model},
                             None, refused)
        self.bar()
        self.b.note(f"Model: {model}")
        if eff:
            self.set_effort(eff)

    def _no_effort_message(self) -> str:
        return "This model has fixed reasoning effort"

    def slash_effort(self, arg: str) -> None:
        items = [o for raw in util.arr(util.obj(self.config_options.get(self._effort_cfg_id)).get("options"))
                 if (o := util.obj(raw)) and o.get("value")]
        levels = [str(o["value"]) for o in items]
        if not levels:
            self.menu_note(self._no_effort_message())
        elif arg in levels:
            self.set_effort(arg)
        else:
            if arg:
                self.b.note(f"Effort must be one of: {', '.join(levels)}", err=True)
            self.pick("Reasoning effort", [(str(o.get("name") or o["value"]), str(o["value"])) for o in items], self.set_effort)

    def set_effort(self, effort: str) -> None:
        self.effort = effort
        self.b.pref(effort=effort)
        if self.ready and self.session_id:
            self.request("session/set_config_option",
                         {"sessionId": self.session_id, "configId": self._effort_cfg_id, "value": effort},
                         self._on_config_reply, lambda e: self.b.note(f"Couldn't set effort: {e.get('message', e)}", err=True))
        self.bar()
        self.b.note(f"Effort: {effort}")

    def slash_mode(self, arg: str) -> None:
        if self.MODES:
            super().slash_mode(arg)
            return
        choices = list(self.available_modes) or [("Ask before tools", "ask")]
        if not any(cid == "yolo" for _, cid in choices):
            choices.append(("Skip permissions (YOLO)", "yolo"))
        raw, low = arg.strip(), arg.strip().lower()
        if low in ("yolo", "bypass", "bypasspermissions"):
            self.set_mode("yolo")
        elif hit := next((cid for name, cid in choices if low in (cid.lower(), name.lower())), ""):
            self.set_mode(hit)
        elif arg and self.available_modes:
            self.set_mode(raw)
        else:
            self.pick(self.MODE_TITLE, choices, self.set_mode)

    def _adopt_mode(self, mode: str, yolo: bool) -> None:
        self.allow_all = False
        self.mode, self.yolo = mode, yolo
        self.b.pref(mode=mode, yolo=yolo)
        self.bar()
        self.b.note(f"Mode: {mode or 'ask'}")

    def _request_mode(self, mode_id: str, mode: str, yolo: bool) -> None:
        def ok(_res: Any) -> None:
            self.current_mode = mode_id
            self._adopt_mode(mode, yolo)

        def fail(e: Json) -> None:
            self.bar()
            self.b.note(f"Couldn't switch mode: {e.get('message', e)}", err=True)

        self.request("session/set_mode", {"sessionId": self.session_id, "modeId": mode_id}, ok, fail)

    def set_mode(self, mode: str) -> None:
        is_yolo = mode == "yolo"
        target = "yolo" if is_yolo else ("" if mode == "ask" and not self.available_modes else mode)
        if (not is_yolo and self.ready and self.session_id and target
                and any(c == target for _, c in self.available_modes)):
            self._request_mode(target, target, False)
        else:
            self._adopt_mode(target, is_yolo)


class NativeModeAcp(Acp):
    """An agent with its own permission modes and goals, run through a launcher that can be swapped."""

    ASK_MODE = ""

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str) -> None:
        super().__init__(b, args, resume, cwd)
        if mapped := self.mode_of(str(b.prefs.get("mode") or "")):
            self.mode, self.yolo = mapped, mapped == self.YOLO_MODE
        else:
            self.mode = self.YOLO_MODE if self.yolo else ""

    def _custom_bin_path(self) -> str:
        resolved = util.resolve(self.b.custom_bin)
        if len(resolved) == 1:
            return resolved[0]
        return str(importlib.import_module("..agents.agent_programs", __package__).find_binary(self.b.custom_bin) or resolved[-1])

    def _desired_mode(self) -> str:
        if self.yolo:
            return self.YOLO_MODE
        return self.mode if any(self.mode == v for _, v in self.MODES) else ""

    def set_mode(self, mode: str) -> None:
        target = self.mode_of(mode) or self.ASK_MODE
        if self.ready and self.session_id:
            self._request_mode(target, target, target == self.YOLO_MODE)
        else:
            self._adopt_mode(target, target == self.YOLO_MODE)

    def slash_goal(self, arg: str) -> None:
        if not self.ready or not self.session_id:
            self.b.note("The session must start before you can set a goal.")
        elif not (arg := arg.strip()):
            self.b.note(self.goal or "No goal is currently set.")
        else:
            self._change_goal(arg, arg.lower())

    def _change_goal(self, arg: str, word: str) -> None:
        raise NotImplementedError

    def _goal_request(self, action: str, then: Callable[[Any], object], **extra: str) -> None:
        self.request("_session/goal", {"sessionId": self.session_id, "action": action, **extra}, then,
                     lambda e: self.b.note(str(e.get("message") or f"Couldn't {action} goal"), err=True))
