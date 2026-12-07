"""Generic Agent Client Protocol (ACP, JSON-RPC 2.0 over stdio) adapter for third-party / new ACP agents.

Configured via Settings → General → Advanced → ACP agent command (`acp_command`), `DECK_ACP_CMD`, or `--acp-cmd`.
Keeps the five native bridges (claude, codex, opencode, pi, agy) untouched."""
import os
import shlex
import shutil
import threading
import time
from pathlib import Path

from . import util
from .adapter import JsonRpcAdapter, Side, btw_prompt, read_text
from .protocol import Abort, Answer, Command, Json, Say
from .util import WINDOWS


def _split_cmd(cmd: str) -> list[str]:
    cmd = str(cmd or "").strip()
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


class Acp(JsonRpcAdapter):
    """Generic ACP (JSON-RPC 2.0 over stdio) agent adapter."""

    YOLO = "--yolo"
    MODEL_IN_PROTOCOL = True

    def __init__(self, *a):
        super().__init__(*a)
        self.session_id = self.b.prev_resume if self.resume else ""
        self.model = self.b.prefs.get("model") or self.default_model or ""
        self.mode = self.b.prefs.get("mode") or ""
        if "yolo" in self.b.prefs:
            self.yolo = bool(self.b.prefs["yolo"])
        if self.mode == "yolo":
            self.yolo = True
        self.allow_all = False
        self.cmd_str = self.flag("--acp-cmd") or os.environ.get("DECK_ACP_CMD", "").strip()
        self.context_file = self.flag("--deck-context")
        self.computer_mcp = self.flag("--computer-mcp")
        self.context_sent = bool(self.resume and self.session_id)
        self.ready = threading.Event()
        self.lock = threading.Lock()
        self.asks: dict = {}
        self.queue: list[str] = []
        self.capabilities: dict = {}
        self.available_models: list[dict] = []
        self.available_modes: list[dict] = []
        self.turn_id = 0
        self.turn_blocks: list[dict] = []
        self.tools: dict[str, dict] = {}
        self.turn_msg_key = ""

    def _resolve_argv(self) -> list[str]:
        parts = _split_cmd(self.cmd_str)
        if not parts:
            raise SystemExit("No ACP agent command configured (Settings → General → Advanced → ACP agent command)")
        exe = shutil.which(parts[0]) or (parts[0] if Path(parts[0]).is_file() else "")
        if not exe:
            raise SystemExit(f"ACP agent binary not found: {parts[0]}")
        return [exe, *parts[1:], *self.args]

    def _update_bar(self) -> None:
        label = Path(_split_cmd(self.cmd_str)[0]).stem if _split_cmd(self.cmd_str) else "ACP"
        parts = [self.model or label]
        self.b.bar(*parts, mode="yolo" if self.yolo else (self.mode or "ask"))

    def run(self, first: str) -> int:
        argv = self._resolve_argv()
        self.start(argv)
        self.working(True)
        if first:
            self.queue.append(first)
        self.request("initialize", {
            "protocolVersion": 1,
            "clientInfo": {"name": "deck", "version": "1.0"},
            "clientCapabilities": {"fs": {"readTextFile": True, "writeTextFile": True}},
        }, self._on_init, self._on_init_err)
        return self.pump(self.event)

    def _on_init_err(self, err: Json) -> None:
        self.b.note(f"ACP initialize failed: {err.get('message', err)}", err=True)
        self.working(False)

    def _on_init(self, res: Json) -> None:
        self.capabilities = util.obj(res).get("agentCapabilities") or {}
        mcp = util.load_mcp_servers(self.computer_mcp)
        if self.resume and self.session_id and self.capabilities.get("loadSession"):
            self.request("session/load", {"sessionId": self.session_id, "cwd": self.cwd, "mcpServers": mcp},
                         self._on_session, self._on_session_err)
        else:
            self.request("session/new", {"cwd": self.cwd, "mcpServers": mcp}, self._on_session, self._on_session_err)

    def _on_session_err(self, err: Json) -> None:
        if self.resume and self.session_id:
            # Fall back to a fresh session if session/load fails
            self.session_id = ""
            self.resume = False
            self.context_sent = False
            mcp = util.load_mcp_servers(self.computer_mcp)
            self.request("session/new", {"cwd": self.cwd, "mcpServers": mcp}, self._on_session, self._on_session_err)
            return
        self.b.note(f"ACP session failed: {err.get('message', err)}", err=True)
        self.working(False)

    def _on_session(self, res: Json) -> None:
        res = util.obj(res)
        sid = str(res.get("sessionId") or self.session_id or "")
        if sid:
            self.session_id = sid
            self.b.save(resume=sid)
        models = util.obj(res.get("models"))
        if models:
            self.available_models = list(util.arr(models.get("availableModels")))
            if not self.model and models.get("currentModelId"):
                self.model = str(models["currentModelId"])
        modes = util.obj(res.get("modes"))
        if modes:
            self.available_modes = list(util.arr(modes.get("availableModes")))
            if not self.mode and modes.get("currentModeId"):
                self.mode = str(modes["currentModeId"])
        if self.model and any(m.get("modelId") == self.model for m in self.available_models):
            self.request("session/set_model", {"sessionId": self.session_id, "modelId": self.model})
        if self.mode and self.mode != "yolo" and any(m.get("id") == self.mode for m in self.available_modes):
            self.request("session/set_mode", {"sessionId": self.session_id, "modeId": self.mode})
        self._update_bar()
        self.ready.set()
        if not self._drain_queue():
            self.working(False)

    def _drain_queue(self) -> bool:
        with self.lock:
            if self.busy or not self.queue or not self.session_id:
                return False
            text = self.queue.pop(0)
        self._send_prompt(text)
        return True

    def _send_prompt(self, text: str) -> None:
        self.b.user(text)
        payload = text
        if not self.context_sent:
            self.context_sent = True
            if ctx := read_text(self.context_file).strip():
                payload = f"<deck_context>\n{ctx}\n</deck_context>\n\n{text}"
        self.turn_id += 1
        self.turn_msg_key = f"acp-{self.turn_id}"
        self.turn_blocks = []
        self.tools = {}
        self.working(True)
        self.request("session/prompt", {
            "sessionId": self.session_id,
            "prompt": [{"type": "text", "text": payload}],
        }, lambda _res: self._on_prompt_done(None), self._on_prompt_done)

    def _on_prompt_done(self, err: Json | None) -> None:
        if self.turn_blocks:
            self.b.msg(self.turn_msg_key, self.turn_blocks, final=True)
        if err:
            self.b.note(f"ACP error: {err.get('message', err)}", err=True)
        self.working(False)
        self._drain_queue()

    def _append_chunk(self, kind: str, delta: str) -> None:
        if not delta:
            return
        if not self.turn_blocks or self.turn_blocks[-1]["kind"] != kind:
            self.turn_blocks.append({"kind": kind, "text": ""})
        idx = len(self.turn_blocks) - 1
        self.turn_blocks[idx]["text"] += delta
        self.b.delta(self.turn_msg_key, idx, kind, delta)

    def _handle_update(self, u: dict) -> None:
        kind = str(u.get("sessionUpdate") or u.get("type") or "")
        if kind == "agent_message_chunk":
            self._append_chunk("text", util.extract_text(u.get("content")))
        elif kind == "agent_thought_chunk":
            self._append_chunk("think", util.extract_text(u.get("content")))
        elif kind == "plan":
            entries = u.get("entries") or []
            self.b.steps(entries, msg_key=f"{self.turn_msg_key}-steps")
        elif kind == "current_mode_update":
            if m := u.get("currentModeId"):
                self.mode = str(m)
                self.b.pref(mode=self.mode)
                self._update_bar()
        elif kind in ("tool_call", "tool_call_update"):
            tid = str(u.get("toolCallId") or f"tool-{time.monotonic_ns()}")
            title = str(u.get("title") or u.get("kind") or "tool")
            raw_in = u.get("rawInput") if isinstance(u.get("rawInput"), dict) else {}
            if tid not in self.tools:
                blk = {"kind": "tool", "id": tid, "name": title, "args": raw_in}
                self.tools[tid] = blk
                self.turn_blocks.append(blk)
                self.b.msg(self.turn_msg_key, self.turn_blocks, final=False)
            elif raw_in:
                self.tools[tid]["args"] = {**self.tools[tid]["args"], **raw_in}
            status = str(u.get("status") or "").lower()
            out = util.acp_tool_output(u)
            if status in ("completed", "failed", "error") or out:
                self.b.tool_end(tid, out, err=status in ("failed", "error"))

    def _handle_request(self, rid, method: str, params: dict) -> None:
        if method == "session/request_permission":
            opts = params.get("options") or []
            if self.yolo or self.allow_all:
                allow = next(
                    (o for o in opts if "allow" in str(o.get("kind") or o.get("optionId") or "").lower()),
                    opts[0] if opts else None,
                )
                if allow and allow.get("optionId") is not None:
                    self.reply(rid, {"outcome": {"outcome": "selected", "optionId": allow["optionId"]}})
                else:
                    self.reply(rid, {"outcome": {"outcome": "cancelled"}})
                return
            tc = params.get("toolCall") or {}
            title = str(tc.get("title") or "Allow tool action?")
            labels = [str(o.get("name") or o.get("optionId") or "Allow") for o in opts]
            aid = f"acp-perm-{rid}"
            with self.lock:
                self.asks[aid] = ("permission", rid, opts)
            self.b.ask(aid, title, [*labels, "Allow all this session"], skip=True)
            return
        if method == "fs/read_text_file":
            try:
                p = _safe_path(self.cwd, str(params.get("path", "")))
                text = p.read_text(encoding="utf-8", errors="replace")
                line = params.get("line")
                limit = params.get("limit")
                if line is not None or limit is not None:
                    lines = text.splitlines(keepends=True)
                    start = max(0, int(line or 1) - 1)
                    end = start + int(limit) if limit is not None else len(lines)
                    text = "".join(lines[start:end])
                self.reply(rid, {"content": text})
            except (OSError, ValueError) as e:
                self.reply(rid, error=str(e), code=-32000)
            return
        if method == "fs/write_text_file":
            try:
                p = _safe_path(self.cwd, str(params.get("path", "")))
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(str(params.get("content", "")), encoding="utf-8")
                self.reply(rid, {})
            except (OSError, ValueError) as e:
                self.reply(rid, error=str(e), code=-32000)
            return
        self.reply(rid, error=f"method not supported: {method}", code=-32601)

    def run_btw(self, bid: str, question: str) -> None:
        """Answer /btw via ACP session/fork when advertised by the agent."""
        if not self.ready.is_set() or not self.session_id:
            Side(bid).finish(self.b, "Wait for the session to start before using /btw.")
            return
        scaps = util.obj(self.capabilities.get("sessionCapabilities") or self.capabilities.get("session_capabilities"))
        if "fork" not in scaps:
            Side(bid).finish(self.b, "This ACP agent does not advertise session/fork for /btw.")
            return

        def on_fork_err(err: Json) -> None:
            Side(bid).finish(self.b, str(err.get("message") or "ACP /btw fork failed"))

        def on_fork(res: Json) -> None:
            fork_sid = str(util.obj(res).get("sessionId") or "")
            if not fork_sid:
                Side(bid).finish(self.b, "Could not fork session.")
                return
            side = Side(bid)
            self.btw_side(fork_sid, side)

            def finish(pres: Json | None, perr: Json | None) -> None:
                cur = self.btw_end(fork_sid) or side
                if "close" in scaps:
                    self.request("session/close", {"sessionId": fork_sid})
                if util.obj(pres).get("stopReason") == "cancelled":
                    cur.aborted = True
                cur.finish(self.b, str(perr.get("message") or "ACP /btw failed") if perr else None)

            self.request("session/prompt", {
                "sessionId": fork_sid,
                "prompt": [{"type": "text", "text": btw_prompt(question)}],
            }, lambda r: finish(util.obj(r), None), lambda e: finish(None, e))

        self.request("session/fork", {"sessionId": self.session_id, "cwd": self.cwd, "mcpServers": []},
                     on_fork, on_fork_err)

    def btw_cancel(self, key: str, _side: Side) -> None:
        self.notify("session/cancel", {"sessionId": key})

    def event(self, ev: dict) -> None:
        params = util.obj(ev.get("params"))
        sid = params.get("sessionId")
        if "method" in ev and "id" in ev:
            if sid and self.btw_get(sid):
                if ev["method"] == "session/request_permission":
                    self.reply(ev["id"], {"outcome": {"outcome": "cancelled"}})
                else:
                    self.reply(ev["id"], error="Disabled during /btw", code=-32601)
                return
            self._handle_request(ev["id"], str(ev["method"]), params)
            return
        if "id" in ev and ("result" in ev or "error" in ev):
            self.response(ev)
            return
        if ev.get("method") == "session/update":
            upd = params.get("update") if isinstance(params.get("update"), dict) else params
            if sid:
                if side := self.btw_get(sid):
                    if isinstance(upd, dict) and str(upd.get("sessionUpdate") or upd.get("type") or "") == "agent_message_chunk":
                        side.add(self.b, util.extract_text(upd.get("content")))
                    return
                if self.session_id and sid != self.session_id:
                    return
            if isinstance(upd, dict):
                self._handle_update(upd)

    def asking(self) -> bool:
        with self.lock:
            return bool(self.asks) or super().asking()

    def command(self, c: Command) -> None:
        match c:
            case Say(text=raw):
                text = raw.strip()
                if not text:
                    return
                if not self.ready.is_set() or self.busy:
                    with self.lock:
                        self.queue.append(text)
                    return
                self._send_prompt(text)
            case Abort():
                with self.lock:
                    cancelled = list(self.asks.items())
                    self.asks.clear()
                for aid, (kind, rid, _) in cancelled:
                    if kind == "permission":
                        self.reply(rid, {"outcome": {"outcome": "cancelled"}})
                    self.b.answered(aid, "Cancelled")
                if self.session_id:
                    self.notify("session/cancel", {"sessionId": self.session_id})
            case Answer(id=raw_aid, value=val):
                aid = str(raw_aid)
                with self.lock:
                    entry = self.asks.pop(aid, None)
                if not entry:
                    return
                kind, rid, opts = entry
                self.b.answered(aid, value=val)
                self.b.state("working" if self.busy else "your_turn")
                if kind == "permission":
                    if val == "Allow all this session":
                        self.allow_all = True
                        allow = next(
                            (o for o in opts if "allow" in str(o.get("kind") or o.get("optionId") or "").lower()),
                            opts[0] if opts else None,
                        )
                        outcome = {"outcome": "selected", "optionId": allow["optionId"]} if allow else {"outcome": "cancelled"}
                    elif val is None:
                        outcome = {"outcome": "cancelled"}
                    else:
                        match_opt = next((o for o in opts if str(o.get("name") or o.get("optionId")) == str(val)), None)
                        outcome = {"outcome": "selected", "optionId": match_opt["optionId"]} if match_opt else {"outcome": "cancelled"}
                    self.reply(rid, {"outcome": outcome})
            case _:
                pass

    def slash_model(self, arg: str) -> None:
        if not self.available_models:
            self.b.note("This ACP agent did not advertise selectable models")
            return
        if arg:
            self._set_model(arg)
            return
        choices = [(str(m.get("name") or m.get("modelId")), str(m.get("modelId"))) for m in self.available_models]
        self.pick("Model", choices, self._set_model)

    def _set_model(self, mid: str) -> None:
        self.model = str(mid)
        self.b.pref(model=self.model)
        if self.session_id:
            self.request("session/set_model", {"sessionId": self.session_id, "modelId": self.model})
        self._update_bar()

    def slash_mode(self, arg: str) -> None:
        choices = [(str(m.get("name") or m.get("id")), str(m.get("id"))) for m in self.available_modes if m.get("id")]
        if not choices:
            choices = [("Ask before tools", "ask")]
        if not any(cid == "yolo" for _, cid in choices):
            choices.append(("Skip permissions (YOLO)", "yolo"))
        if arg:
            raw = arg.strip()
            low = raw.lower()
            if low in ("yolo", "bypass", "bypasspermissions"):
                self._set_mode("yolo")
                return
            match = next((cid for name, cid in choices if low in (cid.lower(), name.lower())), "")
            if match:
                self._set_mode(match)
                return
            if self.available_modes:
                self._set_mode(raw)
                return
        self.pick("Permission mode", choices, self._set_mode)

    def _set_mode(self, mid: str) -> None:
        mid = str(mid)
        self.allow_all = False
        if mid == "yolo":
            self.yolo = True
            self.mode = "yolo"
            self.b.pref(mode="yolo", yolo=True)
            self._update_bar()
            self.b.note("Mode: yolo")
            return
        self.yolo = False
        self.mode = "" if mid == "ask" and not self.available_modes else mid
        self.b.pref(mode=self.mode, yolo=False)
        if self.session_id and self.mode and any(m.get("id") == self.mode for m in self.available_modes):
            self.request("session/set_mode", {"sessionId": self.session_id, "modeId": self.mode})
        self._update_bar()
        self.b.note(f"Mode: {self.mode or 'ask'}")
