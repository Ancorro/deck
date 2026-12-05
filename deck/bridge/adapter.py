"""Base adapters: common commands, question cards, streaming conversation scan, and JSON-RPC stdio transport."""
import json
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from . import util
from .bridge import AGENT_FROM, STAMP, Bridge

BTW_INSTRUCTION = (
    "This is a quick, ephemeral side question (/btw) from the user. "
    "Answer concisely using only what you already know from this conversation. "
    "Do NOT call any tools, do NOT read or edit files, do NOT run commands, "
    "and do NOT continue, resume, or steer the main task."
)


def btw_prompt(question: str) -> str:
    """Wrap a /btw side question so the forked context answers concisely without tools or side effects."""
    return f"<btw_side_question>\n{BTW_INSTRUCTION}\n</btw_side_question>\n\n{question}"


def stamp_text(text: str, src: str = "") -> str:
    """Prepend Deck's local timestamp and sender origin stamp to a user prompt."""
    return f"[{datetime.now().astimezone():%a %Y-%m-%d %H:%M %z}{' · ' + src if src else ''}] {text}"


class Adapter:
    """One agent. command() takes the page's commands, run() drives the agent until it exits (its exit code)."""
    MODEL_IN_PROTOCOL = False
    NATIVE_QUEUE = False  # True when the agent queues input itself while busy (Claude PTY); else Adapter holds it
    YOLO = ""  # the agent's skip-permissions flag in args: the adapter applies it itself

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str):
        self.b, self.resume, self.cwd, self.busy = b, resume, cwd, False
        self.yolo = self.YOLO in args
        self.args = [a for a in args if a != self.YOLO]
        self.default_model = None
        if self.MODEL_IN_PROTOCOL and "--model" in self.args:
            i = self.args.index("--model")
            if i + 1 < len(self.args):
                self.default_model = self.args[i + 1]
                del self.args[i:i + 2]
        self.p = None
        self.wlock = threading.Lock()
        self._hold_lock = threading.Lock()
        self._hold_queue: list[tuple[str, str, dict]] = []
        self._aborted = False
        self._btw_lock = threading.Lock()
        self._btw_procs: dict[str, dict] = {}
        self.picks = {}  # pick() asks still open: id -> (then, {label: value})
        self.quiz = None  # questions() asked and not all answered: their cards go one at a time
        self.menu = None  # the page's tool row asked for a small menu (its request id): the next pick() goes there

    def start(self, argv: list[str]) -> None:
        self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=self.cwd,
                                  start_new_session=not util.WINDOWS, **util.SUBPROCESS_KW)

    def send(self, obj: dict) -> None:
        with self.wlock:
            self.p.stdin.write(json.dumps(obj).encode("utf-8") + b"\n")
            self.p.stdin.flush()

    def working(self, on: bool) -> None:
        changed = False
        drain = False
        lock = getattr(self, "_hold_lock", None)
        if lock is not None:
            with lock:
                if on:
                    self._aborted = False
                if on != self.busy:
                    self.busy = on
                    changed = True
                    drain = not on and not getattr(self, "_aborted", False)
        else:
            if on:
                self._aborted = False
            if on != self.busy:
                self.busy = on
                changed = True
                drain = not on and not getattr(self, "_aborted", False)
        if changed:
            self.b.state("working" if on else "your_turn")
            if drain:
                self._drain_hold_next()

    def _drain_hold_next(self) -> None:
        lock = getattr(self, "_hold_lock", None)
        if lock is None:
            return
        with lock:
            if not self._hold_queue:
                return
            _, _, cmd = self._hold_queue.pop(0)

        def run_cmd() -> None:
            try:
                self.command(cmd)
            except (OSError, ValueError) as e:
                self.b.note(f"Couldn't send queued message: {e}", err=True)

        threading.Thread(target=run_cmd, daemon=True).start()

    def _flush_hold_now(self) -> bool:
        with self._hold_lock:
            items, self._hold_queue = self._hold_queue, []
        if not items:
            return False
        self._aborted = False
        for _, _, cmd in items:
            self.command(cmd)
        return True

    def _drop_hold_queue(self) -> bool:
        with self._hold_lock:
            items, self._hold_queue = self._hold_queue, []
        if not items:
            return False
        drop = {qid for qid, _, _ in items}
        with self.b.lock:
            self.b.waiting = [(q, t) for q, t in self.b.waiting if q not in drop]
        for qid, _, _ in items:
            self.b.emit({"t": "unqueued", "id": qid})
        return True

    def handle(self, c: dict) -> None:
        if c.get("t") == "btw_abort":
            self.btw_abort(str(c.get("id") or ""))
            return
        if c.get("t") == "btw_dismiss":
            bid = str(c.get("id") or "")
            if bid:
                self.b.btw_dismiss(bid)
            return
        if c.get("t") == "menu":
            m = re.match(r"^/([a-z][\w-]*)\s*(.*)$", str(c.get("text", "")).strip(), re.S)
            fn = m and getattr(self, "slash_" + m.group(1).replace("-", "_"), None)
            self.menu = str(c.get("rid", "")) if fn else None
            if fn:
                fn(m.group(2).strip())
            else:
                self.b.emit({"t": "menu", "rid": c.get("rid"), "options": []})
            return
        if c.get("t") == "say":
            self.menu = None
        text = str(c.get("text", "")).strip() if c.get("t") == "say" else ""
        if text and re.fullmatch(r"/+", text):
            self.b.note("A lone / isn't a command: type the command's name after it, or send a message")
            return
        src = " ".join(str(c.get("from") or "").replace("]", ")").split())
        if text and not text.startswith("/") and not self.asking() and not getattr(self.b, "clean", False):
            c = {**c, "text": stamp_text(text, src)}
        m = re.match(r"^/([a-z][\w-]*)\s*(.*)$", text, re.S)
        if m and m.group(1).lower() == "btw":
            # /btw is an ephemeral side question: never record it in main chat history or queue it behind a busy turn.
            self._start_btw(m.group(2).strip())
            return
        fn = m and getattr(self, "slash_" + m.group(1).replace("-", "_"), None)
        if fn:
            self.b.user(text)
            fn(m.group(2).strip())
        elif text and self.quiz and self.quiz["qs"][self.quiz["i"]].get("other", True):
            self.quiz_answer({"other": text})
        elif text and self.quiz:
            self.b.note("Pick an option above, or Skip")
        elif c.get("t") == "answer" and self.quiz and c.get("id") == self.quiz["aid"]:
            self.quiz_answer(c.get("value"))
        elif text and self.asking():
            self.command(c)
        elif c.get("t") == "abort":
            with self._hold_lock:
                self._aborted = True
            self._drop_hold_queue()
            self.command(c)
        elif c.get("t") == "sendnow":
            if not self._flush_hold_now():
                self.send_now()
        elif c.get("t") == "unhold":
            if not self._drop_hold_queue():
                self.take_back()
        elif c.get("t") == "answer" and c.get("id") in self.picks:
            then, values = self.picks.pop(c["id"])
            self.b.answered(c["id"])
            v = c.get("value")
            self.b.state("working" if self.busy else "your_turn")
            if v in values:
                then(values[v])
        elif text:
            qid = f"q-{time.monotonic_ns()}"
            want_now = bool(c.get("now"))
            from_meta = {"from": src} if AGENT_FROM.fullmatch(src) else {}
            native_busy = False
            queued_hold = False
            with self._hold_lock:
                if self.busy:
                    if self.NATIVE_QUEUE or want_now:
                        native_busy = True
                    else:
                        self._hold_queue.append((qid, text, c))
                        queued_hold = True
            if native_busy:
                with self.b.lock:
                    self.b.waiting.append((qid, text))
                self.b.emit({"t": "queued", "id": qid, "text": text, "keys": self.QUEUE_KEYS, **from_meta})
                self.command(c)
            elif queued_hold:
                with self.b.lock:
                    self.b.waiting.append((qid, text))
                self.b.emit({"t": "queued", "id": qid, "text": text, "keys": ["sendnow", "edit"], **from_meta})
            else:
                if c.get("t") == "say":
                    self.b.emit({"t": "queued", "id": qid, "text": text, "keys": [], **from_meta})
                self.command(c)
        else:
            self.command(c)

    QUEUE_KEYS: list[str] = []

    def asking(self) -> bool:
        return bool(self.quiz)

    def send_now(self) -> None:
        pass

    def take_back(self) -> None:
        pass

    def pick(self, title: str, options: list[tuple[str, object]], then) -> None:
        if not options:
            if self.menu is not None:
                self.b.emit({"t": "menu", "rid": self.menu, "options": []})
                self.menu = None
            else:
                self.b.note("Nothing to choose from")
            return
        labels = {}
        for label, value in options:
            label = " ".join(STAMP.sub("", str(label)).split())[:80] or "(untitled)"
            while label in labels:
                label += " "
            labels[label] = value
        pid = f"pick-{time.monotonic_ns()}"
        self.picks[pid] = (then, labels)
        if self.menu is not None:
            self.b.emit({"t": "menu", "rid": self.menu, "id": pid, "title": title, "options": list(labels)})
            self.menu = None
        else:
            self.b.ask(pid, title, list(labels))

    def questions(self, key: str, qs: list[dict], then) -> None:
        self.quiz = {"key": key, "qs": qs, "i": 0, "answers": [], "then": then}
        self.quiz_card()

    def quiz_card(self) -> None:
        z = self.quiz
        q, n = z["qs"][z["i"]], len(z["qs"])
        first, nl, rest = str(q.get("question", "")).partition("\n")
        title = first + (f" ({z['i'] + 1} of {n})" if n > 1 else "") + nl + rest
        z["aid"] = f"{z['key']}#{z['i']}"
        self.b.ask(z["aid"], title, [str(o) for o in q.get("options") or []], multi=bool(q.get("multi")),
                   other=bool(q.get("other", True)), skip=True)

    def quiz_answer(self, v) -> None:
        z, self.quiz = self.quiz, None
        self.b.answered(z["aid"], value=v)
        if v is None:
            self.b.state("working" if self.busy else "your_turn")
            return z["then"](None)
        if isinstance(v, dict):
            z["answers"].append([str(v["other"]).strip()])
        else:
            z["answers"].append([str(x) for x in v] if isinstance(v, list) else [str(v)])
        z["i"] += 1
        if z["i"] < len(z["qs"]):
            self.quiz = z
            self.quiz_card()
        else:
            self.b.state("working" if self.busy else "your_turn")
            z["then"](z["answers"])

    def quiz_drop(self, key: str, how: str = "") -> None:
        if self.quiz and self.quiz["key"] == key:
            self.b.answered(self.quiz["aid"], how)
            self.quiz = None

    def switch(self, resume_id: str) -> None:
        self.b.switch_to = resume_id
        self.b.status["name"] = ""
        self.kill()

    def _start_btw(self, question: str) -> None:
        if not question:
            return
        btw_id = f"btw-{time.monotonic_ns()}"
        self.b.btw_start(btw_id, question)
        threading.Thread(target=self._run_btw_safe, args=(btw_id, question), daemon=True).start()

    def _run_btw_safe(self, btw_id: str, question: str) -> None:
        try:
            self.run_btw(btw_id, question)
        except Exception as e:
            self.b.btw_done(btw_id, f"/btw failed: {e}", err=True)

    def run_btw(self, btw_id: str, question: str) -> None:
        self.b.btw_done(btw_id, "/btw is not supported by this agent.", err=True)

    def btw_abort(self, btw_id: str) -> None:
        lock = getattr(self, "_btw_lock", None)
        if lock is None:
            return
        with lock:
            targets = [self._btw_procs[btw_id]] if btw_id and btw_id in self._btw_procs else list(self._btw_procs.values())
            for entry in targets:
                entry["aborted"] = True
                proc = entry.get("proc")
                if proc is not None:
                    util.kill_tree(proc)

    def kill(self) -> None:
        self.btw_abort("")
        util.kill_tree(self.p)

    @staticmethod
    def scan_conversations(files: list[Path], parse_fn, *, head_bytes: int = 256 * 1024,
                           tail_bytes: int = 64 * 1024, limit: int = 40) -> list[tuple[str, str]]:
        """Stream head and tail chunks of recent JSONL session files without loading multi-MB logs whole."""
        out: list[tuple[str, str]] = []
        ranked: list[tuple[float, Path]] = []
        for f in files:
            try:
                ranked.append((f.stat().st_mtime, f))
            except OSError:
                continue
        ranked.sort(key=lambda x: x[0], reverse=True)
        for mtime, f in ranked[:limit]:
            try:
                size = f.stat().st_size
                with open(f, "rb") as fh:
                    head = fh.read(head_bytes)
                    if size > head_bytes + tail_bytes:
                        fh.seek(max(head_bytes, size - tail_bytes))
                        chunk = head + b"\n" + fh.read(tail_bytes)
                    elif size > head_bytes:
                        chunk = head + fh.read(size - head_bytes)
                    else:
                        chunk = head
            except OSError:
                continue
            label, value = parse_fn(f, mtime, chunk.splitlines())
            if label:
                out.append((label, value))
        return out

    def conversations(self) -> list[tuple[str, str]]:
        return []

    def slash_resume(self, arg: str) -> None:
        convs = self.conversations()
        if arg:
            convs = [c for c in convs if arg.lower() in c[0].lower() or arg == c[1]]
        self.pick("Resume which conversation?", convs[:12], self.switch)

    def slash_new(self, _arg: str) -> None:
        self.switch("")

    slash_clear = slash_new


