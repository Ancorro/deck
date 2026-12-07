"""Pi's adapter: pi --mode rpc (JSONL commands on stdin, responses and session events on stdout)."""
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..config import project_slug
from . import util
from .adapter import Adapter, Side, btw_prompt, fuzzy, scan_conversations
from .bridge import Bridge
from .protocol import Abort, Answer, AskId, Block, Command, Json, Rename, Say, Unqueued, text_block, tool_block
from .util import OUT_LIMIT


class Pi(Adapter):
    """pi --mode rpc: JSONL commands on stdin, responses and session events on stdout (Pi's docs/rpc.md)."""

    # its steering queue: a message typed while it works reaches it before its next model call; Edit takes back
    # those it hasn't (clear_queue), and its next steer brings them again once edited
    QUEUE_KEYS = ["edit"]

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str) -> None:
        super().__init__(b, args, resume, cwd)
        self.n = 0
        self.pending: dict[Any, Callable[[Json], object]] = {}
        self.m = 0
        self.asks: dict[AskId, str] = {}
        self.provider, self.model_id, self.thinking = "", "", ""
        own = self.b.prev_resume if self.resume else ""  # its session file; else the folder's newest
        self.start([*util.resolve("pi"), "--mode", "rpc",
                    *(["--session", own] if own else ["--continue"] if self.resume else []), *self.args])

    def rpc(self, cmd: Json, then: Callable[[Json], object] | None = None) -> None:
        """A command whose response matters: then(data) runs on success (a failure shows as a note)."""
        self.n += 1
        rid = f"deck-{self.n}"
        if then is not None:
            self.pending[rid] = then
        self.send({**cmd, "id": rid})

    def conversations(self) -> list[tuple[str, str]]:
        """Pi's session files for this folder (no RPC lists them), labelled like its /resume."""
        cur = str(self.b.status.get("resume") or "")
        agent_dir = Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi" / "agent")
        d = Path(cur).parent if cur.endswith(".jsonl") else agent_dir / "sessions" / project_slug(self.cwd, "pi")

        def parse(f: Path, mtime: float, lines: list[bytes]) -> tuple[str, str]:
            name = first = ""
            for line in lines:
                if b'"session_info"' not in line and (first or b'"role":"user"' not in line):
                    continue
                try:
                    e = util.obj(json.loads(line))
                except ValueError:
                    continue
                if e.get("type") == "session_info":
                    name = str(e.get("name") or name)
                elif e.get("type") == "message" and util.obj(e.get("message")).get("role") == "user":
                    first = util.text_of(util.obj(e["message"]).get("content")).strip()
            if (name or first) and str(f) != cur:
                return f"{time.strftime('%b %d %H:%M', time.localtime(mtime))}  {name or first}", str(f)
            return "", ""

        return scan_conversations(list(d.glob("*.jsonl")), parse)

    def slash_compact(self, arg: str) -> None:
        def done(data: Json) -> None:
            before, after = data.get("tokensBefore"), data.get("estimatedTokensAfter")
            self.b.note(f"Compacted ({before} → about {after} tokens)" if before and after else "Compacted")
        self.rpc({"type": "compact", **({"customInstructions": arg} if arg else {})}, done)

    def slash_model(self, arg: str) -> None:
        """/model: pick from Pi's models; /model <name>: the one matching it (or a pick among several)."""
        def choose(data: Json) -> None:
            raw = [util.obj(m) for m in util.arr(data.get("models"))]
            items = [(f"{m.get('name') or m.get('id')} ({m.get('provider')})", m) for m in raw]
            if arg:
                hits = fuzzy(arg, items, lambda _, m: str(m.get("id") or ""),
                             lambda _, m: f"{m.get('provider')}/{m.get('id')}", lambda _, m: str(m.get("name") or ""))
                if not hits:
                    self.b.note(f"No model matches {arg}", err=True)
                    return
                if len(hits) == 1:
                    self.set_model(hits[0][1])
                    return
                items = hits
            items.sort(key=lambda x: x[1].get("provider") != self.provider)  # the current provider's first
            self.pick("Which model?", items[:16], self.set_model)
        self.rpc({"type": "get_available_models"}, choose)

    def set_model(self, m: Json) -> None:
        def done(_: Json) -> None:
            self.b.pref(model={"provider": m.get("provider"), "id": m.get("id")})
            self.send({"type": "get_state"})  # its reply redraws the status bar
        self.rpc({"type": "set_model", "provider": m.get("provider"), "modelId": m.get("id")}, done)

    def slash_thinking(self, arg: str) -> None:
        if arg:  # thinking_level_changed redraws the bar
            self.rpc({"type": "set_thinking_level", "level": arg}, lambda _: self.b.pref(effort=arg))
        else:
            self.rpc({"type": "get_available_thinking_levels"},
                     lambda data: self.pick("Thinking level?", [(str(x), str(x)) for x in util.arr(data.get("levels"))],
                                            self.slash_thinking))

    slash_effort = slash_thinking  # Pi's effort is its thinking level

    def command(self, c: Command) -> None:
        match c:
            case Rename(title=title):  # the tab renamed: so is the session, as /resume and Pi's own lists show it
                self.rpc({"type": "set_session_name", "name": title})
            case Say(text=text) if text.strip():
                cmd: Json = {"type": "prompt", "message": text}
                if self.busy:
                    cmd["streamingBehavior"] = "steer"  # typed while working: delivered before its next model call
                self.send(cmd)
            case Abort():
                self.send({"type": "abort"})
            case Answer(id=aid, value=v) if aid in self.asks:
                method = self.asks.pop(aid)
                res: Json = ({"cancelled": True} if v is None else
                             {"confirmed": v == "Yes"} if method == "confirm" else {"value": v})
                self.send({"type": "extension_ui_response", "id": aid, **res})
                self.b.answered(aid)
            case _:
                pass

    def take_back(self) -> None:
        with self.b.lock:
            waiting, self.b.waiting = self.b.waiting, []
        if waiting:
            self.rpc({"type": "clear_queue"})
        for qid, _ in waiting:
            self.b.emit(Unqueued(qid))

    def message(self, msg: Json, live: bool) -> None:
        """A finished message (live, or from the history)."""
        match msg.get("role"):
            case "user":
                self.b.user(util.text_of(msg.get("content")))
            case "assistant":
                self._assistant_message(msg, live)
            case "toolResult" if not live:  # live ones came as tool_execution_end
                self.b.tool_end(msg.get("toolCallId"), util.text_of(msg.get("content")), msg.get("isError"))
            case "bashExecution":
                self.b.note(f"$ {msg.get('command')}\n{str(msg.get('output') or '')[-OUT_LIMIT:]}")
            case _:
                pass

    def _assistant_message(self, msg: Json, live: bool) -> None:
        if not live:
            self.m += 1
        blocks: list[Block] = []
        for c in map(util.obj, util.arr(msg.get("content"))):
            match c.get("type"):
                case "text":
                    blocks.append(text_block(str(c.get("text") or "")))
                case "thinking":
                    blocks.append(text_block(str(c.get("thinking") or ""), "think"))
                case "toolCall":
                    blocks.append(tool_block(c.get("id"), c.get("name"), util.obj(c.get("arguments"))))
                case _:
                    pass
        self.b.msg(self.m, blocks)
        err_text = str(msg.get("errorMessage") or "")
        if msg.get("stopReason") == "aborted" or "operation was aborted" in err_text:
            self.b.note("Stopped")  # a stopped turn can be saved as an error ("This operation was aborted")
        elif msg.get("stopReason") == "error":
            self.b.note(err_text or "The model returned an error", err=True)

    def _btw_parse(self, ev: Json, side: Side) -> str | None:
        et = ev.get("type")
        if et == "message_update":
            u = util.obj(ev.get("assistantMessageEvent"))
            if u.get("type") == "text_delta":
                side.add(self.b, str(u.get("delta") or ""))
        elif et == "message_end":
            msg = util.obj(ev.get("message"))
            if msg.get("role") == "assistant":
                if txt := util.text_of(msg.get("content")):
                    side.text = txt
                if msg.get("stopReason") == "error":
                    return str(msg.get("errorMessage") or "The model returned an error")
        return None

    def run_btw(self, bid: str, question: str) -> None:
        """Answer /btw in a forked, ephemeral, tool-less pi -p --mode json subprocess."""
        argv = [*util.resolve("pi"), "-p", "--no-session", "--no-tools", "--mode", "json"]
        sess = str(self.b.status.get("resume") or "")
        if sess and Path(sess).is_file():
            argv.extend(["--fork", sess])
        pref = util.obj(self.b.prefs.get("model"))
        prov, mid = str(pref.get("provider") or self.provider or ""), str(pref.get("id") or self.model_id or "")
        if prov and mid:
            argv.extend(["--provider", prov, "--model", mid])
        elif mid:
            argv.extend(["--model", mid])
        if thinking := str(self.b.prefs.get("effort") or self.thinking or ""):
            argv.extend(["--thinking", thinking])
        argv.extend(["--", btw_prompt(question)])
        self.btw_proc(bid, argv, self._btw_parse)

    def _on_response(self, ev: Json) -> None:
        data = util.obj(ev.get("data"))
        then = self.pending.pop(ev.get("id"), None)
        if then and ev.get("success"):
            then(data)
        elif ev.get("command") == "get_messages" and ev.get("success"):
            for msg in map(util.obj, util.arr(data.get("messages"))):
                self.message(msg, live=False)
            self.b.state("your_turn")
        elif ev.get("command") == "get_state" and ev.get("success"):
            model = util.obj(data.get("model"))
            self.provider = str(model.get("provider") or self.provider)
            self.model_id = str(model.get("id") or self.model_id)
            self.thinking = str(data.get("thinkingLevel") or self.thinking)
            self.b.bar(model.get("name") or model.get("id"), data.get("thinkingLevel"))
            self.b.name(str(data.get("sessionName") or ""))  # a resumed session keeps its name
            if sf := data.get("sessionFile"):
                self.b.save(resume=sf)
        elif not ev.get("success"):
            self.b.note(str(ev.get("error") or "command failed"), err=True)

    def _on_ui_request(self, ev: Json) -> None:
        method = str(ev.get("method") or "")
        title = "\n".join(str(x) for x in (ev.get("title"), ev.get("message")) if x)
        if method in ("select", "confirm"):
            rid: AskId = ev["id"]
            self.asks[rid] = method
            opts = [str(o) for o in util.arr(ev.get("options"))] if method == "select" else ["Yes", "No"]
            self.b.ask(rid, title, opts, skip=True)
        elif method in ("input", "editor"):  # a text answer: the card's box, or the message box
            rid_s = str(ev["id"])
            self.questions(rid_s, [{"question": title, "options": []}], lambda answers: self.send(
                {"type": "extension_ui_response", "id": ev["id"],
                 **({"value": answers[0][0]} if answers else {"cancelled": True})}))
        elif method == "notify":
            self.b.note(str(ev.get("message") or ""), err=ev.get("notifyType") == "error")

    def event(self, raw: Any) -> None:
        ev = util.obj(raw)
        match ev.get("type"):
            case "response":
                self._on_response(ev)
            case "agent_start":
                self.working(True)
            case "agent_settled":
                self.working(False)
                self.send({"type": "get_state"})  # the model or thinking level may have changed (/model)
            case "message_start" if util.obj(ev.get("message")).get("role") == "assistant":
                self.m += 1
            case "message_update":
                u = util.obj(ev.get("assistantMessageEvent"))
                if u.get("type") in ("text_delta", "thinking_delta"):
                    self.b.delta(self.m, u.get("contentIndex", 0),
                                 "text" if u["type"] == "text_delta" else "think", str(u.get("delta") or ""))
            case "message_end":
                self.message(util.obj(ev.get("message")), live=True)
            case "tool_execution_end":
                r = ev.get("result")
                out = util.text_of(util.obj(r).get("content")) if isinstance(r, dict) else str(r or "")
                self.b.tool_end(ev.get("toolCallId"), out, ev.get("isError"))
            case _:
                self._on_meta_event(ev)

    def _on_meta_event(self, ev: Json) -> None:
        match ev.get("type"):
            case "session_info_changed":
                self.b.name(str(ev.get("name") or ""))
            case "thinking_level_changed":
                self.send({"type": "get_state"})
            case "auto_retry_start":
                self.b.note(f"Retrying ({ev.get('errorMessage', '')})")
            case "compaction_start":
                self.b.note("Compacting the conversation…")
            case "extension_ui_request":
                self._on_ui_request(ev)
            case "extension_error":
                self.b.note(f"Extension error: {ev.get('error')}", err=True)
            case _:
                pass

    def run(self, first: str) -> int:
        m, effort = util.obj(self.b.prefs.get("model")), self.b.prefs.get("effort")
        if m.get("id"):  # this session's earlier picks
            self.rpc({"type": "set_model", "provider": m.get("provider"), "modelId": m["id"]})
        if effort:
            self.rpc({"type": "set_thinking_level", "level": effort})
        self.send({"type": "get_state"})
        self.send({"type": "get_messages"})
        if first:
            self.send({"type": "prompt", "message": first})
        return self.pump(self.event)
