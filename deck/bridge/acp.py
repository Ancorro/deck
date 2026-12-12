"""Agent Client Protocol (ACP, JSON-RPC 2.0 over stdio) adapter: shared by generic ACP agents (`acp_command` /
`DECK_ACP_CMD` / `--acp-cmd`) and subclasses such as Agy (`agy.py`)."""
import json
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
from .protocol import Abort, Answer, Command, Json, Say, text_block, tool_block
from .util import WINDOWS

EFFORT_SUFFIX_RE = re.compile(r"^(.*)-(low|medium|high|xhigh|max|ultra)$", re.I)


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


def _parse_elicitation(schema: Json) -> list[Json]:
    """Turn an ACP elicitation/create JSON Schema into Deck question specs plus label->const maps."""
    props = util.obj(schema.get("properties"))
    out: list[Json] = []
    for key, raw_prop in props.items():
        if key.endswith("_other") or not (prop := util.obj(raw_prop)):
            continue
        other_key = f"{key}_other" if f"{key}_other" in props else ""
        is_multi = prop.get("type") == "array" and isinstance(prop.get("items"), dict)
        src = util.obj(prop.get("items")) if is_multi else prop
        choices = [c for raw in util.arr(src.get("anyOf") or src.get("oneOf")) if (c := util.obj(raw))]
        cmap = {str(c.get("title") or c.get("const")): c.get("const", c.get("title")) for c in choices}
        out.append({"key": key, "other_key": other_key, "question": str(prop.get("title") or prop.get("description") or key),
                    "options": list(cmap), "multi": is_multi, "other": bool(other_key) or (not is_multi and not cmap),
                    "map": cmap})
    return out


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
    """agy's lazy MCP wrapper `call_mcp_tool` {ServerName, ToolName, Arguments}: the inner server.tool and its arguments."""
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
    if len(util.arr(args.get("Edits") or args.get("edits"))) > 1:
        detail = f"{detail or title} ({len(util.arr(args.get('Edits') or args.get('edits')))} edits)"
    return f"Allow {name}? {detail or title or name}".strip() if name else (title or "Allow tool action?")


