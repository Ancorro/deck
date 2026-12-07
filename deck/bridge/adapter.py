"""Base adapters: the page's commands (a message, its queue while the agent works, question cards, menus, /btw,
/resume and /new), what the slash commands share, and the stdio JSON-RPC transport."""
import json
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from . import util
from .bridge import AGENT_FROM, STAMP, Bridge
from .protocol import (
    Abort,
    Answer,
    AskId,
    Btw,
    BtwAbort,
    BtwDelta,
    BtwDismiss,
    BtwGone,
    Command,
    Json,
    Menu,
    MenuReply,
    Queued,
    Say,
    SendNow,
    Unhold,
    Unqueued,
)

BTW_INSTRUCTION = (
    "This is a quick, ephemeral side question (/btw) from the user. "
    "Answer concisely using only what you already know from this conversation. "
    "Do NOT call any tools, do NOT read or edit files, do NOT run commands, "
    "and do NOT continue, resume, or steer the main task."
)
SLASH = re.compile(r"^/([a-z][\w-]*)\s*(.*)$", re.S)
HOLD_KEYS = ["sendnow", "edit"]  # a message Deck holds till the turn ends: send it now, or take it back to edit


def btw_prompt(question: str) -> str:
    """Wrap a /btw side question so the forked context answers concisely without tools or side effects."""
    return f"<btw_side_question>\n{BTW_INSTRUCTION}\n</btw_side_question>\n\n{question}"


def stamp_text(text: str, src: str = "") -> str:
    """Prepend Deck's local timestamp and sender origin stamp to a user prompt."""
    return f"[{datetime.now().astimezone():%a %Y-%m-%d %H:%M %z}{' · ' + src if src else ''}] {text}"


