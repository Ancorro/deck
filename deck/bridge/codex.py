"""Codex's adapter: codex app-server (JSON-RPC over stdio)."""
import contextlib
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
from typing import Any

from . import util
from .adapter import Done, JsonRpcAdapter, Side, btw_prompt, fuzzy, read_text
from .bridge import Bridge
from .protocol import Abort, Answer, AskId, Command, Json, Rename, Say, text_block, tool_block

_TOOL_KINDS = ("commandExecution", "fileChange", "mcpToolCall", "webSearch", "dynamicToolCall",
               "collabAgentToolCall", "collabToolCall", "imageView")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None  # Never forward a login token to a redirected host.


def live_models(args: list[str]) -> Json | None:
    """The ChatGPT account's current Codex catalog; None lets app-server handle other providers or failures."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        config_path = home / "config.toml"
        config = tomllib.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
        if (config.get("model_provider", "openai") != "openai" or config.get("profile") or
                any("model_provider" in a or a in ("--profile", "-p") or a.startswith("--profile=") for a in args)):
            return None
        auth = util.obj(json.loads((home / "auth.json").read_text(encoding="utf-8")))
        if auth.get("auth_mode") != "chatgpt":
            return None
        tokens = util.obj(auth["tokens"])
        token = str(tokens["access_token"])
        version = util.run_text([*util.resolve("codex"), "--version"], timeout=10, check=True).strip().split()[-1]
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-zA-Z0-9.\-]+)?", version):
            return None
        url = "https://chatgpt.com/backend-api/codex/models?" + urllib.parse.urlencode({"client_version": version})
        headers = {"Authorization": "Bearer " + token}
        if acct := tokens.get("account_id"):
            headers["ChatGPT-Account-Id"] = str(acct)
        with urllib.request.build_opener(_NoRedirect()).open(urllib.request.Request(url, headers=headers), timeout=10) as r:
            data = util.obj(json.load(r))
        models = [{"model": m["slug"], "displayName": m.get("display_name") or m["slug"],
                   "supportedReasoningEfforts": [{"reasoningEffort": x["effort"]}
                                                 for x in map(util.obj, util.arr(m.get("supported_reasoning_levels")))
                                                 if x.get("effort")]}
                  for m in map(util.obj, util.arr(data.get("models"))) if m.get("visibility") == "list" and m.get("slug")]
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


def _tool_meta(kind: str, it: Json) -> tuple[str, Json]:
    match kind:
        case "commandExecution":
            return "shell", {"command": shell_command(str(it.get("command") or ""))}
        case "fileChange":
            return "edit", {"path": ", ".join(str(ch.get("path") or "") for ch in map(util.obj, util.arr(it.get("changes"))))}
        case "webSearch":
            return "web_search", util.obj(it.get("action")) or {"query": it.get("query", "")}
        case "collabAgentToolCall" | "collabToolCall":
            keys = ("prompt", "receiverThreadIds", "receiverThreadId", "model", "reasoningEffort")
            return str(it.get("tool") or "agent"), {k: it[k] for k in keys if it.get(k)}
        case "imageView":
            return "view_image", {"path": it.get("path", "")}
        case _:
            name = ".".join(str(x) for x in (it.get("server") or it.get("namespace"), it.get("tool")) if x)
            return name, util.obj(it.get("arguments"))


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
    MODE_SPECS: dict[str, tuple[str, str, Json]] = {
        "read-only": ("on-request", "read-only", {"type": "readOnly"}),
        "workspace-write": ("on-request", "workspace-write", {"type": "workspaceWrite"}),
        "auto": ("never", "workspace-write", {"type": "workspaceWrite"}),
        "yolo": ("never", "danger-full-access", {"type": "dangerFullAccess"}),
    }
    MODE_ALIASES = {
        "ask": "workspace-write", "default": "workspace-write", "readonly": "read-only", "plan": "read-only",
        "bypass": "yolo", "bypasspermissions": "yolo", "danger-full-access": "yolo",
    }

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str) -> None:
        super().__init__(b, args, resume, cwd)
        self.thread: str | None = None
        self.turn: str | None = None
        self.queue: list[str] = []
        self.asks: dict[AskId, AskId | tuple[AskId, Json]] = {}
        self._qlock = threading.RLock()
        self.stop_pending = False  # Stop can arrive before turn/started supplies its id.
        self.parts: list[str] = ["", "", ""]  # the bar: model, effort, mode
        self.goal = ""  # the bar's Goal chip (set_goal)
        self.usage: Json = {}
        self.limits: Json = {}
        self.outputs: dict[Any, str] = {}
        self._out_at: dict[Any, float] = {}
        self._limits_at = self._limits_ts = self._limits_mtime = 0.0
        self._limits_cache_path = self.b.out_path.parent / ".codex-limits.json"
        self.model = str(self.b.prefs.get("model") or self.default_model)
        self.effort = str(self.b.prefs.get("effort") or "")
        saved_mode = str(self.b.prefs.get("mode") or "")
        self.mode = saved_mode if saved_mode in self.MODE_SPECS else ""
        if self.mode:
            self.yolo = self.mode == "yolo"
        self._mode_override = False
        self.fresh = False  # already fell back to a new thread
        self.instructions = read_text(self.flag("--deck-context"))
        self.start([*util.resolve("codex"), "app-server", *self.args])

    # ---- /btw ----
    def run_btw(self, bid: str, question: str) -> None:
        """Answer /btw on an ephemeral forked Codex thread inside the active app-server."""
        with self._qlock:
            tid = self.thread
        if not tid:
            Side(bid).finish(self.b, "Wait for the session to start before using /btw.")
            return

        def fail(err: Json) -> None:
            Side(bid).finish(self.b, str(err.get("message") or "Codex /btw failed"))

        def on_fork(res: Any) -> None:
            fork_tid = str(util.obj(util.obj(res).get("thread")).get("id") or "")
            if not fork_tid:
                Side(bid).finish(self.b, "Codex did not return a forked thread id.")
                return
            self.btw_side(fork_tid, Side(bid))
            turn_params: Json = {
                "threadId": fork_tid, "input": [{"type": "text", "text": btw_prompt(question)}],
                "approvalPolicy": "never", "sandboxPolicy": {"type": "readOnly"},
                **({"model": self.model} if self.model else {}),
            }

            def on_turn_err(err: Json) -> None:
                self.btw_end(fork_tid)
                fail(err)

            self.request("turn/start", turn_params, fail=on_turn_err)

        fork_params: Json = {
            "threadId": tid, "ephemeral": True, "excludeTurns": True, "cwd": self.cwd,
            "sandbox": "read-only", "approvalPolicy": "never", **({"model": self.model} if self.model else {}),
        }
        self.request("thread/fork", fork_params, on_fork, fail)

    def btw_cancel(self, key: str, side: Side) -> None:
        if side.turn:
            self.request("turn/interrupt", {"threadId": key, "turnId": side.turn})

    def _btw_event(self, tid: str, method: str, params: Json, req_id: Any = None) -> bool:
        side = self.btw_get(tid)
        if side is None:
            return False
        if req_id is not None:
            # Never allow tool approvals or user-input prompts from a /btw side question.
            result: Json = ({"answers": {}} if method == "item/tool/requestUserInput" else
                            {"permissions": {}} if method == "item/permissions/requestApproval" else {"decision": "decline"})
            self.reply(req_id, result)
            return True
        match method:
            case "turn/started":
                side.turn = str(util.obj(params.get("turn")).get("id") or "")
                if side.aborted and side.turn:
                    self.request("turn/interrupt", {"threadId": tid, "turnId": side.turn})
            case "item/agentMessage/delta" | "item/plan/delta":
                side.add(self.b, str(params.get("delta") or ""))
            case "item/completed":
                it = util.obj(params.get("item"))
                if it.get("type") in ("agentMessage", "plan") and it.get("text") and not side.text:
                    side.text = str(it["text"])
            case "turn/completed":
                turn = util.obj(params.get("turn"))
                side = self.btw_end(tid) or side
                status = turn.get("status")
                if status == "interrupted":
                    side.aborted = True
                err_msg = str(util.obj(turn.get("error")).get("message") or "The side question failed")
                side.finish(self.b, err_msg if status == "failed" else None)
            case _:
                pass
        return True

    # ---- policy, rate limits & bar ----
    def policy(self) -> Json:
        if self.mode in self.MODE_SPECS:
            approval, sandbox, _ = self.MODE_SPECS[self.mode]
        elif self.yolo:
            approval, sandbox = "never", "danger-full-access"
        else:
            approval, sandbox = "on-request", "workspace-write"
        return {"approvalPolicy": approval, "sandbox": sandbox,
                **({"developerInstructions": self.instructions} if self.instructions else {})}

    def _sync_cached_limits(self) -> None:
        try:
            st = self._limits_cache_path.stat()
            if st.st_mtime == self._limits_mtime:
                return
            data = util.obj(util.read_json(self._limits_cache_path))
            ts, lim = float(data.get("ts") or 0.0), util.obj(data.get("limits"))
            if lim and ts > self._limits_ts:
                self._limits_mtime, self._limits_ts = st.st_mtime, ts
                self._limits_at = max(self._limits_at, ts)
                self.limits.update({k: v for k, v in lim.items() if v is not None})
        except (OSError, ValueError, TypeError):
            pass

    def bar(self) -> None:
        self._sync_cached_limits()
        parts = list(self.parts[:2])
        window = self.usage.get("modelContextWindow")
        used = util.obj(self.usage.get("last")).get("totalTokens")
        if window and used is not None:
            parts.append(f"Context {round(100 * float(used) / float(window))}% used")
        for key in ("primary", "secondary"):
            limit = util.obj(self.limits.get(key))
            if limit.get("usedPercent") is None:
                continue
            mins = limit.get("windowDurationMins")
            label = (f"{mins // 1440}d" if mins and mins % 1440 == 0 else
                     f"{mins // 60}h" if mins and mins % 60 == 0 else f"{mins}m" if mins else key)
            parts.append(f"{label} {limit['usedPercent']}% used")
        self.b.bar(*parts, *([self.goal] if self.goal else []), mode=self.parts[2])

    def rate_limits(self, res: Any) -> None:
        # Rolling updates are sparse: unavailable metadata doesn't erase the previous snapshot.
        fresh = {k: v for k, v in util.obj(util.obj(res).get("rateLimits")).items() if v is not None}
        if fresh:
            self.limits.update(fresh)
            now = time.time()
            self._limits_at = self._limits_ts = now
            with contextlib.suppress(OSError):
                util.write_atomic(self._limits_cache_path, json.dumps({"ts": now, "limits": self.limits}))
                self._limits_mtime = self._limits_cache_path.stat().st_mtime
        self.bar()

    # ---- page commands ----
    def command(self, c: Command) -> None:
        match c:
            case Rename(title=title) if self.thread:  # the tab renamed: so is the thread, as /resume shows it
                self.request("thread/name/set", {"threadId": self.thread, "name": title})
            case Say(text=text) if text.strip():
                self._say(text)
            case Abort() if self.turn:
                self.request("turn/interrupt", {"threadId": self.thread, "turnId": self.turn})
            case Abort() if self.busy:
                self.stop_pending = True
                if not self.turn:
                    self.working(False)
            case Answer(id=aid, value=v):
                self._answer_codex(aid, v)
            case _:
                pass

    def _say(self, text: str) -> None:
        with self._qlock:
            if not self.thread:
                self.queue.append(text)
                return
            thread = self.thread
        inp = [{"type": "text", "text": text}]
        if self.turn:  # typed while working: steers the running turn
            self.request("turn/steer", {"threadId": thread, "expectedTurnId": self.turn, "input": inp})
            return
        mode_params: Json = {}
        if self._mode_override and self.mode in self.MODE_SPECS:
            approval, _, sandbox_policy = self.MODE_SPECS[self.mode]
            mode_params = {"approvalPolicy": approval, "sandboxPolicy": sandbox_policy}

        def on_err(err: Json) -> None:
            self.b.note(str(err.get("message") or "Codex error"), err=True)
            if not self.turn:
                self.working(False)

        self.request("turn/start", {"threadId": thread, "input": inp,
                                    **({"model": self.model} if self.model else {}),
                                    **({"effort": self.effort} if self.effort else {}),
                                    **mode_params}, fail=on_err)
        self.working(True)

    def _answer_codex(self, aid: AskId, v: Any) -> None:
        with self._qlock:
            rid = self.asks.pop(aid, None)
        if rid is None:
            return
        if isinstance(rid, tuple):  # extra permissions: granted for this turn or the session, or none
            req_id, asked = rid
            grant: Json = {"permissions": asked, "scope": "session" if v == "Allow for session" else "turn"}
            self.reply(req_id, grant if v in ("Allow", "Allow for session") else {"permissions": {}})
        else:
            decision = {"Allow": "accept", "Allow for session": "acceptForSession"}.get(str(v), "decline")
            self.reply(rid, {"decision": decision})
        self.b.answered(aid)
        self.b.state("working")

    # ---- items ----
    def item(self, it: Json, done: bool) -> None:
        kind, iid = str(it.get("type") or ""), it.get("id")
        match kind:
            case "userMessage" if done:
                self.b.user(util.text_of(it.get("content")))
            case "agentMessage" | "plan" if done:
                self.b.msg(iid, [text_block(str(it.get("text") or ""))])
            case "reasoning" if done:
                parts = [str(x) for x in util.arr(it.get("summary") or it.get("content"))]
                self.b.msg(iid, [text_block("\n\n".join(parts), "think")])
            case "contextCompaction":
                self.b.note("Compacted the conversation" if done else "Compacting the conversation…")
            case k if k in _TOOL_KINDS:
                self._tool_item(k, iid, it, done)
            case _:
                pass

    def _tool_item(self, kind: str, iid: Any, it: Json, done: bool) -> None:
        name, args = _tool_meta(kind, it)
        self.b.msg(iid, [tool_block(iid, name, args)], final=done)
        if kind == "commandExecution" and not done and it.get("aggregatedOutput"):
            # A fast first chunk can be bundled into item/started instead of a separate delta.
            out = util.clip(str(it["aggregatedOutput"]))
            self.outputs[iid] = out
            self.b.tool_end(iid, out)
        if not done:
            return
        match kind:
            case "commandExecution":
                raw_out = it.get("aggregatedOutput")
                self.b.tool_end(iid, raw_out if raw_out is not None else self.outputs.get(iid, ""),
                                it.get("exitCode") not in (0, None) or it.get("status") == "failed")
                self.outputs.pop(iid, None)
                self._out_at.pop(iid, None)
            case "fileChange":
                diff = "\n".join(str(ch.get("diff") or "") for ch in map(util.obj, util.arr(it.get("changes"))))
                self.b.tool_end(iid, diff, it.get("status") == "failed")
            case "mcpToolCall":
                self.b.tool_end(iid, it.get("error") or it.get("result") or "", bool(it.get("error")))
            case "dynamicToolCall":
                self.b.tool_end(iid, it.get("contentItems") or "", it.get("success") is False)
            case "collabAgentToolCall" | "collabToolCall":
                self.b.tool_end(iid, it.get("agentsStates") or it.get("agentStatus") or it.get("status") or "",
                                it.get("status") == "failed")
            case _:
                self.b.tool_end(iid, "")

    # ---- startup & session lifecycle ----
    def thread_ready(self, res: Any) -> None:
        data = util.obj(res)
        th = util.obj(data.get("thread"))
        tid = str(th.get("id") or "")
        if tid:
            self.b.save(resume=tid)
        raw_sb = data.get("sandbox")
        sandbox = str(util.obj(raw_sb).get("type") or "") if isinstance(raw_sb, dict) else str(raw_sb or "")
        mode = self.mode or ("yolo" if self.yolo else sandbox or "workspace-write")
        self.parts = [self.model or str(data.get("model") or ""), self.effort or str(data.get("reasoningEffort") or ""), mode]
        self.bar()
        if not self.parts[1]:  # the model's own default: Codex leaves it out, so the bar showed no effort
            def on_default(r: Any) -> None:
                m = next((x for x in map(util.obj, util.arr(util.obj(r).get("data")))
                          if self.parts[0] in (x.get("model"), x.get("id"))), None)
                if m and m.get("defaultReasoningEffort") and not self.parts[1]:
                    self.parts[1] = str(m["defaultReasoningEffort"])
                    self.bar()
            self.request("model/list", {}, on_default)
        self.b.name(str(th.get("name") or ""))
        for turn in map(util.obj, util.arr(th.get("turns"))):
            for it in map(util.obj, util.arr(turn.get("items"))):
                self.item(it, done=True)
        self.b.state("your_turn")
        with self._qlock:
            self.thread = tid or None
            queued, self.queue = self.queue, []
        for text in queued:
            self.command(Say(text))

    def started(self, _res: Any = None) -> None:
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

    def resume_newest(self, res: Any) -> None:
        data = util.arr(util.obj(res).get("data"))
        if not data:  # nothing to continue in this folder: a new conversation
            self.request("thread/start", {"cwd": self.cwd, **self.policy()}, self.thread_ready)
            return
        self.request("thread/resume", {"threadId": util.obj(data[0])["id"], "cwd": self.cwd, **self.policy()},
                     self.thread_ready)

    @staticmethod
    def threads(res: Any) -> list[tuple[str, str]]:
        """A thread/list reply as conversations: (title, thread id), subagents' threads left out."""
        return [(str(th.get("name") or th.get("preview") or ""), str(th["id"]))
                for th in map(util.obj, util.arr(util.obj(res).get("data"))) if th.get("id") and not th.get("parentThreadId")]

    # ---- slash commands ----
    def slash_resume(self, arg: str) -> None:
        self.request("thread/list", {"cwd": self.cwd, "limit": 30, "sortKey": "updated_at"},
                     lambda res: self.resume_pick(self.threads(res), arg))

    def slash_compact(self, _arg: str) -> None:
        if self.thread:
            self.request("thread/compact/start", {"threadId": self.thread})

    def slash_goal(self, arg: str) -> None:
        """/goal <objective>: Codex keeps working till it is met; /goal clear, pause, resume; /goal alone: the goal now."""
        if not self.thread:
            self.b.note("The session must start before you can set a goal.")
            return
        word = arg.lower()
        if word in ("clear", "stop"):
            self.request("thread/goal/clear", {"threadId": self.thread, "origin": "user"})
            return
        if not arg:
            self.request("thread/goal/get", {"threadId": self.thread},
                         lambda res: self.b.note(self.goal_text(util.obj(res).get("goal")) or "No goal is currently set."))
            return
        st = {"pause": "paused", "resume": "active"}.get(word)

        def on_err(err: Json) -> None:
            self.b.note(str(err.get("message") or "Codex error"), err=True)
            if not self.turn:
                self.working(False)

        self.request("thread/goal/set", {"threadId": self.thread, "origin": "user",
                                         **({"status": st} if st else {"objective": arg, "status": "active"})},
                     lambda res: self.set_goal(util.obj(res).get("goal")), on_err)
        if not st or st == "active":
            self.working(True)  # it starts on the goal at once

    @staticmethod
    def goal_text(g: Any) -> str:
        d = util.obj(g)
        return f"Goal ({d.get('status')}): {d.get('objective')}" if d else ""

    def set_goal(self, g: Any) -> None:
        """The bar's Goal chip: the objective while active, its status otherwise; gone once complete or cleared."""
        d = util.obj(g)
        if d.get("status") == "complete" and self.goal:
            self.b.note("Goal met")
        if not d or d.get("status") == "complete":
            self.goal = ""
        else:
            o = str(d.get("objective") or "")
            status = "" if d.get("status") == "active" else " " + str(d.get("status"))
            self.goal = f"Goal{status}: {o[:60]}{'…' if len(o) > 60 else ''}"
        self.bar()

    def set_model(self, model: str) -> None:
        self.model = self.parts[0] = model  # Codex takes it with the next turn
        self.next_turn("Model", model, model=model)

    def set_effort(self, effort: str) -> None:
        self.effort = self.parts[1] = effort
        self.next_turn("Effort", effort, effort=effort)

    def set_mode(self, mode: str) -> None:
        self.mode, self.yolo, self._mode_override = mode, mode == "yolo", True
        self.parts[2] = mode
        self.next_turn("Mode", mode, mode=mode, yolo=self.yolo)

    def _with_models(self, then: Done) -> None:
        models = live_models(self.args)
        if models is None:
            self.request("model/list", {}, then)
        else:
            then(models)

    def slash_effort(self, arg: str) -> None:
        """/effort [level]: the levels the current model supports (model/list)."""
        def then(res: Any) -> None:
            models = [util.obj(m) for m in util.arr(util.obj(res).get("data"))]
            empty: Json = {}
            cur = next((m for m in models if self.parts[0] in (m.get("model"), m.get("id"))), None) or \
                next((m for m in models if m.get("isDefault")), empty)
            levels = [str(o["reasoningEffort"]) for o in map(util.obj, util.arr(cur.get("supportedReasoningEfforts")))
                      if o.get("reasoningEffort")]
            if arg and (arg in levels or not levels):
                self.set_effort(arg)
            else:
                if arg:
                    self.b.note(f"{cur.get('displayName') or self.parts[0]} takes: {', '.join(levels)}", err=True)
                self.pick("Effort?", [(x, x) for x in levels], self.set_effort)
        self._with_models(then)

    def slash_model(self, arg: str) -> None:
        def then(res: Any) -> None:
            models = [(str(m.get("displayName") or m.get("model")), str(m.get("model") or m.get("id")))
                      for m in map(util.obj, util.arr(util.obj(res).get("data"))) if not m.get("hidden")]
            hits = fuzzy(arg, models, lambda n, _: n, lambda _, mid: mid) if arg else models
            if arg and len(hits) == 1:
                self.set_model(hits[0][1])
            else:
                self.pick("Which model?", hits or models, self.set_model)
        self._with_models(then)

    # ---- incoming JSON-RPC events ----
    def _on_server_request(self, rid: Any, method: str, params: Json) -> None:
        key = f"codex-{rid}"
        if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            with self._qlock:
                self.asks[key] = rid
            what = shell_command(str(params.get("command") or "")) if "command" in method else "Apply file changes?"
            title = "\n".join(str(x) for x in ("Allow?" if "command" in method else "", what, params.get("reason")) if x)
            self.b.ask(key, title, ["Allow", "Allow for session", "Deny"])
        elif method == "item/permissions/requestApproval":
            perms = util.obj(params.get("permissions"))
            with self._qlock:
                self.asks[key] = (rid, perms)
            entries = util.arr(util.obj(perms.get("fileSystem")).get("entries"))
            what = ", ".join(x for x in (
                "network access" if util.obj(perms.get("network")).get("enabled") else "",
                "files: " + ", ".join(str(util.obj(e).get("path") or e) for e in entries) if entries else "") if x)
            title = "\n".join(str(x) for x in ("Allow more access?", what, params.get("reason")) if x)
            self.b.ask(key, title, ["Allow", "Allow for session", "Deny"])
        elif method == "item/tool/requestUserInput":  # its request_user_input tool: questions, answered by id
            qs = [util.obj(q) for q in util.arr(params.get("questions"))]
            ids = [q.get("id") for q in qs]
            self.questions(key, [{"question": q.get("question") or q.get("header", ""),
                                  "options": [str(o.get("label") or "") for o in map(util.obj, util.arr(q.get("options")))],
                                  "other": bool(q.get("isOther")) or not q.get("options")} for q in qs],
                           lambda answers: self.reply(rid, {"answers": {i: {"answers": a} for i, a in zip(ids, answers or [])}}))
        else:
            self.reply(rid, error="not supported by Deck", code=-32601)

    def _on_notify(self, method: str, params: Json) -> None:
        match method:
            case "turn/started":
                self.turn = str(util.obj(params.get("turn")).get("id") or "") or None
                self.working(True)
                if self.stop_pending and self.turn:
                    self.stop_pending = False
                    self.request("turn/interrupt", {"threadId": self.thread, "turnId": self.turn})
            case "turn/completed":
                self._on_turn_completed(util.obj(params.get("turn")))
            case "item/started" | "item/completed":
                self.item(util.obj(params.get("item")), done=method == "item/completed")
            case "item/agentMessage/delta" | "item/plan/delta":
                self.b.delta(params.get("itemId"), 0, "text", str(params.get("delta") or ""))
            case "item/reasoning/summaryTextDelta":
                self.b.delta(params.get("itemId"), params.get("summaryIndex", 0), "think", str(params.get("delta") or ""))
            case "item/reasoning/textDelta":
                self.b.delta(params.get("itemId"), params.get("contentIndex", 0), "think", str(params.get("delta") or ""))
            case "item/commandExecution/outputDelta":
                self._on_cmd_delta(params)
            case _:
                self._on_meta_notify(method, params)

    def _on_turn_completed(self, turn: Json) -> None:
        self.turn = None
        self.stop_pending = False
        if self.quiz:  # an unanswered question goes with its turn
            self.quiz_drop(self.quiz.key)
        if turn.get("status") == "interrupted":
            self.b.note("Stopped")
        elif turn.get("status") == "failed":
            self.b.note(str(util.obj(turn.get("error")).get("message") or "The turn failed"), err=True)
        self.working(False)
        if time.time() - self._limits_at >= 60.0:
            self._limits_at = time.time()
            self.request("account/rateLimits/read", {}, self.rate_limits)

    def _on_cmd_delta(self, params: Json) -> None:
        iid = params.get("itemId")
        out = util.clip(self.outputs.get(iid, "") + str(params.get("delta") or ""))
        self.outputs[iid] = out
        now = time.monotonic()
        if now - self._out_at.get(iid, 0.0) >= 0.15:
            self._out_at[iid] = now
            self.b.tool_end(iid, out)

    def _on_meta_notify(self, method: str, params: Json) -> None:
        if method in ("thread/tokenUsage/updated", "thread/goal/updated", "thread/goal/cleared", "thread/settings/updated"):
            if params.get("threadId") == self.thread:
                self._on_thread_notify(method, params)
            return
        match method:
            case "turn/plan/updated":
                labels = {"pending": "Pending", "inProgress": "Working", "completed": "Done"}
                text = "\n".join(f"- {labels.get(str(s.get('status')), str(s.get('status') or ''))}: {s.get('step', '')}"
                                 for s in map(util.obj, util.arr(params.get("plan"))))
                body = "\n\n".join(str(x) for x in (params.get("explanation"), text) if x)
                self.b.msg(f"plan-{params.get('turnId')}", [text_block(body)])
            case "account/rateLimits/updated":
                self.rate_limits(params)
            case "serverRequest/resolved":
                self._on_resolved(f"codex-{params.get('requestId')}")
            case "warning" | "configWarning":
                self.b.note(str(params.get("message") or params.get("summary") or "Codex warning"))
            case "thread/name/updated":
                self.b.name(str(params.get("threadName") or ""))
            case "error":
                self.b.note(str(util.obj(params.get("error")).get("message") or "Codex error"), err=True)
            case _:
                pass

    def _on_thread_notify(self, method: str, params: Json) -> None:
        if method == "thread/tokenUsage/updated":
            self.usage = util.obj(params.get("tokenUsage"))
            self.bar()
        elif method == "thread/goal/updated":
            self.set_goal(params.get("goal"))
        elif method == "thread/goal/cleared":
            self.set_goal(None)
        elif method == "thread/settings/updated":
            st = util.obj(params.get("threadSettings"))
            self.parts[:2] = [str(st.get("model") or self.parts[0]), str(st.get("effort") or self.parts[1])]
            self.bar()

    def _on_resolved(self, key: str) -> None:
        with self._qlock:
            had_ask = self.asks.pop(key, None) is not None
        had_quiz = bool(self.quiz and self.quiz.key == key)
        if had_quiz:
            self.quiz_drop(key, "Resolved")
        if had_ask:
            self.b.answered(key, "Resolved")
        if had_ask or had_quiz:
            self.idle_state()

    def event(self, raw: Any) -> None:
        ev = util.obj(raw)
        method, params = str(ev.get("method") or ""), util.obj(ev.get("params"))
        ev_tid = str(params.get("threadId") or util.obj(params.get("thread")).get("id") or "")
        if method and ev_tid and self._btw_event(ev_tid, method, params, ev.get("id") if "id" in ev else None):
            return
        if method and ev_tid and self.thread and ev_tid != self.thread:
            return
        if method and "id" in ev:
            self._on_server_request(ev["id"], method, params)
        elif method:
            self._on_notify(method, params)
        elif "id" in ev:
            self.response(ev)

    def failed(self, err: Json, then: Done | None) -> None:
        msg = str(err.get("message") or "Codex error")
        if not self.thread and then == self.thread_ready and self.resume and not self.fresh:
            # the saved thread can't be reopened (deleted, or it never got a message): start a new one
            self.fresh = True
            self.b.note(f"Couldn't continue that conversation ({msg}): a new one")
            self.request("thread/start", {"cwd": self.cwd, **self.policy()}, self.thread_ready)
            return
        self.b.note(msg, err=True)
        if not self.thread and then in (self.thread_ready, self.resume_newest):
            self.b.state("failed")

    def run(self, first: str) -> int:
        self.parts = [self.model, self.effort, self.mode or ("yolo" if self.yolo else "workspace-write")]
        self.bar()
        self.request("initialize", {"clientInfo": {"name": "deck", "title": "Deck", "version": "1"}}, self.started)
        if first:
            self.queue.append(first)
        return self.pump(self.event)