class Acp(JsonRpcAdapter):
    """Generic ACP (JSON-RPC 2.0 over stdio) agent adapter."""

    YOLO = "--yolo"

    ALLOW_ALL_LABEL = "Allow all for session"
    STRIP_TOOL_HEADERS = False
    REQUIRE_FORK_CAP = True
    CLIENT_CAPS: Json = {"fs": {"readTextFile": True, "writeTextFile": True}, "elicitation": {"form": {}}}

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str) -> None:
        super().__init__(b, args, resume, cwd)
        self.session_id = self.b.prev_resume if self.resume else ""
        default_model = self.flag("--model")  # Deck's Default model, sent in ACP, never a flag for the agent
        self.model = str(self.b.prefs.get("model") or default_model)
        self.effort = str(self.b.prefs.get("effort") or self.flag("--effort") or "")
        self.mode = str(self.b.prefs.get("mode") or "")
        self.yolo = True if self.mode == "yolo" else self.yolo
        self.allow_all = False
        self.cmd_str = self.flag("--acp-cmd") or os.environ.get("DECK_ACP_CMD", "").strip()
        self.instructions = read_text(self.flag("--deck-context")).strip()
        self.computer_mcp: list[Json] = util.load_mcp_servers(self.flag("--computer-mcp"))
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
        self._btw_conv_ids: set[str] = set()

    # ---- process & lifecycle ----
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

    def _wrap_prompt(self, text: str) -> str:
        if not self.context_sent:
            self.context_sent = True
            if self.instructions:
                return f"<deck_context>\n{self.instructions}\n</deck_context>\n\n{text}"
        return text

    def bar(self) -> None:
        parts = split_cmd(self.cmd_str)
        mode = "yolo" if self.yolo else (self.mode or self.current_mode or "ask")
        self.b.bar(self.model or (Path(parts[0]).stem if parts else "ACP"), mode="ask" if mode == "default" else mode)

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
        params: Json = {"cwd": self.cwd, "mcpServers": self.computer_mcp, **self._session_meta(),
                        **({"sessionId": self.session_id} if load else {})}
        self.request(method, params, self.session_ready, self._on_session_err)

    def _on_init(self, res: Any) -> None:
        self.capabilities = util.obj(util.obj(res).get("agentCapabilities"))
        if self.resume and not self.session_id and (convs := self.conversations()):
            self.session_id = convs[0][1]
        can_load = not self.REQUIRE_FORK_CAP or bool(self.capabilities.get("loadSession"))
        self._open_session(bool(self.resume and self.session_id and can_load))

    def _on_session_err(self, err: Json) -> None:
        self.replaying = False
        self._flush_user()
        self._flush_cur()
        if self.resume and self.session_id:
            self.session_id, self.resume, self.context_sent = "", False, False
            self._open_session(False)
            return
        self.b.note(str(err.get("message") or "Failed to start ACP session"), err=True)
        self.b.state("your_turn")

    def _apply_config_options(self, opts: list[Any] | None) -> None:
        if opts is None:
            return
        seen: set[str] = set()
        for opt in map(util.obj, opts):
            if not (oid := str(opt.get("id") or "")):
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

    def _on_config_reply(self, res: Any) -> None:
        if isinstance(res, dict):
            self._apply_config_options(util.arr(util.obj(res).get("configOptions")) or None)
            self.bar()

    def _desired_mode(self) -> str:
        return self.mode if self.mode and self.mode != "yolo" and any(c == self.mode for _, c in self.available_modes) else ""

    def _pref_calls(self) -> list[tuple[str, Json, Callable[[Any], object]]]:
        if not self.session_id:
            return []
        calls: list[tuple[str, Json, Callable[[Any], object]]] = []
        sid = self.session_id
        if "model" in self.config_options:
            if self.model and self.model != str(self.config_options["model"].get("currentValue") or ""):
                calls.append(("session/set_config_option", {"sessionId": sid, "configId": "model", "value": self.model},
                              self._on_config_reply))
        elif self.model and self.model != self.current_model and any(m == self.model for _, m in self.available_models):
            calls.append(("session/set_model", {"sessionId": sid, "modelId": self.model}, lambda _: None))
        if "thought_level" in self.config_options:
            cur_e = str(self.config_options["thought_level"].get("currentValue") or "")
            m = EFFORT_SUFFIX_RE.match(self.model)
            want_e = self.effort or (m.group(2).lower() if m else "")
            avail = {str(o.get("value")) for o in map(util.obj, util.arr(self.config_options["thought_level"].get("options")))}
            if want_e and want_e != cur_e and (not avail or want_e in avail):
                calls.append(("session/set_config_option", {"sessionId": sid, "configId": "thought_level", "value": want_e},
                              self._on_config_reply))
        if (wm := self._desired_mode()) and wm != self.current_mode:
            def on_mode(_r: Any, target: str = wm) -> None:
                self.current_mode = target
                self.bar()
            calls.append(("session/set_mode", {"sessionId": sid, "modeId": wm}, on_mode))
        return calls

    def _sync_session_prefs(self, done: Callable[[], object]) -> None:
        calls = self._pref_calls()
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

        for method, params, fn in calls:
            def ok(res: Any, f: Callable[[Any], object] = fn) -> None:
                try:
                    f(res)
                finally:
                    step()
            self.request(method, params, ok, lambda _: step())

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
        want_model, want_effort = self.model, self.effort
        if "configOptions" in data:
            self._apply_config_options(util.arr(data.get("configOptions")))
        self.model, self.effort = want_model or self.model, want_effort or self.effort
        self._sync_session_prefs(self._finish_ready)

    def _finish_ready(self) -> None:
        self.bar()
        with self.qlock:
            self.ready, queued, self.queue = True, self.queue, []
        for text in queued:
            self.command(Say(text))
        with self.qlock:
            idle = self.active_turns == 0 and not self.asks
        if idle and not self.quiz:
            self.b.state("your_turn")

    # ---- turns & streaming ----
    def _flush_user(self) -> None:
        if text := self.user_buf:
            self.user_buf = ""
            if text.strip():
                self.steps_turn += 1
                self.b.user(text)

    def _flush_cur(self) -> None:
        kind, key, text = self.cur_kind, self.cur_key, self.cur_buf
        self.cur_kind = self.cur_key = self.cur_buf = ""
        if kind in ("text", "think") and text.strip():
            self.b.msg(key, [text_block(text.strip(), "think" if kind == "think" else "text")])

    def _send_prompt(self, text: str, *, show_user: bool = True) -> None:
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

    def _after_turn(self) -> None:
        """Hook called after each turn completes."""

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
        if name == "call_mcp_tool" and prev.get("name"):  # a later update without the wrapper's arguments
            name = str(prev["name"])
        if name.lower().replace("_", "").replace(" ", "") == "updatesteps":
            if raw_steps := util.arr(args.get("steps")):
                self.steps_turn = self.steps_turn or 1
                self.b.steps(raw_steps, msg_key=f"steps-{self.steps_turn}")
            return
        merged = {**util.obj(prev.get("args")), **args} if prev else args
        self.tools[tid] = {"name": name, "args": merged}
        status = str(u.get("status") or "in_progress").lower()
        done = status in ("completed", "failed", "error", "cancelled")
        self.b.msg(f"tool-{tid}", [tool_block(tid, name, merged)], final=done)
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
            case "agent_message_chunk" | "agent_thought_chunk":
                self._append_chunk("think" if "thought" in kind else "text", util.extract_text(u.get("content")))
            case "tool_call" | "tool_call_update":
                self._on_tool_update(kind, u)
            case "plan":
                self.steps_turn = self.steps_turn or 1
                self.b.steps(util.arr(u.get("entries")), msg_key=f"steps-{self.steps_turn}")
            case "usage_update":
                self._on_usage_update(u)
            case "session_info_update" if u.get("title"):
                self.b.name(str(u["title"]))
            case "current_mode_update" if u.get("currentModeId"):
                self.current_mode = str(u["currentModeId"])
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
        if not (specs := _parse_elicitation(util.obj(params.get("requestedSchema")))):
            self.reply(rid, {"action": "decline"})
            return
        qs: list[Json] = [{"question": s["question"], "options": s["options"],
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

    # ---- /btw & incoming JSON-RPC ----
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

    # ---- slash commands ----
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
        if not (models := list(self.available_models) or self._fallback_models()):
            self.b.note("This ACP agent did not advertise selectable models")
            return
        if not arg:
            self.pick("Which model?", models, self.set_model)
            return
        hits = fuzzy(arg, models, lambda n, _: n, lambda _, mid: mid)
        if len(hits) == 1:
            self.set_model(hits[0][1])
            return
        base, eff = self.split_model_effort(arg)
        if eff and len(bh := fuzzy(base, models, lambda n, _: n, lambda _, mid: mid)) == 1:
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
        self.model = model
        self.b.pref(model=model)
        if self.session_id:
            if "model" in self.config_options:
                self.request("session/set_config_option",
                             {"sessionId": self.session_id, "configId": "model", "value": model},
                             self._on_config_reply, lambda e: self.b.note(f"Couldn't set model: {e.get('message', e)}", err=True))
            else:
                self.request("session/set_model", {"sessionId": self.session_id, "modelId": model})
        self.bar()
        self.b.note(f"Model: {model}")
        if eff:
            self.set_effort(eff)

    def _no_effort_message(self) -> str:
        return "This model has fixed reasoning effort"

    def slash_effort(self, arg: str) -> None:
        items = [o for raw in util.arr(util.obj(self.config_options.get("thought_level")).get("options"))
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
                         {"sessionId": self.session_id, "configId": "thought_level", "value": effort},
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
        if arg:
            raw, low = arg.strip(), arg.strip().lower()
            if low in ("yolo", "bypass", "bypasspermissions"):
                self.set_mode("yolo")
            elif hit := next((cid for name, cid in choices if low in (cid.lower(), name.lower())), ""):
                self.set_mode(hit)
            elif self.available_modes:
                self.set_mode(raw)
            else:
                self.pick(self.MODE_TITLE, choices, self.set_mode)
            return
        self.pick(self.MODE_TITLE, choices, self.set_mode)

    def set_mode(self, mode: str) -> None:
        self.allow_all = False
        self.yolo = mode == "yolo"
        self.mode = "yolo" if self.yolo else ("" if mode == "ask" and not self.available_modes else mode)
        self.b.pref(mode=self.mode, yolo=self.yolo)
        if not self.yolo and self.session_id and self.mode and any(c == self.mode for _, c in self.available_modes):
            self.request("session/set_mode", {"sessionId": self.session_id, "modeId": self.mode})
        self.bar()
        self.b.note(f"Mode: {self.mode or 'ask'}")
