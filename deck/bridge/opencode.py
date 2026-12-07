"""OpenCode's adapter: opencode serve (its HTTP API and event stream)."""
import contextlib
import http.client
import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import util
from .adapter import Adapter, Side, btw_prompt, fuzzy
from .bridge import STAMP, Bridge
from .protocol import Abort, Answer, Block, Command, Json, Rename, Say, text_block, tool_block

_MODEL_STATE = Path(".local") / "state" / "opencode" / "model.json"


def _err_text(err: Json) -> str:
    return str(util.obj(err.get("data")).get("message") or err.get("name") or "OpenCode error")


class OpenCode(Adapter):
    """opencode serve: an HTTP API on a loopback port plus a server-sent event stream. Messages are made of parts
    (text, reasoning, tool) that are created, streamed (text deltas) and updated."""

    YOLO = "--auto"
    MODEL_IN_PROTOCOL = True
    MODES = (
        ("Ask before tools", "ask"),
        ("Accept edits", "accept-edits"),
        ("Plan", "plan"),
        ("Skip permissions (YOLO)", "yolo"),
    )
    MODE_SPECS: dict[str, tuple[str, Json | None]] = {
        "ask": ("build", {"bash": "ask", "edit": "ask"}),
        "accept-edits": ("build", {"bash": "ask", "edit": "allow"}),
        "plan": ("plan", {"bash": "ask"}),
        "yolo": ("build", None),
    }
    MODE_ALIASES = {
        "default": "ask", "build": "ask", "edits": "accept-edits",
        "acceptedits": "accept-edits", "bypass": "yolo", "bypasspermissions": "yolo",
    }
    SAMPLING_ERROR = re.compile(r"temperature|top[_ -]?[pk]\b|sampling", re.I)

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str) -> None:
        super().__init__(b, args, resume, cwd)
        self.sid: str | None = None
        self.roles: dict[Any, str] = {}
        self.parts: dict[Any, dict[Any, Json]] = {}
        self.users: set[Any] = set()
        self.queue: list[Command] = []
        self._qlock = threading.RLock()
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._export_dirty = False
        self._archived_cost = 0.0
        provider, _, model = (self.default_model or "").partition("/")
        default: Json | None = {"providerID": provider, "modelID": model} if model else None
        self.model: Json | None = util.obj(self.b.prefs.get("model")) or default
        self.variant: str | None = str(self.b.prefs["effort"]) if self.b.prefs.get("effort") else None
        saved_mode = str(self.b.prefs.get("mode") or "")
        self.mode = saved_mode if saved_mode in self.MODE_SPECS else ("yolo" if self.yolo else "ask")
        self.yolo = self.mode == "yolo"
        self.agent = "plan" if self.mode == "plan" else ""
        self.used: Json = {}  # the model of the latest reply: what /compact summarizes with
        self.said, self.resent = "", 0.0  # the last message sent; when it went again without sampling settings
        self.shown: list[str] = ["", "", ""]  # the bar: model, variant, mode
        self.costs: dict[Any, float] = {}  # each reply's cost in dollars, by message id: the bar's session cost chip
        self.port = 0
        self.base = ""
        self._spawn_server()

    def _serve_env(self) -> dict[str, str] | None:
        """Merge Deck's permission rules for the active mode into OPENCODE_CONFIG_CONTENT."""
        perms = self.MODE_SPECS.get(self.mode, ("build", None))[1]
        if perms is None or (self.b.clean and "mode" not in self.b.prefs):
            return None
        env = dict(os.environ)
        raw = env.get("OPENCODE_CONFIG_CONTENT") or ""
        try:
            cfg = util.obj(json.loads(raw)) if raw.strip() else {}
        except ValueError:
            cfg = {}
        cfg["permission"] = {**util.obj(cfg.get("permission")), **perms}
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps(cfg)
        return env

    def _spawn_server(self) -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = int(s.getsockname()[1])
        self.base = f"http://127.0.0.1:{self.port}"
        argv = [*util.resolve("opencode"), "serve", "--hostname", "127.0.0.1", "--port", str(self.port), *self.args]
        self.p = util.popen(argv, self.cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=None,
                            env=self._serve_env())

    def http(self, method: str, path: str, body: Any = None, timeout: float = 30) -> Any:
        req = urllib.request.Request(self.base + path, method=method, headers={"content-type": "application/json"},
                                     data=None if body is None else json.dumps(body).encode())
        with self._opener.open(req, timeout=timeout) as f:
            data = f.read()
        return json.loads(data) if data.strip() else None

    def command(self, c: Command) -> None:
        with self._qlock:
            if not self.sid:
                if isinstance(c, (Say, Rename, Abort)):
                    self.queue.append(c)
                return
            sid = urllib.parse.quote(self.sid, safe="")
        match c:
            case Rename(title=title):  # the tab renamed: so is the conversation, as /resume shows it
                self.http("PATCH", f"/session/{sid}", {"title": title})
            case Say(text=text) if text.strip():
                self.said = text
                self.http("POST", f"/session/{sid}/prompt_async", {"parts": [{"type": "text", "text": text}],
                                                                    **({"model": self.model} if self.model else {}),
                                                                    **({"variant": self.variant} if self.variant else {}),
                                                                    **({"agent": self.agent} if self.agent else {})})
                self.working(True)
            case Abort():
                self.http("POST", f"/session/{sid}/abort", {})
            case Answer(id=aid, value=val):
                reply = {"Allow": "once", "Always": "always"}.get(str(val), "reject")
                self.http("POST", f"/session/{sid}/permissions/{urllib.parse.quote(str(aid), safe='')}", {"response": reply})
                self.b.answered(aid)
                self.b.state("working")
            case _:
                pass

    def _part_blocks(self, mid: Any) -> tuple[list[Block], bool]:
        blocks: list[Block] = []
        final = True
        for q in self.parts[mid].values():
            match q.get("type"):
                case "text":
                    blocks.append(text_block(str(q.get("text") or "")))
                case "reasoning":
                    blocks.append(text_block(str(q.get("text") or ""), "think"))
                case "tool":
                    st = util.obj(q.get("state"))
                    blocks.append(tool_block(q.get("callID"), q.get("tool"), util.obj(st.get("input"))))
                    final = final and st.get("status") in ("completed", "error")
                case _:
                    pass
        return blocks, final

    def part(self, p: Json) -> None:
        mid, pid = p.get("messageID"), p.get("id")
        if mid not in self.parts and len(self.parts) >= 1000:
            self.parts.pop(next(iter(self.parts)))
        self.parts.setdefault(mid, {})[pid] = p
        self._export_dirty = True
        if self.roles.get(mid) == "user":
            if p.get("type") == "text" and not p.get("synthetic") and pid not in self.users:
                if len(self.users) >= 1000:
                    self.users.clear()
                self.users.add(pid)
                self.b.user(str(p.get("text") or ""))
            return
        if p.get("type") in ("text", "reasoning") and not util.obj(p.get("time")).get("end"):
            return  # still streaming: its deltas show it
        blocks, final = self._part_blocks(mid)
        self.b.msg(mid, blocks, final=final)
        st = util.obj(p.get("state"))
        if p.get("type") == "tool" and st.get("status") in ("completed", "error"):
            self.b.tool_end(p.get("callID"), st.get("output") or st.get("error") or "", st.get("status") == "error")

    def _record_cost(self, mid: Any, cost: Any) -> None:
        if isinstance(cost, (int, float)):
            if mid not in self.costs and len(self.costs) >= 1000:
                self._archived_cost += self.costs.pop(next(iter(self.costs)))
            self.costs[mid] = float(cost)

    def message_info(self, info: Json) -> None:
        mid = info.get("id")
        if mid not in self.roles and len(self.roles) >= 1000:
            self.roles.pop(next(iter(self.roles)))
        self.roles[mid] = str(info.get("role") or "")
        self._export_dirty = True
        if info.get("role") != "assistant":
            return
        if info.get("providerID") and info.get("modelID"):
            self.used = {"providerID": info["providerID"], "modelID": info["modelID"]}
        self._record_cost(mid, info.get("cost"))
        if not info.get("summary"):  # a /compact summary's agent ("compaction") isn't the session's mode
            mode = self.mode or ("yolo" if self.yolo else str(info.get("agent") or info.get("mode") or ""))
            if not self.yolo and info.get("agent") == "plan":
                mode = "plan"
            self.shown = [str(info.get("modelID") or ""), str(info.get("variant") or ""), mode]
        self.bar()
        if err := util.obj(info.get("error")):
            if err.get("name") == "MessageAbortedError":
                self.b.note("Stopped")
            elif util.obj(info.get("time")).get("completed") and not self.sampling_rejected(err):
                self.b.note(_err_text(err), err=True)

    def bar(self) -> None:
        """Model, variant, the session's cost so far (none while it's $0: free models), mode."""
        cost = self._archived_cost + sum(self.costs.values())
        self.b.bar(*self.shown[:2], f"${cost:.2f}" if cost >= 0.005 else "", mode=self.shown[2])

    # ---- /btw ----
    def run_btw(self, bid: str, question: str) -> None:
        """Answer /btw by forking the OpenCode session, prompting without tools, streaming SSE deltas, then deleting the fork."""
        with self._qlock:
            sid = self.sid
        if not sid:
            Side(bid).finish(self.b, "Wait for the session to start before using /btw.")
            return
        fork_id = ""
        side = Side(bid)
        try:
            qsid = urllib.parse.quote(sid, safe="")
            fork_id = str(util.obj(self.http("POST", f"/session/{qsid}/fork", {}, timeout=30)).get("id") or "")
            if not fork_id:
                side.finish(self.b, "OpenCode did not return a forked session id.")
                return
            self.btw_side(fork_id, side)
            body: Json = {
                "parts": [{"type": "text", "text": btw_prompt(question)}],
                "tools": {"bash": False, "edit": False, "write": False, "patch": False, "todowrite": False, "task": False},
                **({"model": self.model or self.used} if (self.model or self.used) else {}),
                **({"variant": self.variant} if self.variant else {}),
            }
            self.http("POST", f"/session/{urllib.parse.quote(fork_id, safe='')}/prompt_async", body, timeout=30)
            if not side.done.wait(timeout=180):
                side.err = "Timed out waiting for side question answer."
                self.btw_cancel(fork_id, side)
            side.finish(self.b, side.err if side.err and not side.text.strip() else None)
        except (OSError, ValueError, http.client.HTTPException) as e:
            side.finish(self.b, f"OpenCode /btw failed: {e}")
        finally:
            if fork_id:
                self.btw_end(fork_id)
                with contextlib.suppress(OSError, http.client.HTTPException):
                    self.http("DELETE", f"/session/{urllib.parse.quote(fork_id, safe='')}", None, timeout=10)

    def btw_cancel(self, key: str, side: Side) -> None:
        with contextlib.suppress(OSError, http.client.HTTPException):
            self.http("POST", f"/session/{urllib.parse.quote(key, safe='')}/abort", {}, timeout=5)
        side.done.set()

    def _btw_msg_updated(self, side: Side, info: Json) -> None:
        if mid := info.get("id"):
            side.kinds[f"role:{mid}"] = str(info.get("role") or "")
        if info.get("role") == "assistant" and (err := util.obj(info.get("error"))):
            if err.get("name") == "MessageAbortedError":
                side.aborted = True
            else:
                side.err = _err_text(err)
            if util.obj(info.get("time")).get("completed"):
                side.done.set()

    def _btw_part_updated(self, side: Side, part: Json) -> None:
        mid, pid = part.get("messageID"), part.get("id")
        if mid and pid:
            side.kinds[f"{mid}:{pid}"] = str(part.get("type") or "")
        if side.kinds.get(f"role:{mid}") == "assistant" and part.get("type") == "text" and not side.text:
            side.text = str(part.get("text") or "")

    def _btw_event(self, fid: str, side: Side, t: str, pr: Json) -> None:
        match t:
            case "message.updated":
                self._btw_msg_updated(side, util.obj(pr.get("info")))
            case "message.part.updated":
                self._btw_part_updated(side, util.obj(pr.get("part")))
            case "message.part.delta" if pr.get("field") == "text":
                mid, pid = pr.get("messageID"), pr.get("partID")
                if side.kinds.get(f"role:{mid}") == "assistant" and side.kinds.get(f"{mid}:{pid}") != "reasoning":
                    side.add(self.b, str(pr.get("delta") or ""))
            case "permission.asked":
                with contextlib.suppress(OSError, http.client.HTTPException):
                    self.http("POST", f"/session/{urllib.parse.quote(fid, safe='')}/permissions/"
                              f"{urllib.parse.quote(str(pr.get('id') or ''), safe='')}", {"response": "reject"}, timeout=5)
            case "question.asked":
                with contextlib.suppress(OSError, http.client.HTTPException):
                    self.http("POST", f"/question/{urllib.parse.quote(str(pr.get('id') or ''), safe='')}/reject", {}, timeout=5)
            case "session.status" if util.obj(pr.get("status")).get("type") == "idle":
                side.done.set()
            case "session.idle" | "session.error":
                if t == "session.error":
                    side.err = _err_text(util.obj(pr.get("error")))
                side.done.set()
            case _:
                pass

    # ---- incoming SSE events ----
    def event(self, raw: Any) -> None:
        ev = util.obj(raw)
        t, pr = str(ev.get("type") or ""), util.obj(ev.get("properties"))
        sid = pr.get("sessionID") or util.obj(pr.get("info")).get("sessionID") or util.obj(pr.get("part")).get("sessionID")
        if sid and (side := self.btw_get(sid)):
            self._btw_event(str(sid), side, t, pr)
            return
        if sid and sid != self.sid:
            return
        match t:
            case "message.updated":
                self.message_info(util.obj(pr.get("info")))
            case "message.part.updated":
                self.part(util.obj(pr.get("part")))
            case "message.part.delta" if pr.get("field") == "text":
                kind = util.obj(self.parts.get(pr.get("messageID"), {}).get(pr.get("partID"))).get("type")
                self.b.delta(pr.get("messageID"), pr.get("partID"),
                             "think" if kind == "reasoning" else "text", str(pr.get("delta") or ""))
            case "session.status":
                st_type = util.obj(pr.get("status")).get("type")
                self.working(st_type == "busy")
                if st_type == "idle":
                    self.save_export()
            case "session.idle":
                self.working(False)
                self.save_export()
            case _:
                self._on_meta_event(t, pr)

    def _on_meta_event(self, t: str, pr: Json) -> None:
        match t:
            case "session.updated":
                title = str(util.obj(pr.get("info")).get("title") or "")
                if title and not title.startswith("New session"):
                    self.b.name(title)
            case "permission.asked":
                sid = urllib.parse.quote(str(self.sid or ""), safe="")
                pid = urllib.parse.quote(str(pr.get("id") or ""), safe="")
                if self.yolo:
                    self.http("POST", f"/session/{sid}/permissions/{pid}", {"response": "once"})
                else:
                    what = ", ".join(str(x) for x in util.arr(pr.get("patterns")))
                    self.b.ask(pr["id"], f"Allow {pr.get('permission')}?\n{what}".strip(), ["Allow", "Always", "Deny"])
            case "question.asked" if pr.get("sessionID") in (None, self.sid):
                qid = str(pr.get("id") or "")
                qpath = urllib.parse.quote(qid, safe="")
                qs: list[Json] = [{"question": q.get("question") or q.get("header", ""), "multi": bool(q.get("multiple")),
                                   "options": [str(o.get("label") or "") for o in map(util.obj, util.arr(q.get("options")))],
                                   "other": q.get("custom", True) and not q.get("multiple")}
                                  for q in map(util.obj, util.arr(pr.get("questions")))]
                self.questions(qid, qs, lambda ans: self.http("POST", f"/question/{qpath}/reject") if ans is None else
                               self.http("POST", f"/question/{qpath}/reply", {"answers": ans}))
            case "question.replied" | "question.rejected":  # answered or dismissed in another OpenCode client
                self.quiz_drop(pr.get("requestID") or "")
            case "session.error":
                err = util.obj(pr.get("error"))
                if err.get("name") != "MessageAbortedError" and not self.sampling_rejected(err):
                    self.b.note(_err_text(err), err=True)
            case _:
                pass

    def sampling_rejected(self, err: Json) -> bool:
        """A model that refuses Harness → Sampling though OpenCode lists it as taking a temperature: put it in
        the skip list (deploy/agents/opencode-sampling.js leaves it alone from then on) and send the message again."""
        msg = str(util.obj(err.get("data")).get("message") or "")
        skip_file = os.environ.get("DECK_SAMPLING_SKIP")
        if not (skip_file and self.SAMPLING_ERROR.search(msg)):
            return False
        if time.time() - self.resent < 5:  # the other report of the one just handled
            return True
        sampling_path = os.environ.get("DECK_SAMPLING")
        if not (sampling_path and util.obj(util.read_json(Path(sampling_path))).get("sampling")):
            return False  # no sampling settings: the error is about something else
        model = "{providerID}/{modelID}".format(**self.used) if self.used else ""
        skip = util.arr(util.read_json(Path(skip_file)))
        if not model or model in skip or not self.said:
            return False
        util.write_atomic(Path(skip_file), json.dumps([*skip, model]))
        self.resent = time.time()
        self.b.note(f"{model} doesn't take the sampling settings (Harness → Sampling): sent again without them")
        self.command(Say(self.said))
        return True

    # ---- server startup, SSE loop & export ----
    @staticmethod
    def _model_state() -> Json:
        return util.obj(util.read_json(Path.home() / _MODEL_STATE))

    @classmethod
    def last_variant(cls, model: str) -> str:
        """The variant OpenCode last used with model ("provider/id")."""
        return str(util.obj(cls._model_state().get("variant")).get(model, ""))

    @classmethod
    def configured_model(cls) -> tuple[str, str]:
        """The model and variant a new session uses (OpenCode's last pick), until its first reply names them."""
        st = cls._model_state()
        m = util.obj((util.arr(st.get("recent")) or [{}])[0])
        name = "/".join(str(x) for x in (m.get("providerID"), m.get("modelID")) if x)
        return name, str(util.obj(st.get("variant")).get(name, ""))

    def _wait_server(self) -> tuple[list[Json] | None, int]:
        for _ in range(240):  # the server takes a few seconds to come up
            if self.p.poll() is not None:
                return None, int(self.p.returncode)
            try:
                res = self.http("GET", "/session?" + urllib.parse.urlencode({"directory": self.cwd}))
                return [util.obj(s) for s in util.arr(res)], 0
            except urllib.error.HTTPError as e:  # it's up but refuses (e.g. a bad OPENCODE_CONFIG_CONTENT): say why
                self.b.note(f"OpenCode's server: {e.code} {e.read().decode(errors='replace')[:500]}", err=True)
                self.p.kill()
                return None, 1
            except OSError:  # not listening yet
                time.sleep(0.25)
        self.b.note("OpenCode's server didn't start", err=True)
        self.p.kill()
        return None, 1

    def _open_session(self, sessions: list[Json]) -> str:
        mine = sorted((s for s in sessions if not s.get("parentID")),
                      key=lambda s: float(util.obj(s.get("time")).get("updated") or 0))
        own: Json | None = None
        if self.resume and self.b.prev_resume:  # this session's own conversation; else the folder's newest
            with contextlib.suppress(urllib.error.HTTPError):
                own = util.obj(self.http("GET", f"/session/{urllib.parse.quote(self.b.prev_resume, safe='')}")) or None
        own = own or (mine[-1] if self.resume and mine else None)
        if not own:
            return str(util.obj(self.http("POST", "/session", {}))["id"])
        sid = str(own["id"])
        title = str(own.get("title") or "")
        self.b.name("" if title.startswith("New session") else title)
        for m in map(util.obj, util.arr(self.http("GET", f"/session/{urllib.parse.quote(sid, safe='')}/message"))):
            self.message_info(util.obj(m.get("info")))
            for p in map(util.obj, util.arr(m.get("parts"))):
                self.part(p)
        return sid

    def _stream_events(self, events: Any) -> None:
        while True:
            with events, contextlib.suppress(OSError, http.client.HTTPException):
                for line in events:
                    if line.startswith(b"data:"):
                        try:
                            self.event(json.loads(line[5:]))
                        except ValueError:
                            continue
                        except (OSError, http.client.HTTPException) as e:
                            self.b.note(f"OpenCode request failed: {e}", err=True)
            if self.p.poll() is not None or self.restarting:
                return
            time.sleep(0.5)
            try:
                events = self._opener.open(self.base + "/event")
            except (OSError, http.client.HTTPException):
                if self.p.poll() is not None or self.restarting:
                    return

    def run(self, first: str) -> int:
        model, variant = self.configured_model()
        if "/" in model:
            self.used = dict(zip(("providerID", "modelID"), model.split("/", 1)))
        if self.model:  # this session's own picks
            model = f"{self.model.get('providerID', '')}/{self.model.get('modelID', '')}"
            variant = self.last_variant(model)
        self.shown = [model or "OpenCode", self.variant or variant, self.mode]
        self.bar()  # its replies correct it
        while True:
            sessions, code = self._wait_server()
            if sessions is None:
                return code
            sid = self._open_session(sessions)
            self.b.save(resume=sid)
            self.b.state("your_turn")
            self._export_dirty = True
            with self._qlock:
                self.sid = sid
                self.save_export()
                events = self._opener.open(self.base + "/event")  # subscribed before the first message goes
                queued, self.queue = self.queue, []
                for q in queued:
                    self.command(q)
                if first:
                    self.command(Say(first))
                    first = ""
            self._stream_events(events)
            code = int(self.p.wait())
            if not self.restarting:
                return code
            self._reset_for_restart()

    def _reset_for_restart(self) -> None:
        self.restarting = False
        self.working(False)
        with self._qlock:
            self.b.prev_resume = str(self.b.status.get("resume") or self.b.prev_resume)
            self.resume = bool(self.b.prev_resume)
            self.sid = None
            self.roles, self.parts, self.users = {}, {}, set()
        self.b.new_log()
        self._spawn_server()

    def save_export(self) -> None:
        """The conversation as `opencode export` writes it, next to the chat's log: what Move host carries."""
        if not self._export_dirty or not self.sid:
            return
        self._export_dirty = False
        f = self.b.out_path.with_name(self.b.out_path.stem + ".opencode.json")
        sid = urllib.parse.quote(self.sid, safe="")
        try:
            data = json.dumps({"info": self.http("GET", f"/session/{sid}"),
                               "messages": self.http("GET", f"/session/{sid}/message") or []})
            if not f.exists() or f.read_text(encoding="utf-8") != data:
                util.write_atomic(f, data)
        except (OSError, ValueError, http.client.HTTPException):
            self._export_dirty = True  # the next turn's end tries again

    # ---- slash commands ----
    def conversations(self) -> list[tuple[str, str]]:
        raw = util.arr(self.http("GET", "/session?" + urllib.parse.urlencode({"directory": self.cwd})))
        sessions = sorted((s for s in map(util.obj, raw) if not s.get("parentID") and s.get("id") != self.sid),
                          key=lambda s: -float(util.obj(s.get("time")).get("updated") or 0))[:12]
        return [(self.title_of(s), str(s["id"])) for s in sessions]

    def title_of(self, s: Json) -> str:
        """Its title; untitled (OpenCode's titler failed: its small model, say), its first message."""
        title = str(s.get("title") or "")
        if title and not title.startswith("New session"):
            return title
        with contextlib.suppress(OSError, ValueError):
            qsid = urllib.parse.quote(str(s["id"]), safe="")
            for m in map(util.obj, util.arr(self.http("GET", f"/session/{qsid}/message"))):
                if util.obj(m.get("info")).get("role") == "user":
                    text = " ".join(str(p.get("text") or "") for p in map(util.obj, util.arr(m.get("parts")))
                                    if p.get("type") == "text" and not p.get("synthetic"))
                    if text.strip():
                        return STAMP.sub("", text.strip(), count=1)
        return title or str(s.get("slug") or "")

    def slash_compact(self, _arg: str) -> None:
        if not self.sid or not self.used:
            self.b.note("Nothing to compact yet")
            return
        sid, used = self.sid, self.used

        def go() -> None:  # it answers when the summary is written: off the commands' thread, so Stop still works
            try:
                self.http("POST", f"/session/{urllib.parse.quote(sid, safe='')}/summarize", used, timeout=600)
            except (OSError, http.client.HTTPException) as e:
                self.b.note(f"Couldn't compact: {e}", err=True)
        threading.Thread(target=go, daemon=True).start()

    def set_model(self, model: Json) -> None:
        self.model, self.variant = model, None  # variants are per model
        self.shown[:2] = [str(model["modelID"]), ""]
        self.next_turn("Model", f"{model['providerID']}/{model['modelID']}", model=model, effort=None)

    def set_variant(self, variant: str) -> None:
        self.variant = self.shown[1] = variant
        self.next_turn("Effort", variant, effort=variant)

    def restart(self) -> None:
        with self._qlock:
            self.sid = None
        super().restart()

    def set_mode(self, mode: str) -> None:
        old_agent, old_perms = self.MODE_SPECS.get(self.mode, ("build", None))
        new_agent, new_perms = self.MODE_SPECS[mode]
        self.mode, self.yolo = mode, mode == "yolo"
        if new_agent == "plan":
            self.agent = "plan"
        elif old_agent == "plan" or self.agent == "plan":
            self.agent = "build"
        self.b.pref(mode=mode, yolo=self.yolo)
        self.shown[2] = mode
        self.bar()
        self.b.note(f"Mode: {mode}")
        if old_perms != new_perms:
            self.restart()
        else:
            self.b.state("your_turn")

    def slash_plan(self, arg: str) -> None:
        if self.mode != "plan":
            self.slash_mode("plan")
        if arg:
            self.command(Say(arg))

    def _providers(self) -> Json:
        return util.obj(self.http("GET", "/config/providers?" + urllib.parse.urlencode({"directory": self.cwd})))

    def slash_effort(self, arg: str) -> None:
        """/effort [variant]: the variants (effort levels) of the model in use."""
        m = self.model or self.used
        if not m:
            self.b.note("No model yet: send a message first, or pick one with /model")
            return
        empty: Json = {}
        prov = next((p for p in map(util.obj, util.arr(self._providers().get("providers")))
                     if p.get("id") == m.get("providerID")), empty)
        mid = str(m.get("modelID") or "")
        levels = list(util.obj(util.obj(prov.get("models")).get(mid)).get("variants") or {})
        if not levels:
            self.b.note(f"{m.get('modelID')} has no effort levels", err=True)
        elif arg in levels:
            self.set_variant(arg)
        else:
            self.pick("Effort?", [(x, x) for x in levels], self.set_variant)

    def slash_model(self, arg: str) -> None:
        if not self.sid:
            return
        res = self._providers()
        models = [(f"{p['id']}/{mid}", {"providerID": p["id"], "modelID": mid})
                  for p in map(util.obj, util.arr(res.get("providers"))) for mid in util.obj(p.get("models"))]
        hits = fuzzy(arg, models, lambda n, _: n, lambda _, m: str(m["modelID"])) if arg else models
        if arg and len(hits) == 1:
            self.set_model(hits[0][1])
        elif len(hits) <= 20:
            self.pick("Which model?", hits, self.set_model)
        elif arg:
            self.b.note(f"{len(hits)} models match: narrow it down")
        else:  # too many to list: OpenCode's recent and favourite picks, and each provider's default
            st = self._model_state()
            short = [*util.arr(st.get("recent")), *util.arr(st.get("favorite")),
                     *({"providerID": p, "modelID": m} for p, m in util.obj(res.get("default")).items())]
            self.pick(f"Which model? ({len(models)} in all: /model <name> to search them)",
                      [m for m in models if m[1] in short], self.set_model)
