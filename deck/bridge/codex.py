"""Codex's adapter: codex app-server (JSON-RPC over stdio)."""
import json
import os
import re
import shlex
import subprocess
import threading
import time
import tomllib
import urllib.parse
import urllib.request
from pathlib import Path

from . import util
from .adapter import JsonRpcAdapter, btw_prompt
from .protocol import Abort, Answer, Command, Rename, Say
from .util import OUT_LIMIT


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward a login token to a redirected host.


def live_models(args):
    """The ChatGPT account's current Codex catalog; None lets app-server handle other providers or failures."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        config_path = home / "config.toml"
        config = tomllib.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
        if (config.get("model_provider", "openai") != "openai" or config.get("profile") or
                any("model_provider" in a or a in ("--profile", "-p") or a.startswith("--profile=") for a in args)):
            return None
        auth = json.loads((home / "auth.json").read_text(encoding="utf-8"))
        if auth.get("auth_mode") != "chatgpt":
            return None
        token = auth["tokens"]["access_token"]
        version = subprocess.run([*util.resolve("codex"), "--version"], capture_output=True, text=True,
                                 timeout=10, check=True, **util.SUBPROCESS_KW).stdout.strip().split()[-1]
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-zA-Z0-9.\-]+)?", version):
            return None
        url = "https://chatgpt.com/backend-api/codex/models?" + urllib.parse.urlencode({"client_version": version})
        headers = {"Authorization": "Bearer " + token}
        if auth["tokens"].get("account_id"):
            headers["ChatGPT-Account-Id"] = auth["tokens"]["account_id"]
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=10) as response:
            data = json.load(response)
        models = [{"model": m["slug"], "displayName": m.get("display_name") or m["slug"],
                   "supportedReasoningEfforts": [{"reasoningEffort": x["effort"]}
                                                 for x in m.get("supported_reasoning_levels", []) if x.get("effort")]}
                  for m in data["models"] if m.get("visibility") == "list" and m.get("slug")]
        return {"data": models} if models else None
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, subprocess.SubprocessError):
        return None


def shell_command(cmd: str) -> str:
    """Codex runs commands through a shell; show what ran inside it. Its command line is POSIX-quoted, single and double
    quotes mixed ('a '"'b'"' c' for a 'b' c), so it is split as a shell would."""
    try:
        parts = shlex.split(cmd)
    except ValueError:
        parts = []
    if len(parts) >= 2 and parts[-2] in ("-Command", "-lc", "-c"):
        return parts[-1]
    m = re.search(r"""-(?:Command|lc|c) (['"])(.*)\1\s*$""", cmd, re.S)
    return m.group(2) if m else cmd


class Codex(JsonRpcAdapter):
    """codex app-server: JSON-RPC over stdio. A thread is the conversation, a turn one request; items (messages,
    commands, file changes, tool calls) start, stream and complete; approvals are requests from the server."""
    YOLO = "--dangerously-bypass-approvals-and-sandbox"

    MODEL_IN_PROTOCOL = True
    MODES = (
        ("Read-only (ask)", "read-only"),
        ("Workspace write (ask)", "workspace-write"),
        ("Workspace write (auto)", "auto"),
        ("Skip permissions (YOLO)", "yolo"),
    )
    MODE_SPECS = {
        "read-only": ("on-request", "read-only", {"type": "readOnly"}),
        "workspace-write": ("on-request", "workspace-write", {"type": "workspaceWrite"}),
        "auto": ("never", "workspace-write", {"type": "workspaceWrite"}),
        "yolo": ("never", "danger-full-access", {"type": "dangerFullAccess"}),
    }
    MODE_ALIASES = {
        "ask": "workspace-write",
        "default": "workspace-write",
        "readonly": "read-only",
        "plan": "read-only",
        "bypass": "yolo",
        "bypasspermissions": "yolo",
        "danger-full-access": "yolo",
    }

    def __init__(self, *a):
        super().__init__(*a)
        self.thread, self.turn, self.queue, self.asks = None, None, [], {}
        self._qlock = threading.RLock()
        self._btw_threads: dict[str, dict] = {}
        self._btw_err_cbs: dict[int, object] = {}
        self.stop_pending = False  # Stop can arrive before turn/started supplies its id.
        self.parts = ["", "", ""]  # the bar: model, effort, mode
        self.goal = ""  # the bar's Goal chip (set_goal)
        self.usage, self.limits, self.outputs, self._out_at = {}, {}, {}, {}
        self._limits_at = 0.0
        self._limits_ts = 0.0
        self._limits_mtime = 0.0
        self._limits_cache_path = self.b.out_path.parent / ".codex-limits.json"
        self.model = self.b.prefs.get("model") or self.default_model
        self.effort = self.b.prefs.get("effort")  # /model, /effort: sent with each turn
        if "yolo" in self.b.prefs:
            self.yolo = bool(self.b.prefs["yolo"])
        saved_mode = self.b.prefs.get("mode")
        self.mode = saved_mode if saved_mode in self.MODE_SPECS else ""
        if self.mode:
            self.yolo = self.mode == "yolo"
        self._mode_override = False
        self.fresh = False  # already fell back to a new thread
        self.instructions = ""
        if "--deck-context" in self.args:
            i = self.args.index("--deck-context")
            if i + 1 < len(self.args):
                try:
                    self.instructions = Path(self.args[i + 1]).read_text(encoding="utf-8")
                except OSError:
                    self.instructions = ""
                del self.args[i:i + 2]
        self.start([*util.resolve("codex"), "app-server", *self.args])

    def _request_or_err(self, method: str, params: dict, then=None, *, on_error=None):
        if on_error is not None and getattr(self.request, "__func__", None) is Codex.request:
            return self.request(method, params, then, on_error=on_error)
        return self.request(method, params, then)

    def request(self, method: str, params: dict, then=None, *, on_error=None):
        def register_err(rid) -> None:
            if on_error is not None:
                with self._btw_lock:
                    self._btw_err_cbs[rid] = on_error

        return self.rpc({"jsonrpc": "2.0", "method": method, "params": params}, then, before_send=register_err)

    def run_btw(self, btw_id: str, question: str) -> None:
        """Answer /btw on an ephemeral forked Codex thread inside the active app-server."""
        with self._qlock:
            tid = self.thread
        if not tid:
            self.b.btw_done(btw_id, "Wait for the session to start before using /btw.", err=True)
            return

        def fail(msg: str) -> None:
            self.b.btw_done(btw_id, msg or "Codex /btw failed", err=True)

        def on_fork(res: dict) -> None:
            fork_tid = (res.get("thread") or {}).get("id")
            if not fork_tid:
                return fail("Codex did not return a forked thread id.")
            state = {"id": btw_id, "text": "", "turn_id": None, "aborted": False}
            with self._btw_lock:
                self._btw_threads[fork_tid] = state
            turn_params = {
                "threadId": fork_tid,
                "input": [{"type": "text", "text": btw_prompt(question)}],
                "approvalPolicy": "never",
                "sandboxPolicy": {"type": "readOnly"},
                **({"model": self.model} if self.model else {}),
            }

            def on_turn_err(msg: str) -> None:
                with self._btw_lock:
                    self._btw_threads.pop(fork_tid, None)
                fail(msg)

            self.request("turn/start", turn_params, on_error=on_turn_err)

        fork_params = {
            "threadId": tid,
            "ephemeral": True,
            "excludeTurns": True,
            "cwd": self.cwd,
            "sandbox": "read-only",
            "approvalPolicy": "never",
            **({"model": self.model} if self.model else {}),
        }
        self.request("thread/fork", fork_params, on_fork, on_error=fail)

    def btw_abort(self, btw_id: str) -> None:
        super().btw_abort(btw_id)
        to_cancel: list[tuple[str, str]] = []
        with self._btw_lock:
            for tid, st in self._btw_threads.items():
                if not btw_id or st["id"] == btw_id:
                    st["aborted"] = True
                    if st.get("turn_id"):
                        to_cancel.append((tid, st["turn_id"]))
        for tid, turn_id in to_cancel:
            self.request("turn/interrupt", {"threadId": tid, "turnId": turn_id})

    def _btw_event(self, tid: str, method: str, params: dict, req_id=None) -> bool:
        threads = getattr(self, "_btw_threads", None)
        if not threads:
            return False
        with self._btw_lock:
            st = threads.get(tid)
        if st is None:
            return False
        if req_id is not None:
            # Never allow tool approvals or user-input prompts from a /btw side question.
            if method == "item/tool/requestUserInput":
                self.send({"jsonrpc": "2.0", "id": req_id, "result": {"answers": {}}})
            elif method == "item/permissions/requestApproval":
                self.send({"jsonrpc": "2.0", "id": req_id, "result": {"permissions": {}}})
            else:
                self.send({"jsonrpc": "2.0", "id": req_id, "result": {"decision": "decline"}})
            return True
        if method == "turn/started":
            turn_id = (params.get("turn") or {}).get("id")
            with self._btw_lock:
                st["turn_id"] = turn_id
                aborted = st["aborted"]
            if aborted and turn_id:
                self.request("turn/interrupt", {"threadId": tid, "turnId": turn_id})
        elif method in ("item/agentMessage/delta", "item/plan/delta"):
            delta = params.get("delta", "")
            if delta:
                with self._btw_lock:
                    st["text"] += delta
                self.b.btw_delta(st["id"], delta)
        elif method == "item/completed":
            it = params.get("item") or {}
            if it.get("type") in ("agentMessage", "plan") and it.get("text"):
                with self._btw_lock:
                    if not st["text"]:
                        st["text"] = str(it["text"])
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            with self._btw_lock:
                st = self._btw_threads.pop(tid, st)
            text = st["text"].strip()
            status = turn.get("status")
            if st["aborted"] or status == "interrupted":
                self.b.btw_done(st["id"], f"{text}\n\n*(Stopped)*".strip() if text else "Stopped")
            elif status == "failed":
                err_msg = ((turn.get("error") or {}).get("message")) or "The side question failed"
                self.b.btw_done(st["id"], err_msg, err=True)
            else:
                self.b.btw_done(st["id"], text or "(no response)")
        return True

    def policy(self) -> dict:
        if self.mode in self.MODE_SPECS:
            approval, sandbox, _ = self.MODE_SPECS[self.mode]
            policy = {"approvalPolicy": approval, "sandbox": sandbox}
        elif self.yolo:
            policy = {"approvalPolicy": "never", "sandbox": "danger-full-access"}
        else:
            policy = {"approvalPolicy": "on-request", "sandbox": "workspace-write"}
        return {**policy, **({"developerInstructions": self.instructions} if self.instructions else {})}

    def _sync_cached_limits(self) -> None:
        try:
            st = self._limits_cache_path.stat()
            if st.st_mtime == self._limits_mtime:
                return
            data = json.loads(self._limits_cache_path.read_text(encoding="utf-8"))
            ts = float(data.get("ts") or 0.0)
            lim = data.get("limits")
            if isinstance(lim, dict) and ts > self._limits_ts:
                self._limits_mtime = st.st_mtime
                self._limits_ts = ts
                self._limits_at = max(self._limits_at, ts)
                self.limits.update({k: v for k, v in lim.items() if v is not None})
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def _write_cached_limits(self, ts: float) -> None:
        tmp = self._limits_cache_path.with_name(f".codex-limits.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps({"ts": ts, "limits": self.limits}), encoding="utf-8")
            os.replace(tmp, self._limits_cache_path)
            self._limits_mtime = self._limits_cache_path.stat().st_mtime
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def bar(self) -> None:
        self._sync_cached_limits()
        parts = self.parts[:2]
        window = self.usage.get("modelContextWindow")
        used = (self.usage.get("last") or {}).get("totalTokens")
        if window and used is not None:
            parts.append(f"Context {round(100 * used / window)}% used")
        for key in ("primary", "secondary"):
            limit = self.limits.get(key) or {}
            if limit.get("usedPercent") is None:
                continue
            minutes = limit.get("windowDurationMins")
            label = f"{minutes // 1440}d" if minutes and minutes % 1440 == 0 else \
                f"{minutes // 60}h" if minutes and minutes % 60 == 0 else f"{minutes}m" if minutes else key
            parts.append(f"{label} {limit['usedPercent']}% used")
        self.b.bar(*parts, *([self.goal] if self.goal else []), mode=self.parts[2])

    def rate_limits(self, res: dict) -> None:
        # Rolling updates are sparse: unavailable metadata doesn't erase the previous snapshot.
        fresh = {k: v for k, v in (res.get("rateLimits") or {}).items() if v is not None}
        if fresh:
            self.limits.update(fresh)
            now = time.time()
            self._limits_at = now
            self._limits_ts = now
            self._write_cached_limits(now)
        self.bar()

    def command(self, c: Command) -> None:
        match c:
            case Rename(title=title) if self.thread:  # the tab renamed: so is the thread, as /resume and Codex's own lists show it
                self.request("thread/name/set", {"threadId": self.thread, "name": title})
            case Say(text=text) if text.strip():
                with self._qlock:
                    if not self.thread:
                        self.queue.append(text)
                        return
                    thread = self.thread
                inp = [{"type": "text", "text": text}]
                if self.turn:  # typed while working: steers the running turn
                    self.request("turn/steer", {"threadId": thread, "expectedTurnId": self.turn, "input": inp})
                else:
                    mode_params = {}
                    if self._mode_override and self.mode in self.MODE_SPECS:
                        approval, _, sandbox_policy = self.MODE_SPECS[self.mode]
                        mode_params = {"approvalPolicy": approval, "sandboxPolicy": sandbox_policy}
                    def on_start_err(msg: str) -> None:
                        self.b.note(msg, err=True)
                        if not self.turn:
                            self.working(False)

                    self._request_or_err("turn/start", {"threadId": thread, "input": inp,
                                                        **({"model": self.model} if self.model else {}),
                                                        **({"effort": self.effort} if self.effort else {}),
                                                        **mode_params}, on_error=on_start_err)
                    self.working(True)
            case Abort() if self.turn:
                self.request("turn/interrupt", {"threadId": self.thread, "turnId": self.turn})
            case Abort() if self.busy:
                self.stop_pending = True
                if not self.turn:
                    self.working(False)
            case Answer(id=aid, value=v):
                with self._qlock:
                    rid = self.asks.pop(aid, None)
                if rid is not None:
                    if isinstance(rid, tuple):  # extra permissions: granted for this turn or the session, or none
                        rid, asked = rid
                        grant = {"permissions": asked, "scope": "session" if v == "Allow for session" else "turn"}
                        self.send({"jsonrpc": "2.0", "id": rid,
                                   "result": grant if v in ("Allow", "Allow for session") else {"permissions": {}}})
                    else:
                        decision = {"Allow": "accept", "Allow for session": "acceptForSession"}.get(v, "decline")
                        self.send({"jsonrpc": "2.0", "id": rid, "result": {"decision": decision}})
                    self.b.answered(aid)
                    self.b.state("working")
            case _:
                pass

    def item(self, it: dict, done: bool) -> None:
        kind, iid = it.get("type"), it.get("id")
        if kind == "userMessage":
            if done:
                self.b.user(util.text_of(it.get("content")))
        elif kind in ("agentMessage", "plan"):
            if done:
                self.b.msg(iid, [{"kind": "text", "text": it.get("text", "")}])
        elif kind == "reasoning":
            if done:
                self.b.msg(iid, [{"kind": "think", "text": "\n\n".join(it.get("summary") or it.get("content") or [])}])
        elif kind == "contextCompaction":
            self.b.note("Compacted the conversation" if done else "Compacting the conversation…")
        elif kind in ("commandExecution", "fileChange", "mcpToolCall", "webSearch", "dynamicToolCall",
                      "collabAgentToolCall", "collabToolCall", "imageView"):
            if kind == "commandExecution":
                name, args = "shell", {"command": shell_command(it.get("command", ""))}
            elif kind == "fileChange":
                name, args = "edit", {"path": ", ".join(ch.get("path", "") for ch in it.get("changes") or [])}
            elif kind == "webSearch":
                name, args = "web_search", it.get("action") or {"query": it.get("query", "")}
            elif kind in ("collabAgentToolCall", "collabToolCall"):
                name = it.get("tool") or "agent"
                keys = ("prompt", "receiverThreadIds", "receiverThreadId", "model", "reasoningEffort")
                args = {k: it[k] for k in keys if it.get(k)}
            elif kind == "imageView":
                name, args = "view_image", {"path": it.get("path", "")}
            else:
                name = ".".join(x for x in (it.get("server") or it.get("namespace"), it.get("tool")) if x)
                args = it.get("arguments") or {}
            self.b.msg(iid, [{"kind": "tool", "id": iid, "name": name, "args": args}], final=done)
            if kind == "commandExecution" and not done and it.get("aggregatedOutput"):
                # A fast first chunk can be bundled into item/started instead of a separate delta.
                out = it["aggregatedOutput"]
                if len(out) > OUT_LIMIT:
                    out = out[:OUT_LIMIT // 2] + "\n…\n" + out[-OUT_LIMIT // 2:]
                self.outputs[iid] = out
                self.b.tool_end(iid, out)
            if done:
                if kind == "commandExecution":
                    out = it.get("aggregatedOutput")
                    self.b.tool_end(iid, out if out is not None else self.outputs.get(iid, ""),
                                    it.get("exitCode") not in (0, None) or it.get("status") == "failed")
                    self.outputs.pop(iid, None)
                    self._out_at.pop(iid, None)
                elif kind == "fileChange":
                    self.b.tool_end(iid, "\n".join(ch.get("diff", "") for ch in it.get("changes") or []),
                                    it.get("status") == "failed")
                elif kind == "mcpToolCall":
                    self.b.tool_end(iid, it.get("error") or it.get("result") or "", bool(it.get("error")))
                elif kind == "dynamicToolCall":
                    self.b.tool_end(iid, it.get("contentItems") or "", it.get("success") is False)
                elif kind in ("collabAgentToolCall", "collabToolCall"):
                    self.b.tool_end(iid, it.get("agentsStates") or it.get("agentStatus") or it.get("status") or "",
                                    it.get("status") == "failed")
                else:
                    self.b.tool_end(iid, "")

    def thread_ready(self, res: dict) -> None:
        th = res.get("thread") or {}
        tid = th.get("id")
        if tid:
            self.b.save(resume=tid)
        sandbox = res.get("sandbox", {}).get("type") if isinstance(res.get("sandbox"), dict) else res.get("sandbox")
        mode = self.mode or ("yolo" if self.yolo else sandbox or "workspace-write")
        self.parts = [self.model or res.get("model"), self.effort or res.get("reasoningEffort"), mode]
        self.bar()
        if not self.parts[1]:  # the model's own default: Codex leaves it out, so the bar showed no effort
            def default(res):
                m = next((m for m in (res or {}).get("data") or [] if self.parts[0] in (m.get("model"), m.get("id"))), None)
                if m and m.get("defaultReasoningEffort") and not self.parts[1]:
                    self.parts[1] = m["defaultReasoningEffort"]
                    self.bar()
            self.request("model/list", {}, default)
        self.b.name(th.get("name"))
        for turn in th.get("turns") or []:
            for it in turn.get("items") or []:
                self.item(it, done=True)
        self.b.state("your_turn")
        with self._qlock:
            self.thread = tid
            queued, self.queue = self.queue, []
            for text in queued:
                self.command(Say(text))

    def started(self, _res=None) -> None:
        self.send({"jsonrpc": "2.0", "method": "initialized"})
        self.request("account/rateLimits/read", {}, self.rate_limits)
        if self.resume and self.b.prev_resume:  # this session's own thread (by its file, if it moved here)
            path = self.b.moved.get("path") if self.b.moved.get("id") == self.b.prev_resume else ""
            self.request("thread/resume", {"threadId": self.b.prev_resume, **({"path": path} if path else {}),
                                           "cwd": self.cwd, **self.policy()}, self.thread_ready)
        elif self.resume:  # no saved thread: the folder's newest
            self.request("thread/list", {"cwd": self.cwd, "limit": 1, "sortKey": "updated_at"}, self.resume_newest)
        else:
            self.request("thread/start", {"cwd": self.cwd, **self.policy()}, self.thread_ready)

    def resume_newest(self, res: dict) -> None:
        data = (res or {}).get("data") or []
        if not data:  # nothing to continue in this folder: a new conversation
            self.request("thread/start", {"cwd": self.cwd, **self.policy()}, self.thread_ready)
            return
        self.request("thread/resume", {"threadId": data[0]["id"], "cwd": self.cwd, **self.policy()}, self.thread_ready)

    @staticmethod
    def threads(res: dict) -> list[tuple[str, str]]:
        """A thread/list reply as conversations: (title, thread id), subagents' threads left out."""
        return [(th.get("name") or th.get("preview") or "", th["id"]) for th in (res or {}).get("data") or []
                if th.get("id") and not th.get("parentThreadId")]

    def slash_resume(self, arg: str) -> None:
        # the base's conversations() is synchronous, but Codex answers on run()'s thread: pick when the list arrives
        def then(res):
            convs = self.threads(res)
            if arg:
                convs = [c for c in convs if arg.lower() in c[0].lower() or arg == c[1]]
            self.pick("Resume which conversation?", convs[:12], self.switch)
        self.request("thread/list", {"cwd": self.cwd, "limit": 30, "sortKey": "updated_at"}, then)

    def slash_compact(self, _arg: str) -> None:
        if self.thread:
            self.request("thread/compact/start", {"threadId": self.thread})

    def slash_goal(self, arg: str) -> None:
        """/goal <objective>: Codex keeps working till it is met; /goal clear, pause, resume; /goal alone: the goal now.
        A typed /goal would only reach the model as text: the app server takes it as a thread request."""
        if not self.thread:
            return self.b.note("The session must start before you can set a goal.")
        word = arg.lower()
        if word in ("clear", "stop"):
            return self.request("thread/goal/clear", {"threadId": self.thread, "origin": "user"})
        if not arg:
            return self.request("thread/goal/get", {"threadId": self.thread},
                                lambda res: self.b.note(self.goal_text(res.get("goal")) or "No goal is currently set."))
        st = {"pause": "paused", "resume": "active"}.get(word)
        def on_goal_err(msg: str) -> None:
            self.b.note(msg, err=True)
            if not self.turn:
                self.working(False)

        self._request_or_err("thread/goal/set", {"threadId": self.thread, "origin": "user",
                                                 **({"status": st} if st else {"objective": arg, "status": "active"})},
                             lambda res: self.set_goal(res.get("goal")), on_error=on_goal_err)
        if not st or st == "active":
            self.working(True)  # it starts on the goal at once

    @staticmethod
    def goal_text(g) -> str:
        return f"Goal ({g.get('status')}): {g.get('objective')}" if g else ""

    def set_goal(self, g) -> None:
        """The bar's Goal chip: the objective while active, its status otherwise; gone once complete or cleared."""
        if g and g.get("status") == "complete" and self.goal:
            self.b.note("Goal met")
        if not g or g.get("status") == "complete":
            self.goal = ""
        else:
            o = str(g.get("objective") or "")
            status = "" if g.get("status") == "active" else " " + str(g.get("status"))
            self.goal = f"Goal{status}: {o[:60]}{'…' if len(o) > 60 else ''}"
        self.bar()

    def set_model(self, model: str) -> None:
        self.model = self.parts[0] = model  # Codex takes it with the next turn
        self.b.pref(model=model)
        self.bar()
        self.b.note(f"Model: {model} (from the next message)")
        self.b.state("your_turn")

    def set_effort(self, effort: str) -> None:
        self.effort = self.parts[1] = effort
        self.b.pref(effort=effort)
        self.bar()
        self.b.note(f"Effort: {effort} (from the next message)")
        self.b.state("your_turn")

    def slash_mode(self, arg: str) -> None:
        raw = arg.strip().lower()
        norm = raw if raw in self.MODE_SPECS else self.MODE_ALIASES.get(raw, "")
        if not norm:
            return self.pick("Permission mode", list(self.MODES), self.slash_mode)
        self.mode = norm
        self.yolo = norm == "yolo"
        self._mode_override = True
        self.b.pref(mode=norm, yolo=self.yolo)
        self.parts[2] = norm
        self.bar()
        self.b.note(f"Mode: {norm} (from the next message)")
        self.b.state("your_turn")

    def slash_effort(self, arg: str) -> None:
        """/effort [level]: the levels the current model supports (model/list)."""
        def then(res):
            models = (res or {}).get("data") or []
            cur = next((m for m in models if self.parts[0] in (m.get("model"), m.get("id"))), None) or \
                next((m for m in models if m.get("isDefault")), {})
            levels = [o.get("reasoningEffort") for o in cur.get("supportedReasoningEfforts") or [] if o.get("reasoningEffort")]
            if arg and (arg in levels or not levels):
                self.set_effort(arg)
            else:
                if arg:
                    self.b.note(f"{cur.get('displayName') or self.parts[0]} takes: {', '.join(levels)}", err=True)
                self.pick("Effort?", [(x, x) for x in levels], self.set_effort)
        models = live_models(self.args)
        if models is None:
            self.request("model/list", {}, then)
        else:
            then(models)

    def slash_model(self, arg: str) -> None:
        def then(res):
            models = [(m.get("displayName") or m.get("model"), m.get("model") or m.get("id"))
                      for m in (res or {}).get("data") or [] if not m.get("hidden")]
            hits = [m for m in models if arg.lower() in m[0].lower() or arg.lower() in m[1].lower()]
            exact = [m for m in hits if arg.lower() in (m[0].lower(), m[1].lower())]
            if arg and len(exact or hits) == 1:
                self.set_model((exact or hits)[0][1])
            else:
                self.pick("Which model?", hits or models, self.set_model)
        models = live_models(self.args)
        if models is None:
            self.request("model/list", {}, then)
        else:
            then(models)

    def event(self, ev: dict) -> None:
        method, params = ev.get("method"), ev.get("params") or {}
        ev_tid = params.get("threadId") or (params.get("thread") or {}).get("id")
        if method and ev_tid and self._btw_event(ev_tid, method, params, ev.get("id") if "id" in ev else None):
            return
        if method and ev_tid and self.thread and ev_tid != self.thread:
            return
        if method and "id" in ev:  # a request from the server
            if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
                key = f"codex-{ev['id']}"
                with self._qlock:
                    self.asks[key] = ev["id"]
                what = shell_command(params.get("command") or "") if "command" in method else "Apply file changes?"
                title = "\n".join(x for x in ("Allow?" if "command" in method else "", what, params.get("reason")) if x)
                self.b.ask(key, title, ["Allow", "Allow for session", "Deny"])
            elif method == "item/permissions/requestApproval":
                key = f"codex-{ev['id']}"
                with self._qlock:
                    self.asks[key] = (ev["id"], params.get("permissions") or {})
                perms = params.get("permissions") or {}
                entries = (perms.get("fileSystem") or {}).get("entries") or []
                what = ", ".join(x for x in (
                    "network access" if (perms.get("network") or {}).get("enabled") else "",
                    "files: " + ", ".join(str(e.get("path") or e) for e in entries) if entries else "") if x)
                title = "\n".join(x for x in ("Allow more access?", what, params.get("reason")) if x)
                self.b.ask(key, title, ["Allow", "Allow for session", "Deny"])
            elif method == "item/tool/requestUserInput":  # its request_user_input tool: questions, answered by id
                qs, rid = params.get("questions") or [], ev["id"]
                ids = [q.get("id") for q in qs]
                self.questions(f"codex-{rid}", [{"question": q.get("question") or q.get("header", ""),
                                                 "options": [o.get("label", "") for o in q.get("options") or []],
                                                 "other": bool(q.get("isOther")) or not q.get("options")} for q in qs],
                               lambda answers: self.send({"jsonrpc": "2.0", "id": rid, "result": {"answers": {
                                   i: {"answers": a} for i, a in zip(ids, answers or [])}}}))
            else:
                self.send({"jsonrpc": "2.0", "id": ev["id"], "error": {"code": -32601, "message": "not supported by Deck"}})
        elif method:
            if method == "turn/started":
                self.turn = (params.get("turn") or {}).get("id")
                self.working(True)
                if self.stop_pending and self.turn:
                    self.stop_pending = False
                    self.request("turn/interrupt", {"threadId": self.thread, "turnId": self.turn})
            elif method == "turn/completed":
                turn = params.get("turn") or {}
                self.turn = None
                self.stop_pending = False
                if self.quiz:  # an unanswered question goes with its turn
                    self.quiz_drop(self.quiz.key)
                if turn.get("status") == "interrupted":
                    self.b.note("Stopped")
                elif turn.get("status") == "failed":
                    self.b.note(((turn.get("error") or {}).get("message")) or "The turn failed", err=True)
                self.working(False)
                if time.time() - self._limits_at >= 60.0:
                    self._limits_at = time.time()
                    self.request("account/rateLimits/read", {}, self.rate_limits)
            elif method in ("item/started", "item/completed"):
                self.item(params.get("item") or {}, done=method == "item/completed")
            elif method in ("item/agentMessage/delta", "item/plan/delta"):
                self.b.delta(params.get("itemId"), 0, "text", params.get("delta", ""))
            elif method == "item/reasoning/summaryTextDelta":
                self.b.delta(params.get("itemId"), params.get("summaryIndex", 0), "think", params.get("delta", ""))
            elif method == "item/reasoning/textDelta":
                self.b.delta(params.get("itemId"), params.get("contentIndex", 0), "think", params.get("delta", ""))
            elif method == "item/commandExecution/outputDelta":
                iid = params.get("itemId")
                out = self.outputs.get(iid, "") + params.get("delta", "")
                if len(out) > OUT_LIMIT:
                    out = out[:OUT_LIMIT // 2] + "\n…\n" + out[-OUT_LIMIT // 2:]
                self.outputs[iid] = out
                now = time.monotonic()
                if now - self._out_at.get(iid, 0.0) >= 0.15:
                    self._out_at[iid] = now
                    self.b.tool_end(iid, out)
            elif method == "turn/plan/updated":
                labels = {"pending": "Pending", "inProgress": "Working", "completed": "Done"}
                text = "\n".join(f"- {labels.get(s.get('status'), s.get('status', ''))}: {s.get('step', '')}"
                                 for s in params.get("plan") or [])
                self.b.msg(f"plan-{params.get('turnId')}",
                           [{"kind": "text", "text": "\n\n".join(x for x in (params.get("explanation"), text) if x)}])
            elif method == "thread/tokenUsage/updated" and params.get("threadId") == self.thread:
                self.usage = params.get("tokenUsage") or {}
                self.bar()
            elif method == "account/rateLimits/updated":
                self.rate_limits(params)
            elif method == "serverRequest/resolved":
                key = f"codex-{params.get('requestId')}"
                with self._qlock:
                    had_ask = self.asks.pop(key, None) is not None
                resolved = had_ask or bool(self.quiz and self.quiz.key == key)
                if self.quiz and self.quiz.key == key:
                    self.quiz_drop(key, "Resolved")
                if had_ask:
                    self.b.answered(key, "Resolved")
                if resolved:
                    self.b.state("working" if self.busy else "your_turn")
            elif method in ("warning", "configWarning"):
                self.b.note(params.get("message") or params.get("summary") or "Codex warning")
            elif method == "thread/name/updated":
                self.b.name(params.get("threadName"))
            elif method == "thread/goal/updated" and params.get("threadId") == self.thread:
                self.set_goal(params.get("goal"))
            elif method == "thread/goal/cleared" and params.get("threadId") == self.thread:
                self.set_goal(None)
            elif method == "thread/settings/updated" and params.get("threadId") == self.thread:
                st = params.get("threadSettings") or {}
                self.parts[:2] = st.get("model") or self.parts[0], st.get("effort") or self.parts[1]
                self.bar()
            elif method == "error":
                self.b.note(((params.get("error") or {}).get("message")) or "Codex error", err=True)
        elif "id" in ev:  # a response to one of ours
            then = self.pop_pending(ev["id"])
            on_err = None
            if getattr(self, "_btw_err_cbs", None):
                with self._btw_lock:
                    on_err = self._btw_err_cbs.pop(ev["id"], None)
            if "error" in ev:
                msg = (ev["error"] or {}).get("message") or "Codex error"
                if on_err is not None:
                    on_err(msg)
                    return
                if not self.thread and then == self.thread_ready and self.resume and not self.fresh:
                    # the saved thread can't be reopened (deleted, or it never got a message): start a new one
                    self.fresh = True
                    self.b.note(f"Couldn't continue that conversation ({msg}): a new one")
                    self.request("thread/start", {"cwd": self.cwd, **self.policy()}, self.thread_ready)
                    return
                self.b.note(msg, err=True)
                if not self.thread and then in (self.thread_ready, self.resume_newest):
                    self.b.state("failed")
            elif then:
                then(ev.get("result") or {})

    def run(self, first: str) -> int:
        self.parts = [self.model or "", self.effort or "", self.mode or ("yolo" if self.yolo else "workspace-write")]
        self.bar()
        self.request("initialize", {"clientInfo": {"name": "deck", "title": "Deck", "version": "1"}}, self.started)
        if first:
            self.queue.append(first)
        return self.pump(self.event)
