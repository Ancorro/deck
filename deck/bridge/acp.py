"""Agent Client Protocol (ACP, JSON-RPC 2.0 over stdio) adapter: shared by generic ACP agents (`acp_command` /
`DECK_ACP_CMD` / `--acp-cmd`) and subclasses such as Agy (`agy.py`)."""
import os
import re
import shlex
import shutil
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import util
from .adapter import JsonRpcAdapter, Side, btw_prompt, fuzzy, read_text
from .bridge import Bridge
from .protocol import Abort, Answer, Command, Json, Say, Unqueued, text_block, tool_block
from .util import WINDOWS

EFFORT_SUFFIX_RE = re.compile(r"^(.*)-(low|medium|high|xhigh|max|ultra)$", re.I)


def split_cmd(cmd: str) -> list[str]:
    cmd = cmd.strip()
    if not cmd:
        return []
    parts = shlex.split(cmd, posix=not WINDOWS)
    if WINDOWS:
        parts = [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'") else p for p in parts]
    return parts


def _safe_path(cwd: str, raw_path: str) -> Path:
    base = Path(cwd).resolve()
    p = Path(raw_path)
    target = p.resolve() if p.is_absolute() else (base / p).resolve()
    if target != base and not target.is_relative_to(base):
        raise PermissionError(f"path outside workspace: {raw_path}")
    return target


def _parse_elicitation(schema: Json) -> list[Json]:
    """Turn an ACP elicitation/create JSON Schema into Deck question specs plus label->const maps."""
    props = util.obj(schema.get("properties"))
    out: list[Json] = []
    for key, raw_prop in props.items():
        prop = util.obj(raw_prop)
        if key.endswith("_other") or not prop:
            continue
        title = str(prop.get("title") or prop.get("description") or key)
        other_key = f"{key}_other" if f"{key}_other" in props else ""
        is_multi = prop.get("type") == "array" and isinstance(prop.get("items"), dict)
        src = util.obj(prop.get("items")) if is_multi else prop
        choices = [util.obj(c) for c in util.arr(src.get("anyOf") or src.get("oneOf")) if isinstance(c, dict)]
        opts = [str(c.get("title") or c.get("const")) for c in choices]
        cmap = {str(c.get("title") or c.get("const")): c.get("const", c.get("title")) for c in choices}
        out.append({"key": key, "other_key": other_key, "question": title, "options": opts,
                    "multi": is_multi, "other": bool(other_key) or (not is_multi and not opts), "map": cmap})
    return out


def _elicitation_content(specs: list[Json], answers: list[list[str]]) -> Json:
    content: Json = {}
    for spec, ans in zip(specs, answers):
        cmap = util.obj(spec["map"])
        if spec["multi"]:
            picked = [cmap[x] for x in ans if x in cmap]
            extra = [x for x in ans if x not in cmap]
            if picked:
                content[spec["key"]] = picked
            if extra and spec["other_key"]:
                content[spec["other_key"]] = ", ".join(extra)
        elif val := (ans[0] if ans else ""):
            if val in cmap:
                content[spec["key"]] = cmap[val]
            elif spec["other_key"]:
                content[spec["other_key"]] = val
            else:
                content[spec["key"]] = val
    return content


def _permission_prompt(tc: Json) -> str:
    name = str(tc.get("name") or tc.get("kind") or "")
    title = str(tc.get("title") or name or "Allow tool action?")
    args = util.obj(tc.get("rawInput") or tc.get("args"))
    detail = str(args.get("CommandLine") or args.get("Path") or args.get("Url") or "")
    edits = util.arr(args.get("Edits") or args.get("edits"))
    if len(edits) > 1:
        detail = f"{detail or title} ({len(edits)} edits)"
    if name:
        return f"Allow {name}? {detail or title}".strip()
    return title


class Acp(JsonRpcAdapter):
    """Generic ACP (JSON-RPC 2.0 over stdio) agent adapter."""

    YOLO = "--yolo"
    MODEL_IN_PROTOCOL = True
    ALLOW_ALL_LABEL = "Allow all for session"
    STRIP_TOOL_HEADERS = False
    REQUIRE_FORK_CAP = True
    CLIENT_CAPS: Json = {"fs": {"readTextFile": True, "writeTextFile": True}, "elicitation": {"form": {}}}

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str) -> None:
        super().__init__(b, args, resume, cwd)
        self.session_id = self.b.prev_resume if self.resume else ""
        self.model = str(self.b.prefs.get("model") or self.default_model or "")
        self.effort = str(self.b.prefs.get("effort") or self.flag("--effort") or "")
        self.mode = str(self.b.prefs.get("mode") or "")
        if "yolo" in self.b.prefs:
            self.yolo = bool(self.b.prefs["yolo"])
        if self.mode == "yolo":
            self.yolo = True
        self.allow_all = False
        self.cmd_str = self.flag("--acp-cmd") or os.environ.get("DECK_ACP_CMD", "").strip()
        self.instructions = read_text(self.flag("--deck-context")).strip()
        self.computer_mcp: list[Json] = util.load_mcp_servers(self.flag("--computer-mcp"))
        self.context_sent = bool(self.resume and self.session_id)
        self.ready = False
        self.replaying = False
        self.qlock = threading.RLock()
        self.queue: list[str] = []
        self.asks: dict[str, tuple[Any, dict[str, Any]]] = {}
        self.capabilities: Json = {}
        self.config_options: dict[str, Json] = {}
        self.available_models: list[tuple[str, str]] = []
        self.available_modes: list[tuple[str, str]] = []
        self.current_model = ""
        self.current_mode = ""
        self.active_turns = 0
        self.seq = 0
        self.tool_seq = 0
        self.steps_turn = 0
        self.cur_kind, self.cur_key, self.cur_buf = "", "", ""
        self.user_buf = ""
        self.tools: dict[str, Json] = {}
        self.ctx_used: int | None = None
        self.ctx_size: int | None = None
        self._btw_conv_ids: set[str] = set()

    # ---- process & lifecycle hooks (subclasses override) ----
    def _resolve_argv(self) -> list[str]:
        parts = split_cmd(self.cmd_str)
        if not parts:
            raise SystemExit("No ACP agent command configured (Settings → General → Advanced → ACP agent command)")
        exe = shutil.which(parts[0]) or (parts[0] if Path(parts[0]).is_file() else "")
        if not exe:
            raise SystemExit(f"ACP agent binary not found: {parts[0]}")
        return [exe, *parts[1:], *self.args]

    def spawn(self) -> None:
        self.start(self._resolve_argv())

    def _session_meta(self) -> Json:
        return {}

    def _wrap_prompt(self, text: str) -> str:
        if not self.context_sent:
            self.context_sent = True
            if self.instructions:
                return f"<deck_context>\n{self.instructions}\n</deck_context>\n\n{text}"
        return text

    def _can_load_session(self) -> bool:
        return bool(self.capabilities.get("loadSession"))

    def bar(self) -> None:
        parts = split_cmd(self.cmd_str)
        label = Path(parts[0]).stem if parts else "ACP"
        mode = "yolo" if self.yolo else (self.mode or self.current_mode or "ask")
        self.b.bar(self.model or label, mode="ask" if mode == "default" else mode)

    def _init_acp(self) -> None:
        with self.qlock:
            self.ready = False
            self.active_turns = 0
            self.asks.clear()
        self.request("initialize", {
            "protocolVersion": 1,
            "clientCapabilities": self.CLIENT_CAPS,
            "clientInfo": {"name": "deck", "version": "1.0"},
        }, self._on_init, self._on_init_err)

    def run(self, first: str) -> int:
        if first:
            with self.qlock:
                self.queue.append(first)
        if self.p is None:
            self.spawn()
        self.bar()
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

    def _on_init_err(self, err: Json) -> None:
        self.b.note(f"ACP initialize failed: {err.get('message', err)}", err=True)
        self.working(False)

    def _on_init(self, res: Any) -> None:
        self.capabilities = util.obj(util.obj(res).get("agentCapabilities"))
        if self.resume and not self.session_id:
            convs = self.conversations()
            self.session_id = convs[0][1] if convs else ""
        if self.resume and self.session_id and self._can_load_session():
            self.replaying = True
            self.request("session/load", {"sessionId": self.session_id, "cwd": self.cwd,
                                          "mcpServers": self.computer_mcp, **self._session_meta()},
                         self.session_ready, self._on_session_err)
        else:
            self.request("session/new", {"cwd": self.cwd, "mcpServers": self.computer_mcp, **self._session_meta()},
                         self.session_ready, self._on_session_err)

    def _on_session_err(self, err: Json) -> None:
        self.replaying = False
        self._flush_user()
        self._flush_cur()
        if self.resume and self.session_id:
            self.session_id, self.resume, self.context_sent = "", False, False
            self.request("session/new", {"cwd": self.cwd, "mcpServers": self.computer_mcp, **self._session_meta()},
                         self.session_ready, self._on_session_err)
            return
        self.b.note(str(err.get("message") or "Failed to start ACP session"), err=True)
        self.b.state("your_turn")

    def _apply_config_options(self, opts: list[Any] | None) -> None:
        if opts is None:
            return
        seen: set[str] = set()
        for raw in opts:
            opt = util.obj(raw)
            oid = str(opt.get("id") or "")
            if not oid:
                continue
            seen.add(oid)
            self.config_options[oid] = opt
            val = str(opt.get("currentValue") or "")
            if oid == "model" and val:
                self.model = val
                if items := util.arr(opt.get("options")):
                    self.available_models = [(str(o.get("name") or o.get("value")), str(o.get("value")))
                                             for o in map(util.obj, items) if o.get("value")]
            elif oid == "thought_level" and val:
                self.effort = val
            elif oid == "mode" and val:
                self.current_mode = val
        for old_id in [k for k in self.config_options if seen and k not in seen]:
            self.config_options.pop(old_id, None)
            if old_id == "thought_level":
                self.effort = ""

    def _pref_calls(self) -> list[tuple[str, Json, Callable[[Any], object]]]:
        """Preference sync requests to send right after session/new or session/load."""
        if not self.session_id:
            return []
        calls: list[tuple[str, Json, Callable[[Any], object]]] = []
        if "model" in self.config_options:
            cur_m = str(self.config_options["model"].get("currentValue") or "")
            if self.model and self.model != cur_m:
                calls.append(("session/set_config_option",
                              {"sessionId": self.session_id, "configId": "model", "value": self.model},
                              self._on_config_reply))
        elif self.model and self.model != self.current_model and any(mid == self.model for _, mid in self.available_models):
            calls.append(("session/set_model", {"sessionId": self.session_id, "modelId": self.model}, lambda _: None))
        if "thought_level" in self.config_options:
            cur_e = str(self.config_options["thought_level"].get("currentValue") or "")
            want_e = self.effort
            if not want_e and (m := EFFORT_SUFFIX_RE.match(self.model)):
                want_e = m.group(2).lower()
            avail = {str(o.get("value")) for o in map(util.obj, util.arr(self.config_options["thought_level"].get("options")))}
            if want_e and want_e != cur_e and (not avail or want_e in avail):
                calls.append(("session/set_config_option",
                              {"sessionId": self.session_id, "configId": "thought_level", "value": want_e},
                              self._on_config_reply))
        want_mode = self._desired_mode()
        if want_mode and want_mode != self.current_mode:
            def on_mode(_r: Any, wm: str = want_mode) -> None:
                self.current_mode = wm
                self.bar()
            calls.append(("session/set_mode", {"sessionId": self.session_id, "modeId": want_mode}, on_mode))
        return calls

    def _desired_mode(self) -> str:
        if self.mode and self.mode != "yolo" and any(cid == self.mode for _, cid in self.available_modes):
            return self.mode
        return ""

    def _on_config_reply(self, res: Any) -> None:
        if isinstance(res, dict):
            self._apply_config_options(util.arr(util.obj(res).get("configOptions")) or None)
            self.bar()

    def _sync_session_prefs(self, done: Callable[[], object]) -> None:
        calls = self._pref_calls()
        if not calls:
            done()
            return
        left = [len(calls)]
        lock = threading.Lock()

        def finish_one() -> None:
            with lock:
                left[0] -= 1
                is_last = left[0] == 0
            if is_last:
                done()

        for method, params, fn in calls:
            def ok(res: Any, f: Callable[[Any], object] = fn) -> None:
                try:
                    f(res)
                finally:
                    finish_one()
            self.request(method, params, ok, lambda _err: finish_one())

    def _on_session_metadata(self, res: Json) -> None:
        """Hook for subclasses (e.g. Agy model_variants)."""

    def session_ready(self, res: Any) -> None:
        self.replaying = False
        self._flush_user()
        self._flush_cur()
        data = util.obj(res)
        if sid := str(data.get("sessionId") or self.session_id or ""):
            self.session_id = sid
            self.b.save(resume=sid)
        models = util.obj(data.get("models"))
        if raw_models := util.arr(models.get("availableModels")):
            self.available_models = [(str(m.get("name") or m.get("modelId")), str(m.get("modelId")))
                                     for m in map(util.obj, raw_models) if m.get("modelId")]
        if cur_m := str(models.get("currentModelId") or ""):
            self.current_model = cur_m
            if not self.model:
                self.model = cur_m
        modes = util.obj(data.get("modes"))
        if raw_modes := util.arr(modes.get("availableModes")):
            self.available_modes = [(str(m.get("name") or m.get("id")), str(m.get("id")))
                                    for m in map(util.obj, raw_modes) if m.get("id")]
        if modes.get("currentModeId"):
            self.current_mode = str(modes["currentModeId"])
        self._on_session_metadata(data)
        want_model, want_effort = self.model, self.effort
        if "configOptions" in data:
            self._apply_config_options(util.arr(data.get("configOptions")))
        self.model = want_model or self.model
        self.effort = want_effort or self.effort
        self._sync_session_prefs(self._finish_ready)

    def _finish_ready(self) -> None:
        self.bar()
        with self.qlock:
            self.ready = True
            queued, self.queue = self.queue, []
        for text in queued:
            self.command(Say(text))
        with self.qlock:
            idle = self.active_turns == 0 and not self.asks
        if idle and not self.quiz:
            self.b.state("your_turn")

    # ---- turns & streaming ----
    def _flush_user(self) -> None:
        if self.user_buf:
            text, self.user_buf = self.user_buf, ""
            if text.strip():
                self.steps_turn += 1
                self.b.user(text)

    def _flush_cur(self) -> None:
        kind, key, text = self.cur_kind, self.cur_key, self.cur_buf
        self.cur_kind, self.cur_key, self.cur_buf = "", "", ""
        if kind in ("text", "think") and text.strip():
            self.b.msg(key, [text_block(text.strip(), "think" if kind == "think" else "text")])

    def _after_turn(self) -> None:
        """Hook called after each turn completes (e.g. Agy usage refresh)."""

    def _send_prompt(self, text: str, *, show_user: bool = True) -> None:
        if show_user:
            self.steps_turn += 1
            self.b.steps([])
            self.b.user(text)
        payload = self._wrap_prompt(text)
        with self.qlock:
            self.active_turns += 1
        self.working(True)

        def done(res: Any, err: Json | None) -> None:
            self._flush_cur()
            with self.qlock:
                self.active_turns = max(0, self.active_turns - 1)
                active, has_asks = self.active_turns, bool(self.asks)
            self._handle_turn_result(res, err)
            if active == 0 and not self.quiz and not has_asks:
                self.working(False)
            self._after_turn()

        self.request("session/prompt", {"sessionId": self.session_id, "prompt": [{"type": "text", "text": payload}]},
                     lambda r: done(r, None), lambda e: done(None, e))

    def _handle_turn_result(self, res: Any, err: Json | None) -> None:
        if err is not None:
            self.b.note(str(err.get("message") or "ACP turn failed"), err=True)
            self.unhold()
            with self.b.lock:
                waiting, self.b.waiting = list(self.b.waiting), []
            for qid, _ in waiting:
                self.b.emit(Unqueued(qid))
            return
        stop = util.obj(res).get("stopReason")
        if stop == "cancelled":
            self.b.note("Stopped")
        elif stop and stop not in ("end_turn", "max_tokens", "refusal"):
            self.b.note(f"Agent stopped: {stop}")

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
        if name.lower().replace("_", "").replace(" ", "") == "updatesteps":
            if raw_steps := util.arr(args.get("steps")):
                self.steps_turn = self.steps_turn or 1
                self.b.steps(raw_steps, msg_key=f"steps-{self.steps_turn}")
            return
        merged_args = {**util.obj(prev.get("args")), **args} if prev else args
        self.tools[tid] = {"name": name, "args": merged_args}
        status = str(u.get("status") or "in_progress").lower()
        done = status in ("completed", "failed", "error", "cancelled")
        self.b.msg(f"tool-{tid}", [tool_block(tid, name, merged_args)], final=done)
        out = util.acp_tool_output(u, strip_headers=self.STRIP_TOOL_HEADERS)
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
            case "agent_message_chunk":
                self._append_chunk("text", util.extract_text(u.get("content")))
            case "agent_thought_chunk":
                self._append_chunk("think", util.extract_text(u.get("content")))
            case "tool_call" | "tool_call_update":
                self._on_tool_update(kind, u)
            case "plan":
                self.steps_turn = self.steps_turn or 1
                self.b.steps(util.arr(u.get("entries")), msg_key=f"steps-{self.steps_turn}")
            case _:
                self._on_meta_update(kind, u)

    def _on_meta_update(self, kind: str, u: Json) -> None:
        match kind:
            case "usage_update":
                self._on_usage_update(u)
            case "session_info_update":
                if title := u.get("title"):
                    self.b.name(str(title))
            case "current_mode_update":
                if m := u.get("currentModeId"):
                    self.current_mode = str(m)
                    self.bar()
            case "config_option_update":
                self._apply_config_options(util.arr(u.get("configOptions")))
                self.bar()
            case "available_commands_update":
                pass
            case _:
                self.b.hidden(f"acp {kind}", u)

    def _on_usage_update(self, u: Json) -> None:
        if u.get("used") is not None:
            self.ctx_used = int(u["used"])
        if u.get("size") is not None:
            self.ctx_size = int(u["size"])
        self.bar()

    # ---- server requests (permissions, elicitation, fs) ----
    def _on_permission(self, rid: Any, params: Json) -> None:
        opts = [o for raw in util.arr(params.get("options")) if (o := util.obj(raw)) and o.get("optionId")]
        allow_opt = next((o["optionId"] for o in opts if "allow" in str(o.get("kind") or o.get("optionId")).lower()),
                         opts[0]["optionId"] if opts else None)
        if self.yolo or self.allow_all:
            outcome = {"outcome": "selected", "optionId": allow_opt} if allow_opt is not None else {"outcome": "cancelled"}
            self.reply(rid, {"outcome": outcome})
            return
        labels: list[str] = []
        opt_map: dict[str, Any] = {}
        for o in opts:
            label = str(o.get("name") or o["optionId"])
            labels.append(label)
            opt_map[label] = o["optionId"]
        if allow_opt is not None and self.ALLOW_ALL_LABEL not in opt_map:
            labels.append(self.ALLOW_ALL_LABEL)
            opt_map[self.ALLOW_ALL_LABEL] = allow_opt
        aid = f"acp-perm-{rid}"
        with self.qlock:
            self.asks[aid] = (rid, opt_map)
        self.b.ask(aid, _permission_prompt(util.obj(params.get("toolCall"))), labels, skip=True)

    def _on_elicitation(self, rid: Any, params: Json) -> None:
        specs = _parse_elicitation(util.obj(params.get("requestedSchema")))
        if not specs:
            self.reply(rid, {"action": "decline"})
            return

        def on_answers(answers: list[list[str]] | None) -> None:
            if answers is None:
                self.reply(rid, {"action": "decline"})
                return
            self.reply(rid, {"action": "accept", "content": _elicitation_content(specs, answers)})

        qs: list[Json] = [{"question": s["question"], "options": s["options"],
                           "multi": s["multi"], "other": s["other"]} for s in specs]
        self.questions(f"acp-elicit-{rid}", qs, on_answers)

    def _on_fs_read(self, rid: Any, params: Json) -> None:
        try:
            text = _safe_path(self.cwd, str(params.get("path", ""))).read_text(encoding="utf-8", errors="replace")
            line, limit = params.get("line"), params.get("limit")
            if line is not None or limit is not None:
                lines = text.splitlines(keepends=True)
                start = max(0, int(line or 1) - 1)
                end = start + int(limit) if limit is not None else len(lines)
                text = "".join(lines[start:end])
            self.reply(rid, {"content": text})
        except (OSError, ValueError) as e:
            self.reply(rid, error=str(e), code=-32000)

    def _on_fs_write(self, rid: Any, params: Json) -> None:
        try:
            p = _safe_path(self.cwd, str(params.get("path", "")))
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(str(params.get("content", "")), encoding="utf-8")
            self.reply(rid, {})
        except (OSError, ValueError) as e:
            self.reply(rid, error=str(e), code=-32000)

    def _on_server_request(self, rid: Any, method: str, params: Json) -> None:
        match method:
            case "session/request_permission":
                self._on_permission(rid, params)
            case "elicitation/create":
                self._on_elicitation(rid, params)
            case "fs/read_text_file":
                self._on_fs_read(rid, params)
            case "fs/write_text_file":
                self._on_fs_write(rid, params)
            case _:
                self.reply(rid, error=f"Unsupported client method: {method}", code=-32601)

    # ---- /btw ----
    def run_btw(self, bid: str, question: str) -> None:
        """Answer /btw by forking the active ACP session, prompting without tools, and closing the fork."""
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
            fork_sid = str(util.obj(res).get("sessionId") or "")
            if not fork_sid:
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

    # ---- incoming JSON-RPC messages ----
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
        elif msg.get("method") == "session/update":
            upd = util.obj(params.get("update")) if isinstance(params.get("update"), dict) else params
            if sid and (side := self.btw_get(sid)):
                if str(upd.get("sessionUpdate") or upd.get("type") or "") == "agent_message_chunk":
                    side.add(self.b, util.extract_text(upd.get("content")))
                return
            if sid and self.session_id and sid != self.session_id:
                return
            self._on_update(upd)
        else:
            self.b.hidden("acp event", msg)

    # ---- page commands ----
    def asking(self) -> bool:
        with self.qlock:
            return bool(self.asks) or super().asking()

    def command(self, c: Command) -> None:
        match c:
            case Say(text=text) if text.strip():
                with self.qlock:
                    if not self.ready or not self.session_id:
                        self.queue.append(text)
                        return
                self._send_prompt(text)
            case Abort():
                self._abort_acp()
            case Answer(id=aid, value=val):
                self._answer_acp(str(aid), val)
            case _:
                pass

    def _abort_acp(self) -> None:
        self.quiz_cancel()
        with self.qlock:
            cancelled = list(self.asks.items())
            self.asks.clear()
        for aid, (rid, _) in cancelled:
            self.reply(rid, {"outcome": {"outcome": "cancelled"}})
            self.b.answered(aid, "Cancelled")
        if self.session_id:
            self.notify("session/cancel", {"sessionId": self.session_id})

    def _answer_acp(self, aid: str, val: Any) -> None:
        with self.qlock:
            entry = self.asks.pop(aid, None)
        if entry is not None:
            rid, opt_map = entry
            if val == self.ALLOW_ALL_LABEL:
                self.allow_all = True
            opt_id = opt_map.get(val)
            outcome = {"outcome": "selected", "optionId": opt_id} if opt_id is not None else {"outcome": "cancelled"}
            self.reply(rid, {"outcome": outcome})
            self.b.answered(aid, value=val)
        with self.qlock:
            active, has_asks = self.active_turns, bool(self.asks)
        if not has_asks and not self.quiz:
            self.b.state("working" if active > 0 else "your_turn")

    # ---- slash commands ----
    def slash_resume(self, arg: str) -> None:
        if not self.ready:
            super().slash_resume(arg)
            return

        def then(res: Any) -> None:
            here = os.path.normcase(os.path.normpath(self.cwd))
            convs: list[tuple[str, str]] = []
            for s in map(util.obj, util.arr(util.obj(res).get("sessions"))):
                cid = str(s.get("sessionId") or "")
                scwd = str(s.get("cwd") or "")
                if not cid or cid == self.session_id or cid in self._btw_conv_ids:
                    continue
                if scwd and os.path.normcase(os.path.normpath(scwd)) != here:
                    continue
                convs.append((str(s.get("title") or cid), cid))
            self.resume_pick(convs or self.conversations(), arg)

        self.request("session/list", {"cwd": self.cwd}, then, lambda _: self.resume_pick(self.conversations(), arg))

    def _fallback_models(self) -> list[tuple[str, str]]:
        return []

    @staticmethod
    def split_model_effort(raw: str) -> tuple[str, str]:
        m = EFFORT_SUFFIX_RE.match(raw.strip())
        return (m.group(1), m.group(2).lower()) if m else (raw.strip(), "")

    def slash_model(self, arg: str) -> None:
        models = list(self.available_models) or self._fallback_models()
        if not models:
            self.b.note("This ACP agent did not advertise selectable models")
            return
        if not arg:
            self.pick("Which model?", models, self.set_model)
            return
        al = arg.strip().lower()
        exact = [m for m in models if al in (m[1].lower(), m[0].lower())]
        if len(exact) == 1:
            self.set_model(exact[0][1])
            return
        base, eff = self.split_model_effort(arg)
        if eff:
            base_hits = fuzzy(base, models, lambda n, _: n, lambda _, mid: mid)
            if len(base_hits) == 1:
                self.set_model(base_hits[0][1])
                self.set_effort(eff)
                return
        hits = fuzzy(arg, models, lambda n, _: n, lambda _, mid: mid)
        if len(hits) == 1:
            self.set_model(hits[0][1])
        else:
            self.pick("Which model?", hits or models, self.set_model)

    def set_model(self, model: str) -> None:
        live_ids = {mid for _, mid in self.available_models}
        eff = ""
        if live_ids and model not in live_ids:
            base, maybe_eff = self.split_model_effort(model)
            if maybe_eff and base in live_ids:
                model, eff = base, maybe_eff
        self.model = model
        self.b.pref(model=model)
        if self.session_id:
            if "model" in self.config_options:
                self.request("session/set_config_option",
                             {"sessionId": self.session_id, "configId": "model", "value": model},
                             self._on_config_reply,
                             lambda e: self.b.note(f"Couldn't set model: {e.get('message', e)}", err=True))
            else:
                self.request("session/set_model", {"sessionId": self.session_id, "modelId": model})
        self.bar()
        self.b.note(f"Model: {model}")
        if eff:
            self.set_effort(eff)

    def _no_effort_message(self) -> str:
        return "This model has fixed reasoning effort"

    def slash_effort(self, arg: str) -> None:
        opt = self.config_options.get("thought_level") or {}
        items = [o for raw in util.arr(opt.get("options")) if (o := util.obj(raw)) and o.get("value")]
        levels = [str(o["value"]) for o in items]
        if not levels:
            self.menu_note(self._no_effort_message())
            return
        if arg in levels:
            self.set_effort(arg)
            return
        if arg:
            self.b.note(f"Effort must be one of: {', '.join(levels)}", err=True)
        self.pick("Reasoning effort", [(str(o.get("name") or o["value"]), str(o["value"])) for o in items], self.set_effort)

    def set_effort(self, effort: str) -> None:
        self.effort = effort
        self.b.pref(effort=effort)
        if self.ready and self.session_id:
            self.request("session/set_config_option",
                         {"sessionId": self.session_id, "configId": "thought_level", "value": effort},
                         self._on_config_reply,
                         lambda e: self.b.note(f"Couldn't set effort: {e.get('message', e)}", err=True))
        self.bar()
        self.b.note(f"Effort: {effort}")

    def slash_mode(self, arg: str) -> None:
        if self.MODES:
            super().slash_mode(arg)
            return
        choices = list(self.available_modes) or [("Ask before tools", "ask")]
        if not any(cid == "yolo" for _, cid in choices):
            choices.append(("Skip permissions (YOLO)", "yolo"))
        if arg:
            raw, low = arg.strip(), arg.strip().lower()
            if low in ("yolo", "bypass", "bypasspermissions"):
                self.set_mode("yolo")
                return
            if hit := next((cid for name, cid in choices if low in (cid.lower(), name.lower())), ""):
                self.set_mode(hit)
                return
            if self.available_modes:
                self.set_mode(raw)
                return
        self.pick(self.MODE_TITLE, choices, self.set_mode)

    def set_mode(self, mode: str) -> None:
        self.allow_all = False
        if mode == "yolo":
            self.yolo, self.mode = True, "yolo"
            self.b.pref(mode="yolo", yolo=True)
            self.bar()
            self.b.note("Mode: yolo")
            return
        self.yolo = False
        self.mode = "" if mode == "ask" and not self.available_modes else mode
        self.b.pref(mode=self.mode, yolo=False)
        if self.session_id and self.mode and any(cid == self.mode for _, cid in self.available_modes):
            self.request("session/set_mode", {"sessionId": self.session_id, "modeId": self.mode})
        self.bar()
        self.b.note(f"Mode: {self.mode or 'ask'}")
