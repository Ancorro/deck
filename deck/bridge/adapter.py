import json
import re
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from ..core.prompts import prompt as _prompt
from . import util
from .bridge import AGENT_FROM, STAMP, Bridge
from .protocol import (
    Abort,
    Answer,
    AskId,
    Attach,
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
)

SLASH = re.compile(r"^/([a-z][\w-]*)\s*(.*)$", re.S)
HOLD_KEYS = ["sendnow", "edit"]


def btw_prompt(question: str) -> str:
    return f"<btw_side_question>\n{_prompt('btw_instruction')}\n</btw_side_question>\n\n{question}"


def stamp_text(text: str, src: str = "") -> str:
    return f"[{datetime.now().astimezone():%a %Y-%m-%d %H:%M %z}{' · ' + src if src else ''}] {text}"


def read_text(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8") if path else ""
    except OSError:
        return ""


def fuzzy[V](arg: str, items: list[tuple[str, V]], *names: Callable[[str, V], str]) -> list[tuple[str, V]]:
    a, names = arg.strip().lower(), names or (lambda label, _v: label,)
    keys = [(x, [n(*x).lower() for n in names]) for x in items]
    return [x for x, k in keys if a in k] or [x for x, k in keys if any(a in n for n in k)]


def scan_conversations(files: list[Path], parse: Callable[[Path, float, list[bytes]], tuple[str, str]], *,
                       head: int = 256 * 1024, tail: int = 64 * 1024, limit: int = 40) -> list[tuple[str, str]]:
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
    id: str
    proc: subprocess.Popen[bytes] | None = None
    text: str = ""
    aborted: bool = False
    turn: str = ""
    err: str = ""
    done: threading.Event = field(default_factory=threading.Event)

    def add(self, b: Bridge, delta: str) -> None:
        if delta:
            self.text += delta
            b.emit(BtwDelta(self.id, delta))

    def finish(self, b: Bridge, err: str | None = None) -> None:
        text = self.text.strip()
        if self.aborted:
            b.emit(Btw(self.id, status="done", text=f"{text}\n\n*(Stopped)*" if text else "Stopped"))
        elif err is not None:
            b.emit(Btw(self.id, status="error", text=err))
        else:
            b.emit(Btw(self.id, status="done", text=text or "(no response)"))


class Adapter:
    NATIVE_QUEUE = False
    QUEUE_KEYS: list[str] = []
    YOLO = ""
    MODES: tuple[tuple[str, str], ...] = ()
    MODE_ALIASES: dict[str, str] = {}
    MODE_TITLE = "Permission mode"

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str) -> None:
        self.b, self.resume, self.cwd, self.busy = b, resume, cwd, False
        self.yolo = bool(b.prefs.get("yolo", self.YOLO in args)) if self.YOLO else False
        self.args = [a for a in args if not self.YOLO or a != self.YOLO]
        self.p: Any = None
        self.wlock = threading.Lock()
        self.hold_lock = threading.Lock()
        self.held: list[tuple[str, Say]] = []
        self.pending_notes: list[tuple[str, str]] = []
        self.aborted = False
        self.sides: dict[str, Side] = {}
        self.sides_lock = threading.Lock()
        self.picks: dict[str, tuple[Callable[[Any], object], dict[str, Any]]] = {}
        self.quiz: Quiz | None = None
        self.menu: str | None = None
        self.restarting = False

    def flag(self, name: str) -> str:
        if name in self.args and (i := self.args.index(name)) + 1 < len(self.args):
            value = self.args[i + 1]
            del self.args[i:i + 2]
            return value
        return ""

    def start(self, argv: list[str], *, env: dict[str, str] | None = None) -> None:
        self.p = util.popen(argv, self.cwd, stderr=None, env=env)

    def send(self, obj: Json) -> None:
        with self.wlock:
            try:
                self.p.stdin.write(json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n")
                self.p.stdin.flush()
            except (OSError, ValueError):
                return

    def pump(self, handler: Callable[[Any], None]) -> int:
        for ev in util.jsonl(self.p.stdout):
            try:
                handler(ev)
            except (OSError, ValueError, RuntimeError, LookupError, TypeError) as e:
                self.b.note(f"Bridge event error: {e}", err=True)
        return int(self.p.wait())

    def kill(self) -> None:
        self.btw_abort("")
        util.kill_tree(self.p)

    def restart(self) -> None:
        self.restarting = True
        self.kill()

    def run(self, first: str) -> int:
        raise NotImplementedError

    def command(self, c: Command) -> None:
        pass

    def handle(self, c: Command) -> None:
        match c:
            case BtwAbort(id=bid):
                self.btw_abort(bid)
            case BtwDismiss(id=bid) if bid:
                self.b.emit(BtwGone(bid))
            case Menu():
                self.menu_command(c)
            case Attach():
                self.attach_note(c)
            case Say():
                self.say(c)
            case Answer():
                self._answer(c)
            case Abort():
                with self.hold_lock:
                    self.aborted = True
                self.unhold()
                self.command(c)
            case SendNow() | Unhold():
                self.held_key(c)
            case _:
                self.command(c)

    def held_key(self, c: SendNow | Unhold) -> None:
        match c:
            case SendNow():
                if not self.send_held():
                    self.send_now()
            case Unhold():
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

    def attach_note(self, c: Attach) -> None:
        text = c.text.strip()
        if not text:
            return
        src = " ".join(c.src.replace("]", ")").split())
        tag = _prompt("attach_note_tag")
        hdr = f"[Deck: {tag} from {src}]" if src else f"[Deck: {tag}]"
        note = f"{hdr}\n{text}\n[/Deck: attached note]"
        with self.hold_lock:
            if c.key:
                self.pending_notes = [n for n in self.pending_notes if n[0] != c.key]
            self.pending_notes.append((c.key, note))

    def say(self, c: Say) -> None:
        self.menu = None
        text = c.text.strip()
        m = SLASH.match(text)
        if not text:
            self.command(c)
        elif re.fullmatch(r"/+", text):
            self.b.note("A lone / isn't a command: type the command's name after it, or send a message")
        elif m and m[1].lower() == "btw":
            self.start_btw(m[2].strip())
        elif m and (fn := self.slash(m[1])):
            self.b.user(text)
            fn(m[2].strip())
        elif self.quiz and self.quiz.qs[self.quiz.i].get("other", True):
            self.quiz_answer({"other": text})
        elif self.quiz:
            self.b.note("Pick an option above, or Skip")
        elif self.asking():
            self.command(replace(c, text=text))
        else:
            src = " ".join(c.src.replace("]", ")").split())
            stamped = text if text.startswith("/") or self.b.clean else stamp_text(text, src)
            if not text.startswith("/"):
                with self.hold_lock:
                    notes, self.pending_notes = self.pending_notes, []
                if notes:
                    stamped = stamped + "\n\n" + "\n\n".join(n for _, n in notes)
            self.queue_say(replace(c, text=stamped), text, src)

    def queue_say(self, c: Say, text: str, src: str) -> None:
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
        if item:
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
        with self.hold_lock:
            items, self.held = self.held, []
        if items:
            self.b.clear_waiting({qid for qid, _ in items})
        return bool(items)

    def take_back(self) -> None:
        pass

    def send_now(self) -> None:
        pass

    def idle_state(self) -> None:
        self.b.state("working" if self.busy else "your_turn")

    def asking(self) -> bool:
        return bool(self.quiz)

    def pick[V](self, title: str, options: list[tuple[str, V]], then: Callable[[V], object]) -> None:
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
        if self.menu is None:
            self.b.note(text)
        else:
            self.b.emit(MenuReply(self.menu, message=text))
            self.menu = None

    def questions(self, key: str, qs: list[Json], then: Callable[[list[list[str]] | None], object]) -> None:
        self.quiz = Quiz(key, qs, then)
        self.quiz_card()

    def quiz_card(self) -> None:
        z = self.quiz
        assert z
        q, n = z.qs[z.i], len(z.qs)
        first, nl, rest = str(q.get("question", "")).partition("\n")
        title = first + (f" ({z.i + 1} of {n})" if n > 1 else "") + nl + rest
        self.b.ask(z.aid, title, [str(o) for o in util.arr(q.get("options"))], multi=bool(q.get("multi")),
                   other=bool(q.get("other", True)), skip=True, hints=q.get("hints"))

    def quiz_answer(self, v: Any) -> None:
        z, self.quiz = self.quiz, None
        assert z
        self.b.answered(z.aid, value=v)
        z.answers.append([] if v is None else [str(util.obj(v).get("other", "")).strip()] if isinstance(v, dict) else
                         [str(x) for x in util.arr(v)] if isinstance(v, list) else [str(v)])
        z.i += 1
        if z.i < len(z.qs):
            self.quiz = z
            self.quiz_card()
            return
        self.idle_state()
        z.then(z.answers if any(z.answers) else None)

    def quiz_drop(self, key: AskId, how: str = "") -> None:
        if self.quiz and self.quiz.key == key:
            self.b.answered(self.quiz.aid, how)
            self.quiz = None

    def quiz_cancel(self) -> None:
        if z := self.quiz:
            self.quiz_drop(z.key, "Cancelled")
            z.then(None)

    def start_btw(self, question: str) -> None:
        if question:
            bid = f"btw-{time.monotonic_ns()}"
            self.b.emit(Btw(bid, question))
            threading.Thread(target=self.btw_thread, args=(bid, question), daemon=True).start()

    def btw_thread(self, bid: str, question: str) -> None:
        try:
            self.run_btw(bid, question)
        except Exception as e:  # noqa: BLE001
            Side(bid).finish(self.b, f"/btw failed: {e}")

    def run_btw(self, bid: str, question: str) -> None:
        raise NotImplementedError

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
        for key, side in hit:
            side.aborted = True
            if side.proc:
                util.kill_tree(side.proc)
            else:
                self.btw_cancel(key, side)

    def btw_cancel(self, key: str, side: Side) -> None:
        pass

    def btw_proc(self, bid: str, argv: list[str], parse: Callable[[Json, Side], str | None], *,
                 stdin: str = "", env: dict[str, str] | None = None) -> None:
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
        pass

type Done = Callable[[Any], object]
type Fail = Callable[[Json], object]


class JsonRpcAdapter(Adapter):
    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str) -> None:
        super().__init__(b, args, resume, cwd)
        self.n = 0
        self.pending: dict[Any, tuple[Done | None, Fail | None]] = {}
        self.nlock = threading.Lock()

    def request(self, method: str, params: Json, then: Done | None = None, fail: Fail | None = None) -> None:
        with self.nlock:
            self.n += 1
            rid = self.n
            self.pending[rid] = (then, fail)
        self.send({"jsonrpc": "2.0", "method": method, "params": params, "id": rid})

    def notify(self, method: str, params: Json) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def reply(self, rid: Any, result: Any = None, *, error: str = "", code: int = -32601) -> None:
        self.send({"jsonrpc": "2.0", "id": rid, **({"error": {"code": code, "message": error}} if error
                                                   else {"result": result})})

    def response(self, ev: Json) -> None:
        with self.nlock:
            then, fail = self.pending.pop(ev.get("id"), (None, None))
        if "error" in ev:
            err = util.obj(ev["error"])
            if fail:
                fail(err)
            else:
                self.b.note(str(err.get("message") or "The agent refused a request"), err=True)
        elif then:
            then(ev.get("result"))