class JsonRpcAdapter(Adapter):
    """Thread-safe JSON-RPC / JSONL stdio adapter with request tracking and stdout/stderr pumps."""

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str):
        super().__init__(b, args, resume, cwd)
        self.n = 0
        self.pending: dict = {}
        self.nlock = threading.Lock()
        self._stderr_thread = None

    def start(self, argv: list[str]) -> None:
        self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  cwd=self.cwd, start_new_session=not util.WINDOWS)
        self._start_stderr_pump()

    def _start_stderr_pump(self) -> None:
        err = getattr(self.p, "stderr", None)
        if err is None:
            return

        def drain():
            try:
                for raw in err:
                    line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
                    if line:
                        sys.stderr.write(line)
                sys.stderr.flush()
            except OSError:
                pass

        self._stderr_thread = threading.Thread(target=drain, daemon=True)
        self._stderr_thread.start()

    def send_line(self, obj: dict) -> None:
        with self.wlock:
            if self.p is None or self.p.stdin is None:
                return
            try:
                self.p.stdin.write(json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n")
                self.p.stdin.flush()
            except (BrokenPipeError, ValueError, OSError):
                pass

    send = send_line

    def rpc(self, obj: dict, then=None, *, prefix: str = "", before_send=None):
        with self.nlock:
            self.n += 1
            rid = f"{prefix}{self.n}" if prefix else self.n
            self.pending[rid] = then
        if before_send is not None:
            before_send(rid)
        self.send({**obj, "id": rid})
        return rid

    def pop_pending(self, rid, default=None):
        with self.nlock:
            return self.pending.pop(rid, default)

    def pump(self, handler=None) -> int:
        if handler is None:
            handler = self.event
        for ev in util.jsonl(self.p.stdout):
            handler(ev)
        return self.p.wait()