def read_text(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8") if path else ""
    except OSError:
        return ""


def fuzzy[V](arg: str, items: list[tuple[str, V]], *names: Callable[[str, V], str]) -> list[tuple[str, V]]:
    """The items whose names (the label, by default) equal arg, else those holding it, case aside."""
    a, names = arg.strip().lower(), names or (lambda label, _v: label,)
    keys = [(x, [n(*x).lower() for n in names]) for x in items]
    return [x for x, k in keys if a in k] or [x for x, k in keys if any(a in n for n in k)]


def scan_conversations(files: list[Path], parse: Callable[[Path, float, list[bytes]], tuple[str, str]], *,
                       head: int = 256 * 1024, tail: int = 64 * 1024, limit: int = 40) -> list[tuple[str, str]]:
    """The newest JSONL session files' (label, value), read from their head and tail only: logs run to many MB."""
    ranked: list[tuple[float, Path]] = []
    for f in files:
        try:
            ranked.append((f.stat().st_mtime, f))
        except OSError:
            continue
    out: list[tuple[str, str]] = []
    for mtime, f in sorted(ranked, reverse=True)[:limit]:
        try:
            with open(f, "rb") as fh:
                chunk = fh.read(head)
                size = fh.seek(0, 2)
                if size > head:
                    fh.seek(max(head, size - tail))
                    chunk += (b"\n" if size > head + tail else b"") + fh.read(tail)
        except OSError:
            continue
        label, value = parse(f, mtime, chunk.splitlines())
        if label:
            out.append((label, value))
    return out


@dataclass(slots=True)
class Quiz:
    """questions() asked and not all answered: their cards go one at a time."""
    key: str
    qs: list[Json]
    then: Callable[[list[list[str]] | None], object]
    i: int = 0
    answers: list[list[str]] = field(default_factory=list[list[str]])

    @property
    def aid(self) -> str:
        return f"{self.key}#{self.i}"


@dataclass(slots=True)
class Side:
    """A /btw side question in progress: in a process of its own, or in a fork of the agent's conversation."""
    id: str
    proc: subprocess.Popen[bytes] | None = None
    text: str = ""
    aborted: bool = False
    turn: str = ""  # Codex: the fork's turn, to interrupt
    err: str = ""
    kinds: dict[str, str] = field(default_factory=dict[str, str])  # OpenCode: each part's type, by id
    done: threading.Event = field(default_factory=threading.Event)

    def add(self, b: Bridge, delta: str) -> None:
        if delta:
            self.text += delta
            b.emit(BtwDelta(self.id, delta))

    def finish(self, b: Bridge, err: str | None = None) -> None:
        """Its card's end: what it said so far if stopped, the error, or the answer."""
        text = self.text.strip()
        if self.aborted:
            b.emit(Btw(self.id, status="done", text=f"{text}\n\n*(Stopped)*" if text else "Stopped"))
        elif err is not None:
            b.emit(Btw(self.id, status="error", text=err))
        else:
            b.emit(Btw(self.id, status="done", text=text or "(no response)"))


class Adapter:
    """One agent. handle() takes the page's commands, run() drives the agent until it exits (its exit code)."""
    MODEL_IN_PROTOCOL = False  # its --model is Deck's default, sent in its protocol, not a flag for its server
    NATIVE_QUEUE = False  # True when the agent queues input itself while busy (Claude PTY); else Adapter holds it
    QUEUE_KEYS: list[str] = []  # what works on a message it queues itself (NATIVE_QUEUE, or one sent now)
    YOLO = ""  # the agent's skip-permissions flag in args: the adapter applies it itself
    MODES: tuple[tuple[str, str], ...] = ()  # /mode's choices: (label, mode)
    MODE_ALIASES: dict[str, str] = {}
    MODE_TITLE = "Permission mode"

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str) -> None:
        self.b, self.resume, self.cwd, self.busy = b, resume, cwd, False
        self.yolo = bool(b.prefs.get("yolo", self.YOLO in args)) if self.YOLO else False
        self.args = [a for a in args if not self.YOLO or a != self.YOLO]
        self.default_model = self.flag("--model") if self.MODEL_IN_PROTOCOL else ""
        self.p: Any = None  # the agent's process
        self.wlock = threading.Lock()
        self.hold_lock = threading.Lock()
        self.held: list[tuple[str, Say]] = []  # messages typed while it works, sent when the turn ends
        self.aborted = False  # Stop came: what is held is not sent when the turn ends
        self.sides: dict[str, Side] = {}  # /btw side questions, by process or fork id
        self.sides_lock = threading.Lock()
        self._btw_lock = self.sides_lock  # temporary step-1 alias (removed in step 2)
        self._btw_procs: dict[str, Json] = {}  # temporary step-1 alias (removed in step 2)
        self.picks: dict[str, tuple[Callable[[Any], object], dict[str, Any]]] = {}  # pick() cards still open
        self.quiz: Quiz | None = None
        self.menu: str | None = None  # the page's tool row asked for a small menu (its request id): pick() goes there
        self.restarting = False

    def flag(self, name: str) -> str:
        """A flag's value, taken out of args (Deck's own flags, which the agent doesn't know)."""
        if name in self.args and (i := self.args.index(name)) + 1 < len(self.args):
            value = self.args[i + 1]
            del self.args[i:i + 2]
            return value
        return ""

    # ---- the agent's process ----
    def start(self, argv: list[str]) -> None:
        self.p = util.popen(argv, self.cwd, stderr=None)

    def send(self, obj: Json) -> None:
        with self.wlock:
            try:
                self.p.stdin.write(json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n")
                self.p.stdin.flush()
            except (OSError, ValueError):
                return  # it exited: run() reports that

    def pump(self, handler: Callable[[Any], None]) -> int:
        for ev in util.jsonl(self.p.stdout):
            handler(ev)
        return int(self.p.wait())

    def kill(self) -> None:
        self.btw_abort("")
        util.kill_tree(self.p)

    def restart(self) -> None:
        """End the agent; run() starts it again (on new settings it takes only at start)."""
        self.restarting = True
        self.kill()

    def run(self, first: str) -> int:
        raise NotImplementedError

    def command(self, c: Command) -> None:
        """A command for the agent itself: a message, Stop, an answer to one of its own questions, a rename."""

    # ---- the page's commands ----
    def handle(self, c: Command) -> None:
        match c:
            case BtwAbort(id=bid):
                self.btw_abort(bid)
            case BtwDismiss(id=bid) if bid:
                self.b.emit(BtwGone(bid))
            case Menu():
                self.menu_command(c)
            case Say():
                self.say(c)
            case Answer():
                self._answer(c)
            case Abort():
                self._abort(c)
            case SendNow():
                self._dispatch_held()
            case Unhold():
                self._release_held()
            case _:
                self.command(c)

    def _abort(self, c: Abort) -> None:
        with self.hold_lock:
            self.aborted = True
        self.unhold()
        self.command(c)

    def _dispatch_held(self) -> None:
        if not self.send_held():
            self.send_now()

    def _release_held(self) -> None:
        if not self.unhold():
            self.take_back()

    def _answer(self, c: Answer) -> None:
        if self.quiz and c.id == self.quiz.aid:
            self.quiz_answer(c.value)
        elif isinstance(c.id, str) and c.id in self.picks:
            then, values = self.picks.pop(c.id)
            self.b.answered(c.id)
            self.idle_state()
            if c.value in values:
                then(values[c.value])
        else:
            self.command(c)

    def slash(self, name: str) -> Callable[[str], object] | None:
        fn = getattr(self, "slash_" + name.replace("-", "_"), None)
        return cast(Callable[[str], object], fn) if callable(fn) else None

    def menu_command(self, c: Menu) -> None:
        m = SLASH.match(c.text.strip())
        fn = self.slash(m[1]) if m else None
        if not (m and fn):
            self.b.emit(MenuReply(c.rid))
            return
        self.menu = c.rid
        fn(m[2].strip())

    def say(self, c: Say) -> None:
        self.menu = None
        text = c.text.strip()
        m = SLASH.match(text)
        if not text:
            self.command(c)
        elif re.fullmatch(r"/+", text):
            self.b.note("A lone / isn't a command: type the command's name after it, or send a message")
        elif m and m[1].lower() == "btw":  # never in the chat's history, never queued behind a busy turn
            self.start_btw(m[2].strip())
        elif m and (fn := self.slash(m[1])):
            self.b.user(text)
            fn(m[2].strip())
        elif self.quiz and self.quiz.qs[self.quiz.i].get("other", True):
            self.quiz_answer({"other": text})
        elif self.quiz:
            self.b.note("Pick an option above, or Skip")
        elif self.asking():  # a typed answer to its question, not a message: no stamp
            self.command(replace(c, text=text))
        else:
            src = " ".join(c.src.replace("]", ")").split())
            stamped = text if text.startswith("/") or self.b.clean else stamp_text(text, src)
            self.queue_say(replace(c, text=stamped), text, src)

    def queue_say(self, c: Say, text: str, src: str) -> None:
        """A message: sent now when idle; while it works, held till the turn ends unless the agent queues it itself
        or it is sent now."""
        qid = f"q-{time.monotonic_ns()}"
        with self.hold_lock:
            busy = self.busy
            hold = busy and not (self.NATIVE_QUEUE or c.now)
            if hold:
                self.held.append((qid, c))
        if busy:
            with self.b.lock:
                self.b.waiting.append((qid, text))
        self.b.emit(Queued(qid, text, HOLD_KEYS if hold else self.QUEUE_KEYS if busy else [],
                           src if AGENT_FROM.fullmatch(src) else None))
        if not hold:
            self.command(c)

    def working(self, on: bool) -> None:
        with self.hold_lock:
            if on:
                self.aborted = False
            if on == self.busy:
                return
            self.busy = on
            send = not on and not self.aborted and self.held
            item = self.held.pop(0) if send else None
        self.b.state("working" if on else "your_turn")
        if item:  # off this thread: sending may wait on the agent, which is what called working()
            threading.Thread(target=self.send_held_one, args=(item[1],), daemon=True).start()

    def send_held_one(self, c: Say) -> None:
        try:
            self.command(c)
        except (OSError, ValueError) as e:
            self.b.note(f"Couldn't send queued message: {e}", err=True)

    def send_held(self) -> bool:
        with self.hold_lock:
            items, self.held = self.held, []
            self.aborted = False
        for _, c in items:
            self.command(c)
        return bool(items)

    def unhold(self) -> bool:
        """Take back what Deck holds: the page puts it in the message box to edit."""
        with self.hold_lock:
            items, self.held = self.held, []
        ids = {qid for qid, _ in items}
        with self.b.lock:
            self.b.waiting = [w for w in self.b.waiting if w[0] not in ids]
        for qid in ids:
            self.b.emit(Unqueued(qid))
        return bool(items)

    def take_back(self) -> None:
        """Take back what the agent queued itself (NATIVE_QUEUE)."""

    def send_now(self) -> None:
        """Send what the agent queued itself now (NATIVE_QUEUE)."""

    def idle_state(self) -> None:
        self.b.state("working" if self.busy else "your_turn")

    # ---- question cards ----
    def asking(self) -> bool:
        return bool(self.quiz)

    def pick[V](self, title: str, options: list[tuple[str, V]], then: Callable[[V], object]) -> None:
        """A card (or the menu asked for) of options; then(value) once one is picked."""
        labels: dict[str, Any] = {}
        for label, value in options:
            label = " ".join(STAMP.sub("", str(label)).split())[:80] or "(untitled)"
            while label in labels:
                label += " "
            labels[label] = value
        pid = f"pick-{time.monotonic_ns()}"
        if labels:
            self.picks[pid] = (then, labels)
        if self.menu is not None:
            self.b.emit(MenuReply(self.menu, pid if labels else None, title if labels else None, list(labels)))
            self.menu = None
        elif labels:
            self.b.ask(pid, title, list(labels))
        else:
            self.b.note("Nothing to choose from")

    def menu_note(self, text: str) -> None:
        """Why there is nothing to pick: in the menu asked for, else a note."""
        if self.menu is None:
            self.b.note(text)
        else:
            self.b.emit(MenuReply(self.menu, message=text))
            self.menu = None

    def questions(self, key: str, qs: list[Json], then: Callable[[list[list[str]] | None], object]) -> None:
        """The agent's questions, a card each in turn; then(answers, a list per question) or then(None) on Skip."""
        self.quiz = Quiz(key, qs, then)
        self.quiz_card()

    def quiz_card(self) -> None:
        z = self.quiz
        assert z
        q, n = z.qs[z.i], len(z.qs)
        first, nl, rest = str(q.get("question", "")).partition("\n")
        title = first + (f" ({z.i + 1} of {n})" if n > 1 else "") + nl + rest
        self.b.ask(z.aid, title, [str(o) for o in util.arr(q.get("options"))], multi=bool(q.get("multi")),
                   other=bool(q.get("other", True)), skip=True)

    def quiz_answer(self, v: Any) -> None:
        z, self.quiz = self.quiz, None
        assert z
        self.b.answered(z.aid, value=v)
        if v is not None:
            z.answers.append([str(util.obj(v).get("other", "")).strip()] if isinstance(v, dict) else
                             [str(x) for x in util.arr(v)] if isinstance(v, list) else [str(v)])
            z.i += 1
            if z.i < len(z.qs):
                self.quiz = z
                self.quiz_card()
                return
        self.idle_state()
        z.then(z.answers if v is not None else None)

    def quiz_drop(self, key: AskId, how: str = "") -> None:
        """Its questions are gone (answered elsewhere, or their turn ended): the card says how."""
        if self.quiz and self.quiz.key == key:
            self.b.answered(self.quiz.aid, how)
            self.quiz = None

    def quiz_cancel(self) -> None:
        """Stop with questions open: they are declined."""
        if z := self.quiz:
            self.quiz_drop(z.key, "Cancelled")
            z.then(None)

    # ---- /btw ----
    def start_btw(self, question: str) -> None:
        if question:
            bid = f"btw-{time.monotonic_ns()}"
            self.b.emit(Btw(bid, question))
            threading.Thread(target=self.btw_thread, args=(bid, question), daemon=True).start()

    def btw_thread(self, bid: str, question: str) -> None:
        try:
            self.run_btw(bid, question)
        except Exception as e:  # noqa: BLE001  # the card must end, whatever went wrong: it says what
            Side(bid).finish(self.b, f"/btw failed: {e}")

    def run_btw(self, bid: str, question: str) -> None:
        Side(bid).finish(self.b, "/btw is not supported by this agent.")

    def btw_side(self, key: str, side: Side) -> None:
        with self.sides_lock:
            self.sides[key] = side

    def btw_end(self, key: str) -> Side | None:
        with self.sides_lock:
            return self.sides.pop(key, None)

    def btw_get(self, key: Any) -> Side | None:
        with self.sides_lock:
            return self.sides.get(key) if isinstance(key, str) else None

    def btw_abort(self, bid: str) -> None:
        with self.sides_lock:
            hit = [(k, s) for k, s in self.sides.items() if not bid or s.id == bid]
            legacy = [e for k, e in self._btw_procs.items() if not bid or k == bid]
        for key, side in hit:
            side.aborted = True
            if side.proc:
                util.kill_tree(side.proc)
            else:
                self.btw_cancel(key, side)
        for e in legacy:
            e["aborted"] = True
            util.kill_tree(e.get("proc"))

    def btw_cancel(self, key: str, side: Side) -> None:
        """Stop a side question running in a fork of the agent's conversation."""

    def btw_proc(self, bid: str, argv: list[str], parse: Callable[[Json, Side], str | None], *,
                 stdin: str = "", env: dict[str, str] | None = None) -> None:
        """A side question in a program of its own (a forked, tool-less print mode): parse() reads each JSON line of
        its output into the Side, returning an error message (\"\" for none given) when it reports one."""
        proc = util.popen(argv, self.cwd, stdin=subprocess.PIPE if stdin else subprocess.DEVNULL, env=env)
        side = Side(bid, proc)
        self.btw_side(bid, side)
        stderr = util.drain(proc.stderr)
        try:
            if stdin and proc.stdin is not None:
                try:
                    proc.stdin.write(stdin.encode("utf-8"))
                    proc.stdin.close()
                except OSError:
                    pass
            err: str | None = None
            for ev in util.loads(list(proc.stdout or [])):
                if (e := parse(util.obj(ev), side)) is not None:
                    err = e
            code = proc.wait()
            if err is not None or (code and not side.text.strip()):
                err = err or side.text.strip() or stderr() or f"{Path(argv[0]).stem} exited ({code})"
            side.finish(self.b, err)
        finally:
            self.btw_end(bid)

    # ---- slash commands every agent has ----
    def conversations(self) -> list[tuple[str, str]]:
        return []

    def slash_resume(self, arg: str) -> None:
        self.resume_pick(self.conversations(), arg)

    def resume_pick(self, convs: list[tuple[str, str]], arg: str) -> None:
        if arg:
            convs = [c for c in convs if arg.lower() in c[0].lower() or arg == c[1]]
        self.pick("Resume which conversation?", convs[:12], self.switch)

    def switch(self, resume_id: str) -> None:
        self.b.switch_to = resume_id
        self.b.status["name"] = ""
        self.kill()

    def slash_new(self, _arg: str) -> None:
        self.switch("")

    slash_clear = slash_new

    def mode_of(self, arg: str) -> str:
        """arg as one of MODES' modes (or an alias of one); "" for none."""
        raw, ids = arg.strip(), {v for _, v in self.MODES}
        low = self.MODE_ALIASES.get(raw.lower(), raw.lower())
        return raw if raw in ids else low if low in ids else ""

    def slash_mode(self, arg: str) -> None:
        if mode := self.mode_of(arg):
            self.set_mode(mode)
        else:
            self.pick(self.MODE_TITLE, list(self.MODES), self.slash_mode)

    def set_mode(self, mode: str) -> None:
        raise NotImplementedError

    def bar(self) -> None:
        """Redraw the status bar."""

    def next_turn(self, what: str, value: str, **prefs: Any) -> None:
        """A pick the agent takes with its next message: kept, shown, said."""
        self.b.pref(**prefs)
        self.bar()
        self.b.note(f"{what}: {value} (from the next message)")
        self.b.state("your_turn")

    scan_conversations = staticmethod(scan_conversations)  # temporary step-1 alias (removed in step 2)


type Done = Callable[[Any], object]
type Fail = Callable[[Json], object]


class JsonRpcAdapter(Adapter):
    """JSON-RPC 2.0 over the agent's stdin and stdout: requests with replies, notifications, requests from it."""

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str) -> None:
        super().__init__(b, args, resume, cwd)
        self.n = 0
        self.pending: dict[Any, tuple[Done | None, Fail | None]] = {}
        self.nlock = threading.Lock()

    def next_id(self, then: Done | None, fail: Fail | None = None) -> int:
        with self.nlock:
            self.n += 1
            self.pending[self.n] = (then, fail)
            return self.n

    def rpc(self, msg: Json, then: Any = None, *, prefix: str = "",
            before_send: Callable[[Any], object] | None = None) -> Any:
        """Temporary step-1 compatibility for adapters not yet migrated in step 2."""
        with self.nlock:
            self.n += 1
            rid: Any = f"{prefix}{self.n}" if prefix else self.n
            if then is not None:
                self.pending[rid] = (then, None)
        if before_send is not None:
            before_send(rid)
        self.send({**msg, "id": rid})
        return rid

    def pop_pending(self, rid: Any) -> Any:
        with self.nlock:
            entry = self.pending.pop(rid, None)
        return entry[0] if entry else None

    def request(self, method: str, params: Json, then: Done | None = None, fail: Fail | None = None) -> int:
        """then(result) when it answers; fail(error) when it refuses (default: failed())."""
        rid = self.next_id(then, fail)
        self.send({"jsonrpc": "2.0", "method": method, "params": params, "id": rid})
        return rid

    def notify(self, method: str, params: Json) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def reply(self, rid: Any, result: Any = None, *, error: str = "", code: int = -32601) -> None:
        self.send({"jsonrpc": "2.0", "id": rid, **({"error": {"code": code, "message": error}} if error
                                                   else {"result": result})})

    def response(self, ev: Json) -> None:
        """A reply to one of ours."""
        with self.nlock:
            then, fail = self.pending.pop(ev.get("id"), (None, None))
        if "error" in ev:
            err = util.obj(ev["error"])
            if fail:
                fail(err)
            else:
                self.failed(err, then)
        elif then:
            then(ev.get("result"))

    def failed(self, err: Json, then: Done | None) -> None:
        """A request refused, with no fail() of its own."""
        self.b.note(str(err.get("message") or "The agent refused a request"), err=True)

    def messages(self) -> Iterator[Json]:
        return map(util.obj, util.jsonl(self.p.stdout))
