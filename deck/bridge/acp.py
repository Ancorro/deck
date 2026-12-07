"""Generic Agent Client Protocol (ACP, JSON-RPC 2.0 over stdio) adapter for third-party / new ACP agents.

Configured via Settings → General → Advanced → ACP agent command (`acp_command`), `DECK_ACP_CMD`, or `--acp-cmd`.
Keeps the five native bridges (claude, codex, opencode, pi, agy) untouched."""
import json
import os
import shlex
import shutil
import threading
import time
from pathlib import Path

from .adapter import JsonRpcAdapter, btw_prompt
from .protocol import Abort, Answer, Command, Say
from .util import WINDOWS


def _split_cmd(cmd: str) -> list[str]:
    cmd = str(cmd or "").strip()
    if not cmd:
        return []
    parts = shlex.split(cmd, posix=not WINDOWS)
    if WINDOWS:
        parts = [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'") else p for p in parts]
    return parts


def _load_mcp_servers(path: str) -> list[dict]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for name, cfg in (raw.get("mcpServers") or {}).items():
        if not isinstance(cfg, dict) or not cfg.get("command"):
            continue
        env_raw = cfg.get("env") or {}
        env = [{"name": str(k), "value": str(v)} for k, v in env_raw.items()] if isinstance(env_raw, dict) else []
        out.append({
            "name": str(name),
            "command": str(cfg["command"]),
            "args": [str(a) for a in cfg.get("args") or []],
            "env": env,
        })
    return out


def _extract_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if content.get("type") == "text":
            return str(content.get("text") or "")
        if isinstance(content.get("content"), dict):
            return _extract_text(content["content"])
        return str(content.get("text") or content.get("output") or "")
    if isinstance(content, list):
        return "\n".join(p for item in content if (p := _extract_text(item)))
    return ""


def _tool_output(u: dict) -> str:
    text = _extract_text(u.get("content"))
    if not text and u.get("rawOutput") not in (None, "", {}):
        raw = u["rawOutput"]
        if isinstance(raw, str):
            text = raw
        elif isinstance(raw, dict):
            val = raw.get("output") or raw.get("stdout") or raw.get("content") or raw.get("error") or raw.get("message")
            text = val if isinstance(val, str) else json.dumps(raw, ensure_ascii=False)
        else:
            text = json.dumps(raw, ensure_ascii=False)
    return text.replace("\r\n", "\n").strip("\n")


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
        self.cmd_str = self._pop_flag("--acp-cmd") or os.environ.get("DECK_ACP_CMD", "").strip()
        self.context_file = self._pop_flag("--deck-context")
        self.computer_mcp = self._pop_flag("--computer-mcp")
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
        self._btw_sessions: dict[str, dict] = {}

    def _pop_flag(self, flag: str) -> str:
        if flag in self.args:
            i = self.args.index(flag)
            if i + 1 < len(self.args):
                val = self.args[i + 1]
                del self.args[i:i + 2]
                return val
        return ""

    def _resolve_argv(self) -> list[str]:
        parts = _split_cmd(self.cmd_str)
        if not parts:
            raise SystemExit("No ACP agent command configured (Settings → General → Advanced → ACP agent command)")
        exe = shutil.which(parts[0]) or (parts[0] if Path(parts[0]).is_file() else "")
        if not exe:
            raise SystemExit(f"ACP agent binary not found: {parts[0]}")
        return [exe, *parts[1:], *self.args]

    def _deck_context(self) -> str:
        if not self.context_file:
            return ""
        try:
            return Path(self.context_file).read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def rpc_req(self, method: str, params: dict, then=None):
        return self.rpc({"jsonrpc": "2.0", "method": method, "params": params}, then=then)

    def notify(self, method: str, params: dict) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def reply_ok(self, rid, result: dict) -> None:
        self.send({"jsonrpc": "2.0", "id": rid, "result": result})

    def reply_err(self, rid, code: int, message: str) -> None:
        self.send({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})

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
        self.rpc_req("initialize", {
            "protocolVersion": 1,
            "clientInfo": {"name": "deck", "version": "1.0"},
            "clientCapabilities": {"fs": {"readTextFile": True, "writeTextFile": True}},
        }, then=self._on_init)
        return self.pump()

    def _on_init(self, res: dict, err: dict | None) -> None:
        if err:
            self.b.note(f"ACP initialize failed: {err.get('message', err)}", err=True)
            self.working(False)
            return
        self.capabilities = (res or {}).get("agentCapabilities") or {}
        mcp = _load_mcp_servers(self.computer_mcp) if self.computer_mcp else []
        if self.resume and self.session_id and self.capabilities.get("loadSession"):
            self.rpc_req("session/load", {"sessionId": self.session_id, "cwd": self.cwd, "mcpServers": mcp},
                         then=self._on_session)
        else:
            self.rpc_req("session/new", {"cwd": self.cwd, "mcpServers": mcp}, then=self._on_session)

    def _on_session(self, res: dict, err: dict | None) -> None:
        if err:
            if self.resume and self.session_id:
                # Fall back to a fresh session if session/load fails
                self.session_id = ""
                self.resume = False
                self.context_sent = False
                mcp = _load_mcp_servers(self.computer_mcp) if self.computer_mcp else []
                self.rpc_req("session/new", {"cwd": self.cwd, "mcpServers": mcp}, then=self._on_session)
                return
            self.b.note(f"ACP session failed: {err.get('message', err)}", err=True)
            self.working(False)
            return
        res = res or {}
        sid = str(res.get("sessionId") or self.session_id or "")
        if sid:
            self.session_id = sid
            self.b.save(resume=sid)
        models = res.get("models") or {}
        if isinstance(models, dict):
            self.available_models = list(models.get("availableModels") or [])
            if not self.model and models.get("currentModelId"):
                self.model = str(models["currentModelId"])
        modes = res.get("modes") or {}
        if isinstance(modes, dict):
            self.available_modes = list(modes.get("availableModes") or [])
            if not self.mode and modes.get("currentModeId"):
                self.mode = str(modes["currentModeId"])
        if self.model and any(m.get("modelId") == self.model for m in self.available_models):
            self.rpc_req("session/set_model", {"sessionId": self.session_id, "modelId": self.model})
        if self.mode and self.mode != "yolo" and any(m.get("id") == self.mode for m in self.available_modes):
            self.rpc_req("session/set_mode", {"sessionId": self.session_id, "modeId": self.mode})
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
            ctx = self._deck_context()
            if ctx:
                payload = f"<deck_context>\n{ctx}\n</deck_context>\n\n{text}"
        self.turn_id += 1
        self.turn_msg_key = f"acp-{self.turn_id}"
        self.turn_blocks = []
        self.tools = {}
        self.working(True)
        self.rpc_req("session/prompt", {
            "sessionId": self.session_id,
            "prompt": [{"type": "text", "text": payload}],
        }, then=self._on_prompt_done)

    def _on_prompt_done(self, _res: dict, err: dict | None) -> None:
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
            self._append_chunk("text", _extract_text(u.get("content")))
        elif kind == "agent_thought_chunk":
            self._append_chunk("think", _extract_text(u.get("content")))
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
            out = _tool_output(u)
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
                    self.reply_ok(rid, {"outcome": {"outcome": "selected", "optionId": allow["optionId"]}})
                else:
                    self.reply_ok(rid, {"outcome": {"outcome": "cancelled"}})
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
                self.reply_ok(rid, {"content": text})
            except Exception as e:
                self.reply_err(rid, -32000, str(e))
            return
        if method == "fs/write_text_file":
            try:
                p = _safe_path(self.cwd, str(params.get("path", "")))
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(str(params.get("content", "")), encoding="utf-8")
                self.reply_ok(rid, {})
            except Exception as e:
                self.reply_err(rid, -32000, str(e))
            return
        self.reply_err(rid, -32601, f"method not supported: {method}")

    def run_btw(self, btw_id: str, question: str) -> None:
        """Answer /btw via ACP session/fork when advertised by the agent."""
        if not self.ready.is_set() or not self.session_id:
            self.b.btw_done(btw_id, "Wait for the session to start before using /btw.", err=True)
            return
        scaps = self.capabilities.get("sessionCapabilities") or self.capabilities.get("session_capabilities") or {}
        if not isinstance(scaps, dict) or "fork" not in scaps:
            self.b.btw_done(btw_id, "This ACP agent does not advertise session/fork for /btw.", err=True)
            return

        def on_fork(res, err):
            if err or not isinstance(res, dict) or not res.get("sessionId"):
                msg = (err.get("message") if isinstance(err, dict) else str(err)) if err else "Could not fork session."
                self.b.btw_done(btw_id, str(msg or "ACP /btw fork failed"), err=True)
                return
            fork_sid = str(res["sessionId"])
            st = {"id": btw_id, "text": "", "aborted": False, "prompting": True}
            with self._btw_lock:
                self._btw_sessions[fork_sid] = st

            def on_done(pres, perr):
                with self._btw_lock:
                    cur = self._btw_sessions.pop(fork_sid, st)
                if "close" in scaps:
                    self.rpc_req("session/close", {"sessionId": fork_sid})
                text = cur["text"].strip()
                stop = pres.get("stopReason") if isinstance(pres, dict) else ""
                if cur["aborted"] or stop == "cancelled":
                    self.b.btw_done(btw_id, f"{text}\n\n*(Stopped)*".strip() if text else "Stopped")
                elif perr:
                    emsg = perr.get("message") if isinstance(perr, dict) else str(perr)
                    self.b.btw_done(btw_id, str(emsg or "ACP /btw failed"), err=True)
                else:
                    self.b.btw_done(btw_id, text or "(no response)")

            self.rpc_req("session/prompt", {
                "sessionId": fork_sid,
                "prompt": [{"type": "text", "text": btw_prompt(question)}],
            }, then=on_done)

        self.rpc_req("session/fork", {"sessionId": self.session_id, "cwd": self.cwd, "mcpServers": []}, then=on_fork)

    def btw_abort(self, btw_id: str) -> None:
        super().btw_abort(btw_id)
        to_cancel: list[str] = []
        with self._btw_lock:
            for fsid, st in self._btw_sessions.items():
                if not btw_id or st["id"] == btw_id:
                    st["aborted"] = True
                    to_cancel.append(fsid)
        for fsid in to_cancel:
            self.notify("session/cancel", {"sessionId": fsid})

    def event(self, ev: dict) -> None:
        params = ev.get("params") or {}
        sid = params.get("sessionId")
        btw_sessions = getattr(self, "_btw_sessions", None)
        if "method" in ev and "id" in ev:
            is_btw = False
            if sid and btw_sessions:
                with self._btw_lock:
                    is_btw = sid in btw_sessions
            if is_btw:
                if ev["method"] == "session/request_permission":
                    self.reply_ok(ev["id"], {"outcome": {"outcome": "cancelled"}})
                else:
                    self.reply_err(ev["id"], -32601, "Disabled during /btw")
                return
            self._handle_request(ev["id"], ev["method"], params)
            return
        if "id" in ev and ("result" in ev or "error" in ev):
            then = self.pop_pending(ev["id"])
            if then:
                then(ev.get("result"), ev.get("error"))
            return
        if ev.get("method") == "session/update":
            upd = params.get("update") if isinstance(params.get("update"), dict) else params
            if sid:
                btw = None
                if btw_sessions:
                    with self._btw_lock:
                        btw = btw_sessions.get(sid)
                if btw is not None:
                    if btw.get("prompting") and isinstance(upd, dict):
                        kind = str(upd.get("sessionUpdate") or upd.get("type") or "")
                        if kind == "agent_message_chunk":
                            delta = _extract_text(upd.get("content"))
                            if delta:
                                btw["text"] += delta
                                self.b.btw_delta(btw["id"], delta)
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
                        self.reply_ok(rid, {"outcome": {"outcome": "cancelled"}})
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
                    self.reply_ok(rid, {"outcome": outcome})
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
            self.rpc_req("session/set_model", {"sessionId": self.session_id, "modelId": self.model})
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
            self.rpc_req("session/set_mode", {"sessionId": self.session_id, "modeId": self.mode})
        self._update_bar()
        self.b.note(f"Mode: {self.mode or 'ask'}")
