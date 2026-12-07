"""Claude Code's adapter: run interactively in a pseudo-terminal (its own UI drives permissions and questions), read
through its transcript and hooks."""
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from ..config import project_slug
from . import util
from .adapter import Adapter, btw_prompt, stamp_text
from .bridge import GOAL_SET, STAMP, Bridge, normalize_steps, unpaste
from .protocol import Abort, Answer, Clear, Command, Say, Unqueued
from .util import WINDOWS


def claude_blocks(content) -> list[dict]:
    out = []
    for c in content if isinstance(content, list) else []:
        if c.get("type") == "text":
            out.append({"kind": "text", "text": c.get("text", "")})
        elif c.get("type") == "thinking":
            out.append({"kind": "think", "text": c.get("thinking", "")})
        elif c.get("type") == "tool_use":
            if c.get("name") == "TodoWrite" and isinstance((c.get("input") or {}).get("todos"), list):
                clean = normalize_steps(c["input"]["todos"])
                if clean:
                    out.append({"kind": "steps", "items": clean})
                    continue
            out.append({"kind": "tool", "id": c.get("id"), "name": c.get("name"), "args": c.get("input") or {}})
    return out


def via_cmd(argv: list[str]) -> bool:
    """Windows runs a .cmd or .bat program through cmd.exe, which cuts an argument at its first newline."""
    return WINDOWS and bool(argv) and argv[0].lower().endswith((".cmd", ".bat"))


class Term:
    """A program in a pseudo-terminal of its own, so it runs as it does for a person (Claude's -p mode lacks some tools,
    e.g. Artifact). Windows: a ConPTY (pywinpty: Deck's server runs with it, and the bridge with the server's Python);
    elsewhere the pty module. Not the tmux pane itself: under MSYS2's tmux a native program sees pipes, not a terminal."""
    ROWS, COLS = 40, 120

    def __init__(self, argv: list[str], cwd: str, env: dict):
        self._closed = False
        if WINDOWS:
            from winpty import PtyProcess
            self.p = PtyProcess.spawn(argv, cwd=cwd, env=env, dimensions=(self.ROWS, self.COLS))
            self.pid = self.p.pid
        else:
            import fcntl
            import pty
            import struct
            import termios
            self.fd, slave_fd = pty.openpty()
            try:
                self.proc = subprocess.Popen(
                    argv,
                    cwd=cwd,
                    env=env,
                    stdin=slave_fd,
                    stdout=slave_fd,
                    stderr=slave_fd,
                    start_new_session=True,
                    close_fds=True,
                )
            except Exception:
                os.close(slave_fd)
                os.close(self.fd)
                raise
            os.close(slave_fd)
            self.pid = self.proc.pid
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", self.ROWS, self.COLS, 0, 0))

    def read(self) -> str:
        """Output so far ("" at the end)."""
        try:
            if WINDOWS:
                while True:
                    data = self.p.read(65536)
                    if data:
                        return data
                    if not self.p.isalive():
                        return ""
                    time.sleep(0.05)
            return os.read(self.fd, 65536).decode("utf-8", errors="replace")
        except (EOFError, OSError):
            return ""

    def write(self, s: str) -> None:
        if WINDOWS:
            self.p.write(s)
        else:
            view = memoryview(s.encode("utf-8"))
            while view:
                n = os.write(self.fd, view)
                view = view[n:]

    def wait(self) -> int:
        if WINDOWS:
            while self.p.isalive():
                time.sleep(0.2)
            return self.p.exitstatus or 0
        return self.proc.wait()

    def kill(self) -> None:
        if WINDOWS:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.pid)], capture_output=True, **util.SUBPROCESS_KW)
        else:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except OSError:
                try:
                    self.proc.terminate()
                except OSError:
                    pass
            if not self._closed:
                self._closed = True
                try:
                    os.close(self.fd)
                except OSError:
                    pass


# Set by a Claude session for its own children: inherited, they make a new Claude a "child" (no transcript, no
# session of its own). A chat started from inside a Claude session must not pass them on.
CLAUDE_SESSION_VARS = ("CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_ENTRYPOINT",
                       "CLAUDE_PID", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN",
                       "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_EFFORT", "CLAUDE_CODE_EXECPATH")


ANSI = re.compile(r"\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][0-9A-Z]|\x1b.")


class Screen:
    """Just enough of a terminal to read a dialog back: Claude's Ink UI (user interface) draws by moving the cursor,
    and redraws only what changed, so the text alone loses which column a row starts at and skips letters already
    there. Cursor moves, erases and printable characters; everything else is ignored."""
    CSI = re.compile(r"\x1b\[([0-9;?<>=]*)[ -/]*([@-~])")
    WHOLE = re.compile(r"\x1b(?:\[[0-9;?<>=]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[()][0-9A-Z]|[^\[\]()])")

    def __init__(self, rows: int, cols: int):
        self.rows, self.cols = rows, cols
        self.grid = [[" "] * cols for _ in range(rows)]
        self.r = self.c = 0
        self.rest = ""  # an escape sequence cut off at the end of a read: it ends in the next

    def feed(self, data: str) -> None:
        data, self.rest = self.rest + data, ""
        if (cut := data.rfind("\x1b")) >= 0 and len(data) - cut < 64 and not self.WHOLE.match(data, cut):
            data, self.rest = data[:cut], data[cut:]
        pos = 0
        for m in ANSI.finditer(data):
            self.text(data[pos:m.start()])
            pos = m.end()
            if (c := self.CSI.fullmatch(m[0])) and not c[1].startswith(("?", "<", ">", "=")):
                self.csi([int(x) if x.isdigit() else 0 for x in c[1].split(";")], c[2])
        self.text(data[pos:])

    def text(self, s: str) -> None:
        for ch in s:
            if ch == "\r":
                self.c = 0
            elif ch == "\n":
                self.down()
            elif ch == "\b":
                self.c = max(0, self.c - 1)
            elif ch >= " ":
                if self.c >= self.cols:
                    self.c = 0
                    self.down()
                self.grid[self.r][self.c] = ch
                self.c += 1

    def down(self) -> None:
        if self.r == self.rows - 1:
            self.grid = self.grid[1:] + [[" "] * self.cols]
        else:
            self.r += 1

    def csi(self, ps: list, f: str) -> None:
        n = max(1, ps[0])
        if f in "AF":
            self.r = max(0, self.r - n)
        elif f in "BE":
            self.r = min(self.rows - 1, self.r + n)
        elif f == "C":
            self.c = min(self.cols - 1, self.c + n)
        elif f == "D":
            self.c = max(0, self.c - n)
        if f in "EF":
            self.c = 0
        elif f in "G`":
            self.c = min(self.cols - 1, n - 1)
        elif f == "d":
            self.r = min(self.rows - 1, n - 1)
        elif f in "Hf":
            self.r = min(self.rows - 1, n - 1)
            self.c = min(self.cols - 1, max(1, ps[1] if len(ps) > 1 else 1) - 1)
        elif f == "K":
            a, b = {0: (self.c, self.cols), 1: (0, self.c + 1)}.get(ps[0], (0, self.cols))
            self.grid[self.r][a:b] = [" "] * (b - a)
        elif f == "J":
            rows = {0: range(self.r + 1, self.rows), 1: range(self.r)}.get(ps[0], range(self.rows))
            for r in rows:
                self.grid[r] = [" "] * self.cols
            if ps[0] in (0, 1):
                self.csi([ps[0]], "K")

    def lines(self) -> list[str]:
        return ["".join(r).rstrip() for r in self.grid]


RULE = re.compile(r"\s*[─━]{8,}\s*")
# Claude's prompt mark: ❯, or > where it draws ASCII (on Windows with no TERM, as Deck's detached bridges start it).
# Matching ❯ alone never saw the box there, so every new chat's first line waited the whole READY_WAIT (2026-11-11)
PROMPT = ("❯", ">")


def input_box(lines: list[str]) -> bool:
    """Claude's input box is on the screen: a row starting ❯ (or >) right under a rule (a choice dialog's ❯ rows are
    indented, so they are not)."""
    return any(line.startswith(PROMPT) and RULE.fullmatch(lines[i - 1]) for i, line in enumerate(lines) if i)


def screen_dialog(lines: list[str]):
    """The choice dialog at the bottom of Claude's screen (rows of options, one marked ❯, above "Enter to confirm"):
    (its text above the options, [option labels], index of the marked one), or None while none shows."""
    end = next((i for i in range(len(lines) - 1, -1, -1) if "Enter to confirm" in lines[i]), None)
    mark = next((i for i in range(end - 1, -1, -1) if lines[i].lstrip().startswith("❯")), None) if end else None
    if mark is None:
        return None
    col = lines[mark].index("❯") + 2  # each option's label starts in this column; the marker sits two to its left
    indent = lambda s: len(s) - len(s.lstrip())
    is_opt = lambda i: i == mark or (lines[i].strip() and indent(lines[i]) == col)
    top = mark
    while top > 0 and is_opt(top - 1):
        top -= 1
    bot = mark
    while bot + 1 < end and is_opt(bot + 1):
        bot += 1
    labels = [re.sub(r"^\d+\.\s+", "", lines[i].replace("❯", "", 1).strip()) for i in range(top, bot + 1)]
    head = []
    for line in reversed(lines[:top]):  # up to the dialog's top rule
        if re.fullmatch(r"\s*[─━]{8,}\s*", line):
            break
        head.insert(0, " ".join(line.split()))
    return "\n".join(h for h in head if h), labels, mark - top


class Claude(Adapter):
    """Claude as a person runs it (in a Term), so it has every tool. Its transcript
    (~/.claude/projects/<folder>/<session id>.jsonl) becomes the chat; hooks given with --settings (`chat_bridge.py
    hook` appends their input to <session>.hooks.jsonl) tell the bridge the session and when each turn starts and ends;
    the page's messages are typed into its terminal. Nothing streams: text shows a block at a time."""
    MODEL_IN_PROTOCOL = True
    YOLO = "--dangerously-skip-permissions"
    HOOKS = ("SessionStart", "UserPromptSubmit", "Stop", "StopFailure", "Notification", "PreToolUse")
    STOP_WAIT = 10.0  # seconds after the Stop hook to wait for the turn's turn_duration record
    EFFORTS = ("low", "medium", "high", "xhigh", "max")
    MODES = (
        ("Ask before tools", "default"),
        ("Accept edits", "acceptEdits"),
        ("Auto", "auto"),
        ("Plan", "plan"),
        ("Don't ask", "dontAsk"),
        ("Skip permissions (YOLO)", "bypassPermissions"),
    )
    VALID_MODES = {v for _, v in MODES}
    MODE_ALIASES = {
        "ask": "default",
        "manual": "default",
        "accept-edits": "acceptEdits",
        "acceptedits": "acceptEdits",
        "edits": "acceptEdits",
        "dont-ask": "dontAsk",
        "dontask": "dontAsk",
        "yolo": "bypassPermissions",
        "bypass": "bypassPermissions",
        "bypasspermissions": "bypassPermissions",
    }
    _state_lock = threading.RLock()
    _cache_lock = threading.Lock()
    _settings_cache: dict = {"key": None, "data": {}}

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str):
        super().__init__(b, args, resume, cwd)
        session = b.out_path.name.removesuffix(".jsonl")
        self.hooks_path = b.out_path.with_name(f"{session}.hooks.jsonl")
        self.hooks_pos = self.hooks_path.stat().st_size if self.hooks_path.exists() else 0  # this start's hooks only
        self.path, self.pos = None, 0  # the transcript followed, and how far it has been read
        self.blocks, self.open_q, self.asks = {}, {}, {}  # message id -> blocks; open AskUserQuestion ids; asks shown
        self.qstep = {}  # open AskUserQuestion id -> the question its dialog is on (one card each, in turn)
        self.model, self.mode, self.screen, self.trust_asked = "", "", "", False
        self.grid = Screen(Term.ROWS, Term.COLS)  # the terminal as drawn: a choice dialog's options (dialog_ask)
        self.grid_lock = threading.Lock()
        self._state_lock = threading.RLock()
        self.dialog = None  # the open card for a choice dialog read off the screen: (ask id, its labels)
        self.goal = ""  # the /goal in force: set_goal
        self.usage = []  # the bar's context, cost and limit chips, from its status line (statusline_main)
        self.quiet = time.time()  # when it last went idle: transcript records older than this don't start a turn
        self.retry_tail, self.retry_reported = "", False
        self.prompt_lines, self.cancelled_at = 1, None
        self.stopping = None  # when the Stop hook came, while its turn_duration record is awaited: see hook()
        self.ready = False  # its input box hasn't shown yet (wait_ready)
        self.restarting = False
        pr = b.prefs
        if "yolo" in pr:
            self.yolo = bool(pr["yolo"])
        saved_mode = pr.get("mode") if pr.get("mode") in self.VALID_MODES else ""
        if saved_mode:
            self.yolo = saved_mode == "bypassPermissions"
        if "--effort" in self.args:  # Deck's Settings default: this session's own /effort pick wins over it
            i = self.args.index("--effort")
            default, self.args[i:i + 2] = self.args[i + 1:i + 2] or [""], []
        else:
            default = [""]
        self.effort = pr.get("effort") or default[0]
        # The hook and status line need only the stdlib: run them on the base Python. The server's own may be a
        # temporary environment (the PC app's uv run) that a server restart deletes, and with it every running
        # chat's hooks: Stop never arrived and the tab said Working forever
        py = getattr(sys, "_base_executable", "") or sys.executable
        hook_cmd = (f"{shlex.quote(Path(py).as_posix())} {shlex.quote(util.SCRIPT.as_posix())} hook "
                    f"{shlex.quote(b.out_path.parent.as_posix())} {shlex.quote(session)}")
        status_cmd = (f"{shlex.quote(Path(py).as_posix())} {shlex.quote(util.SCRIPT.as_posix())} statusline "
                      f"{shlex.quote(b.out_path.parent.as_posix())} {shlex.quote(session)}")
        hooks = {e: [{**({"matcher": "AskUserQuestion"} if e == "PreToolUse" else {}),
                      "hooks": [{"type": "command", "command": hook_cmd}]}] for e in self.HOOKS}
        line = {"type": "command", "command": status_cmd}
        self._hooks_settings = json.dumps({"hooks": hooks, "statusLine": line})
        self._bin_name = getattr(b, "custom_bin", "") or "claude"
        self.argv = self._build_argv()

    def _build_argv(self, resume_id: str = "") -> list[str]:
        pr = self.b.prefs
        own = resume_id or (self.b.prev_resume if self.resume else "")
        if own and not (self.projects() / f"{own}.jsonl").exists():  # nothing was said in it, or it's gone: a new one
            own, self.resume = "", False
        conv = ["--resume", own] if own else ["--continue"] if self.resume else []
        model = pr.get("model") or self.default_model
        saved_mode = pr.get("mode") if pr.get("mode") in self.VALID_MODES else ""
        mode = saved_mode or ("bypassPermissions" if self.yolo else "default")
        # Always pass an explicit --permission-mode when not bypassing so a host's ~/.claude/settings.json
        # defaultMode (e.g. bypassPermissions) cannot silently bypass Deck's non-YOLO sessions.
        perm = [self.YOLO] if mode == "bypassPermissions" else ["--permission-mode", mode]
        return [*util.resolve(self._bin_name), "--settings", self._hooks_settings, *conv,
                *perm, *self.args,
                *(["--model", model] if model else []),
                *(["--effort", self.effort] if self.effort else [])]

    # ---- its terminal ----
    def write(self, s: str) -> None:
        with self.wlock:
            self.p.write(s)

    READY_WAIT = 90.0  # seconds typing waits at most for Claude's input box at start (slowest seen: 36 s)
    PENDING_WAIT = 20.0  # seconds a /model or /effort may take to answer before the next line goes anyway
    # Typing waits for these (wait_ready); __init__ sets them for a start: its input box has shown; it is still reading
    # its terminal; the time a /model or /effort typed must have answered by
    ready, reading, pending_until = True, True, 0.0
    saved_defaults = None  # ~/.claude/settings.json's defaults before this session's /model or /effort

    def wait_ready(self) -> None:
        """Hold typing until Claude can take it. At start, until its input box first shows (pump sets `ready`): before
        that Claude keeps the keys it gets, each Enter a newline, and takes them all as one input, so on a slow start
        "/model opus", "/effort medium" and a message typed meanwhile reached it as one /model whose argument was all
        three, which the proxy refused (user 2026-11-11: "cloud not working with claude"). Only at start: later a
        dialog may cover the box, and a typed answer must not wait for it. Then, after a /model or /effort, until its
        reply (local_reply): keys typed while it still runs are lost ("/effort low" arrived as "rt low")."""
        stop = getattr(self.b, "stop_asked", lambda: False)
        end = time.monotonic() + self.READY_WAIT
        while not self.ready and self.reading and time.monotonic() < end and not stop():
            time.sleep(0.1)
        self.ready = True  # once: after the wait, whatever ended it, the next line goes straight in
        while self.reading and time.monotonic() < self.pending_until and not stop():
            time.sleep(0.1)
        self.pending_until = 0.0

    def type(self, text: str) -> None:
        """Pasted (bracketed: newlines stay in the message), then Enter on its own. A slash command is typed a key at a
        time: pasted, or sent in one burst (which Claude also takes for a paste), it would be a message. Each waits for
        Claude's input box (wait_ready)."""
        self.wait_ready()
        if self.cancelled_at is not None:
            # A cancelled retry restores its prompt into Claude's composer. The next Deck message replaces it.
            time.sleep(max(0, 0.3 - (time.monotonic() - self.cancelled_at)))
            for _ in range(2 * self.prompt_lines + 2):
                self.write("\x15")
                time.sleep(0.02)
            self.cancelled_at = None
        self.prompt_lines = text.count("\n") + 1
        if re.match(r"/(model|effort) \S", text) and self.saved_defaults is None:  # what restore_defaults puts back
            s = self.settings()
            self.saved_defaults = {k: s[k] for k in self.DEFAULT_KEYS if k in s}
        if re.match(r"/[\w:-]+( [^\n]*)?$", text):
            for ch in text:
                self.write(ch)
                time.sleep(0.03)
        else:
            self.write("\x1b[200~" + text + "\x1b[201~")
        time.sleep(0.3)
        self.write("\r")
        if re.match(r"/(model|effort) \S", text):  # the next line waits for its reply (wait_ready)
            self.pending_until = time.monotonic() + self.PENDING_WAIT

    def pump(self) -> None:
        """Its output: drained (it blocks when nobody reads), ConPTY's start-up query answered, the screen kept to see
        when its input box first shows (wait_ready) and to spot the folder trust question (asked before anything
        reaches the transcript), which it accepts."""
        asked = WINDOWS
        while data := self.p.read():
            if asked and "\x1b[c" in data:
                asked = False
                self.write("\x1b[?1;2c")
            self.screen = (self.screen + ANSI.sub(" ", data))[-3000:]  # words are placed by cursor moves, not spaces
            with self.grid_lock:
                self.grid.feed(data)
                if not self.ready and input_box(self.grid.lines()):
                    self.ready = True
            self.retry_notice(data)
            if not self.trust_asked and re.search(r"trust\s+this\s+folder", self.screen):
                self.trust_asked = True  # the user starts these sessions in their own folders: trust, don't ask
                time.sleep(0.3)
                self.write("\x1b[B\r")
                self.b.note(f"Trusted this folder: {self.cwd}")
        self.reading = False  # it exited: nothing is waited for (wait_ready)

    def retry_notice(self, data: str) -> None:
        """Retries before a reply appear only in the terminal, never in Claude's transcript or hooks."""
        if not self.busy or self.retry_reported:
            return
        self.retry_tail = (self.retry_tail + data)[-1500:]
        text = ANSI.sub(" ", self.retry_tail)
        m = re.search(r"API error\s*·\s*Retrying in\s+\S+\s*·\s*attempt\s+\d+/\d+(?!\d)", text, re.I)
        if m:
            self.retry_reported = True
            self.b.note("Claude: " + " ".join(m[0].split()) + ". Stop cancels the retry.", err=True)

    # ---- its queue (messages typed while it works) ----
    NATIVE_QUEUE = True
    QUEUE_KEYS = ["sendnow", "edit"]

    def send_now(self) -> None:
        """Its send-now key (Ctrl+X Ctrl+S): the queued messages reach it now; a running command goes to the background."""
        self.write("\x18")
        time.sleep(0.2)
        self.write("\x13")

    def asking(self) -> bool:
        with self._state_lock:
            return bool(self.open_q) or any(k.startswith(("perm-", "dlg-")) for k in self.asks)

    def take_back(self) -> None:
        """Up pulls every queued message into its input; Ctrl+U, twice a line, empties it (Ctrl+L doesn't). Already taken
        in, Up brings back the last prompt instead, which is emptied the same way."""
        with self.b.lock:
            waiting, self.b.waiting = self.b.waiting, []
        if not waiting:
            return
        self.write("\x1b[A")
        time.sleep(0.6)
        for _ in range(2 * sum(t.count("\n") + 1 for _, t in waiting) + 2):
            self.write("\x15")
            time.sleep(0.02)
        for qid, _ in waiting:
            self.b.emit(Unqueued(qid))

    # ---- the page's commands ----
    def command(self, c: Command) -> None:
        match c:
            case Say(text=text) if text.strip() and (aid := self.open_ask()):
                # typed while a question is open: its "Type something" answer
                with self._state_lock:
                    multi = bool((self.asks.get(aid) or {}).get("multi"))
                if multi:
                    self.b.note("Pick the options above and Submit, or Skip")
                else:
                    self.answer_q(aid, {"other": text})
            case Say(text=text) if text.strip():
                self.type(text)
                self.working(True)
            case Abort():
                self.write("\x1b")
                self.cancelled_at = time.monotonic()
                # Escape also cancels a rate-limit retry before any assistant reply. Claude writes no interruption
                # record or Stop hook in that case, so acknowledge the user's cancellation here.
                self.working(False)
            case Answer(id=aid, value=val):
                with self._state_lock:
                    entry = self.asks.get(aid)
                    if isinstance(entry, dict) and "q" in entry:
                        self.answer_q(str(aid), val)
                        return
                    ask = self.asks.pop(aid, None) if aid in self.asks else None
                if ask is not None:
                    self.b.answered(aid)
                    keys = ask.get(val)
                    keys = keys if isinstance(keys, list) else [keys] if keys else []
                    self.keys(keys)
                    self.working(True)
            case _:
                pass

    def switch(self, resume_id: str) -> None:
        self.type(f"/resume {resume_id}" if resume_id else "/clear")

    def slash_model(self, arg: str) -> None:
        """This session's model. Claude Code saves a /model pick as its default for new sessions (~/.claude/settings.json);
        Deck's default is Settings → General → New sessions → Default model, so the host's own is put back once Claude
        reports the save (restore_defaults)."""
        if arg:
            self.b.pref(model=arg)
            self.type(f"/model {arg}")
        else:
            self.pick("Which model?", [(m, m) for m in ("default", "fable", "opus", "sonnet", "haiku")], self.slash_model)

    # What a /model or /effort saves in ~/.claude/settings.json: the model, and the effort (2.1.322: per model, under
    # modelSettings; before, effortLevel)
    DEFAULT_KEYS = ("model", "effortLevel", "modelSettings")

    def restore_defaults(self) -> None:
        """Undo Claude's "saved as your default for new sessions": the settings file's model and effort as they were
        before this session's /model or /effort (type() keeps them just before it types one). The running session
        keeps its pick: Claude reads the file only as it starts."""
        prev = getattr(self, "saved_defaults", None)
        if prev is None:
            return
        self.saved_defaults = None
        path = Path.home() / ".claude" / "settings.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or all(data.get(k) == prev.get(k) for k in self.DEFAULT_KEYS):
            return
        for k in self.DEFAULT_KEYS:
            if k in prev:
                data[k] = prev[k]
            else:
                data.pop(k, None)
        tmp = path.with_suffix(f".{os.getpid()}.deck-tmp")
        try:
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            tmp.replace(path)
        except OSError:
            return
        finally:
            tmp.unlink(missing_ok=True)

    def slash_effort(self, arg: str) -> None:
        if not arg:
            self.pick("Effort?", [(x, x) for x in self.EFFORTS], self.slash_effort)
        elif arg not in self.EFFORTS:
            self.b.note(f"Effort is one of {', '.join(self.EFFORTS)}", err=True)
        else:
            self.effort = arg
            self.b.pref(effort=arg)
            self.type(f"/effort {arg}")
            self.redraw()

    def slash_mode(self, arg: str) -> None:
        raw = arg.strip()
        norm = raw if raw in self.VALID_MODES else self.MODE_ALIASES.get(raw.lower(), "")
        if not norm:
            return self.pick("Permission mode", list(self.MODES), self.slash_mode)
        self.mode = norm
        self.yolo = norm == "bypassPermissions"
        self.b.pref(mode=norm, yolo=self.yolo)
        self.redraw(mode=norm)
        self.b.note(f"Mode: {norm}")
        self.restart()

    def restart(self) -> None:
        self.restarting = True
        self.kill()

    def keys(self, keys: list[str]) -> None:
        for i, k in enumerate(keys):
            time.sleep(0.3 if i else 0)  # one key at a time: a burst is a paste
            self.write(k)

    # ---- what Claude does ----
    def working(self, on: bool) -> None:
        self.stopping = None
        if on and not self.busy:
            self.retry_tail, self.retry_reported = "", False
        if not on:
            self.quiet = time.time()
        if on == self.busy:
            # Keep bridge state in sync when a question card set needs_you (busy stayed True) or state drifted.
            want = "working" if on else "your_turn"
            cur = self.b.status.get("state")
            if cur != want and (on or cur == "working"):
                self.b.state(want)
            return
        super().working(on)

    def fresh(self, ev: dict) -> bool:
        """A record written since it last went idle (not a replayed or already-ended turn's)."""
        try:
            return datetime.fromisoformat(ev["timestamp"].replace("Z", "+00:00")).timestamp() > self.quiet
        except (KeyError, AttributeError, ValueError):
            return False

    def hook(self, h: dict) -> None:
        e = h.get("hook_event_name")
        if e == "SessionStart" and h.get("transcript_path") and Path(h["transcript_path"]) != self.path:
            is_switch = self.path is not None
            if is_switch:  # /clear, /resume: another conversation
                self.b.emit(Clear())
                self.working(False)
            with self._state_lock:
                self.path, self.pos, self.blocks, self.open_q, self.qstep = (
                    Path(h["transcript_path"]),
                    0,
                    {},
                    {},
                    {},
                )
            self.quiet = time.time()  # its earlier records are history
            self.b.save(resume=h.get("session_id") or "", preview="", **({"name": ""} if is_switch else {}))
        elif e == "DeckStatus":
            self.usage = h.get("parts") or []
            self.redraw()
        elif e == "UserPromptSubmit":
            self.working(True)
        elif e == "StopFailure":  # the turn ended on an API error
            self.read_transcript()
            self.b.note(str(h.get("error_details") or h.get("error")
                            or "The model request failed. Try again or choose another model."), err=True)
            self.working(False)
        elif e == "Stop":
            # Claude Code 2.1.318 can write the reply to the transcript seconds after Stop runs (a busy machine): ended
            # here, "your turn" came before the reply. The turn ends on its turn_duration record (written after Stop),
            # or STOP_WAIT seconds after Stop if none comes
            self.read_transcript()
            if (self.busy or self.b.status.get("state") == "working") and self.stopping is None:
                self.stopping = time.monotonic()
        elif e == "PreToolUse" and h.get("tool_name") == "AskUserQuestion" and h.get("tool_use_id"):
            # Hooks are read before the transcript. Show its preceding explanation before the question card;
            # the tool call itself may not reach the transcript until the question is answered.
            self.read_transcript()
            with self._state_lock:
                self.open_q[h["tool_use_id"]] = h.get("tool_input") or {}
                self.ask_open()
        elif e == "Notification" and h.get("notification_type") == "idle_prompt":
            self.read_transcript()
            self.working(False)
        elif e == "Notification" and h.get("notification_type") == "permission_prompt":
            with self._state_lock:
                has_open_q = bool(self.open_q)
            if has_open_q:
                return
            if self.TOOL_PROMPT.match(str(h.get("message", ""))):
                aid = f"perm-{time.monotonic_ns()}"
                with self._state_lock:
                    self.asks[aid] = {"Allow": "1", "Deny": "\x1b"}
                self.b.ask(aid, str(h["message"]), ["Allow", "Deny"])
            else:  # "Session paused" and other dialogs whose choices are not Allow or Deny
                self.dialog_ask(str(h.get("message") or "Claude needs your input"))

    # A tool approval's notification; any other permission_prompt is a dialog of its own choices. Claude Code 2.1.317
    # sends "Session paused" for two: a refused message (retry on the fallback model, or edit the prompt) and a model
    # that needs usage credits (continue on credits, or switch models)
    TOOL_PROMPT = re.compile(r"Claude needs your permission\b|.* needs your (permission|approval) to use ")
    DOWN, UP = "\x1b[B", "\x1b[A"

    def dialog_ask(self, why: str, wait: float = 3.0) -> None:
        """The dialog on Claude's screen as a card: its own options, each pressing the arrow keys to it, then Enter. One
        it cannot read (still drawing after `wait` seconds, or laid out another way) is a note to answer in the terminal."""
        end = time.monotonic() + wait
        while True:
            with self.grid_lock:
                d = screen_dialog(self.grid.lines())
            if d is not None or time.monotonic() >= end:
                break
            time.sleep(0.2)
        if d is None:
            self.b.note(f"Claude: {why}. Its question shows only in the terminal: answer it there.", err=True)
            self.b.state("needs_you", why)
            return
        text, labels, at = d
        aid = f"dlg-{time.monotonic_ns()}"
        with self._state_lock:
            self.asks[aid] = {x: [self.DOWN if i > at else self.UP] * abs(i - at) + ["\r"] for i, x in enumerate(labels)}
            self.dialog = (aid, labels)
        self.b.ask(aid, f"**{why}**\n\n{text}" if text else why, labels)

    def dialog_gone(self) -> None:
        """Its card goes grey once the dialog leaves the screen (answered in the terminal, or by its card)."""
        with self._state_lock:
            dlg = self.dialog
        if not dlg:
            return
        with self.grid_lock:
            d = screen_dialog(self.grid.lines())
        with self._state_lock:
            if not self.dialog:
                return
            if d is not None and d[1] == self.dialog[1]:
                self.dialog = self.dialog[:2]
            elif len(self.dialog) == 2:
                self.dialog = (*self.dialog, time.monotonic())  # gone for a full second, not one frame of a redraw
            elif time.monotonic() - self.dialog[2] > 1:
                aid, self.dialog = self.dialog[0], None
                popped = self.asks.pop(aid, None) is not None
                if popped:
                    self.b.answered(aid)
        if not self.asking() and self.b.status.get("state") == "needs_you":
            self.b.state("working" if self.busy else "your_turn")

    def record(self, ev: dict) -> None:
        """One transcript record."""
        t = ev.get("type")
        if ev.get("isSidechain"):
            return  # subagents' own steps: their result shows as the Task tool's output
        if ev.get("isMeta") or ev.get("isCompactSummary"):  # injected for the agent, not typed: debug mode only
            content = (ev.get("message") or {}).get("content")
            texts = [content] if isinstance(content, str) else [c.get("text", "") for c in content or []
                                                                 if c.get("type") == "text"]
            for x in texts:
                self.b.hidden("compaction summary" if ev.get("isCompactSummary") else "added for the agent", x)
                if (g := GOAL_SET.search(x)) and not ev.get("isCompactSummary"):  # /goal: shown as typed (no longer
                    self.b.user(f"/goal {g[1]}")  # "Sending…"), and the bar's Goal chip till it is met or cleared
                    self.set_goal(g[1])
            return
        if t == "assistant":
            msg = ev.get("message") or {}
            if ev.get("isApiErrorMessage"):
                self.b.note(util.text_of(msg.get("content")) or str(ev.get("error") or "The model request failed"), err=True)
                if (self.busy or self.b.status.get("state") == "working") and self.fresh(ev):
                    self.working(False)
                return
            if msg.get("model") and not msg["model"].startswith("<"):
                self.model = msg["model"]
            if not self.busy and self.fresh(ev) and msg.get("stop_reason") != "end_turn":
                self.working(True)
            new = claude_blocks(msg.get("content"))
            mid = msg.get("id")
            if mid not in self.blocks and len(self.blocks) >= 500:
                self.blocks.pop(next(iter(self.blocks)))
            self.blocks.setdefault(mid, []).extend(new)
            self.b.msg(mid, self.blocks[mid])
            with self._state_lock:
                for x in new:
                    if x["kind"] == "tool" and x["name"] == "AskUserQuestion":
                        self.open_q[x["id"]] = x["args"]
        elif t == "user":
            content = (ev.get("message") or {}).get("content")
            for c in content if isinstance(content, list) else []:
                if c.get("type") == "tool_result":
                    tid = c.get("tool_use_id")
                    self.b.tool_end(tid, util.text_of(c.get("content")), c.get("is_error"))
                    answered_in_term = False
                    with self._state_lock:
                        self.open_q.pop(tid, None)
                        self.qstep.pop(tid, None)
                        for aid in [a for a, x in self.asks.items() if isinstance(x, dict) and x.get("q") == tid]:
                            del self.asks[aid]  # answered in the terminal, not with its buttons
                            self.b.answered(aid)
                            answered_in_term = True
                    if answered_in_term and not self.asking():
                        self.b.state("working" if self.busy else "your_turn")
            texts = [content] if isinstance(content, str) else [c.get("text", "") for c in content or []
                                                                 if c.get("type") == "text"]
            for x in map(unpaste, texts):  # wrappers (system reminders, slash commands, hook output) the chat leaves out
                if x.strip().startswith("<local-command-"):  # Claude Code 2.1.322 writes a slash command's reply here
                    self.local_reply(x.strip(), fresh=self.fresh(ev))
                elif x.strip().startswith("<"):
                    self.b.hidden("added for the agent", x)
            for text in self.typed(ev):
                self.b.user(text)
                if text.startswith("[Request interrupted by user") and self.fresh(ev):  # Esc: no Stop hook follows
                    self.working(False)
        elif t == "attachment" and (ev.get("attachment") or {}).get("type") == "goal_status":
            a = ev["attachment"]
            self.set_goal("" if a.get("met") else str(a.get("condition") or ""))
            if a.get("met"):
                self.b.note("Goal met")
        elif t == "attachment" and (ev.get("attachment") or {}).get("type") not in (None, "queued_command"):
            a = ev["attachment"]  # hook output, files and reminders Claude Code attached to the turn
            self.b.hidden(f"attachment: {a.get('type')}", {k: v for k, v in a.items() if k != "type"})
        elif t == "attachment" and (ev.get("attachment") or {}).get("type") == "queued_command":
            # typed while it worked (Send now): Claude takes it in mid-turn as an attachment, not a "user" record. A long
            # one (an agent's handoff) comes wrapped in <pasted_content>: unwrapped, or it stayed "Sending…" on the page
            text = unpaste(str(util.text_of(ev["attachment"].get("prompt")) or "")).strip()
            if text and not text.startswith("<"):
                self.b.user(text)
        elif t == "system" and ev.get("subtype") == "local_command":  # before 2.1.322, a slash command's reply
            self.local_reply(str(ev.get("content", "")), fresh=self.fresh(ev))
        elif t == "system" and ev.get("subtype") == "turn_duration":
            if (self.busy or self.b.status.get("state") == "working") and (self.stopping is not None or self.fresh(ev)):
                self.working(False)
        elif t == "system" and ev.get("subtype") == "compact_boundary":
            self.b.note("Conversation compacted")
        elif t == "permission-mode" and ev.get("permissionMode"):
            self.mode = ev["permissionMode"]
            if self.fresh(ev) and self.mode in self.VALID_MODES and hasattr(self.b, "pref"):
                self.yolo = self.mode == "bypassPermissions"
                self.b.pref(mode=self.mode, yolo=self.yolo)
        elif t in ("custom-title", "ai-title"):
            self.b.name(ev.get("customTitle") or ev.get("aiTitle") or "")

    def local_reply(self, content: str, fresh: bool = False) -> None:
        """A slash command's reply, "<local-command-stdout>Set model to …</local-command-stdout>", as a note. /model and
        /effort say "saved as your default for new sessions": for a Deck chat it is this session's pick only, so the host's
        defaults go back (restore_defaults); either reply also lets the next line be typed (wait_ready)."""
        m = re.match(r"<local-command-(stdout|stderr)>(.*)</local-command-\1>$", content, re.S)
        if not (m and m.group(2).strip()):
            return
        reply = m.group(2).strip()
        if reply.startswith(("Goal cleared", "No goal set")):
            self.set_goal("")
        self.pending_until = 0.0  # the command ran (or failed): the next line can go
        if "saved as your default" in reply:
            self.restore_defaults()
            reply = reply.replace(" and saved as your default for new sessions", " for this session")
            reply = reply.replace(" (saved as your default for new sessions)", " (this session)")
        self.b.note(reply, err=m.group(1) == "stderr")
        if fresh and (self.busy or self.b.status.get("state") == "working"):
            self.working(False)

    def ask_open(self) -> None:
        """AskUserQuestion: a card per question, in turn, as its dialog goes from one to the next."""
        with self._state_lock:
            for qid in list(self.open_q):
                if qid not in self.qstep:
                    self.qstep[qid] = 0
                    self.ask_step(qid)

    @staticmethod
    def q_labels(q: dict) -> list:
        return [str(o.get("label", "")) for o in q.get("options") or []]

    def ask_step(self, qid: str) -> None:
        with self._state_lock:
            qs, i = self.open_q[qid].get("questions") or [{}], self.qstep[qid]
            q, aid = qs[i], f"{qid}#{i}"
            multi = bool(q.get("multiSelect"))
            self.asks[aid] = {"q": qid, "multi": multi}
        title = str(q.get("question", "")) + (f" ({i + 1} of {len(qs)})" if len(qs) > 1 else "")
        # typing into a multi-select's own "Type something" row doesn't take (tried), so it gets no box; a question with
        # previews has no such row, so its typed answer goes by "Chat about this" (answer_q)
        self.b.ask(aid, title, self.q_labels(q), multi=multi, other=not multi, skip=True)

    @staticmethod
    def has_previews(q: dict) -> bool:
        """Options with previews: Claude's dialog shows them side by side, where a number only moves the cursor (Enter
        picks), and there is no "Type something" row."""
        return not q.get("multiSelect") and any(o.get("preview") for o in q.get("options") or [] if isinstance(o, dict))

    def open_ask(self):
        """The card of the question its dialog is on, if one is open."""
        with self._state_lock:
            return next((a for a, x in self.asks.items() if isinstance(x, dict) and x.get("q") in self.open_q), None)

    def answer_q(self, aid: str, v) -> None:
        """One question's answer, as keys into Claude's dialog: an option's number (a single choice moves on by
        itself); a multi-select's numbers, then → to leave it; "Type something" (the number after the options), the
        text pasted, Enter. None: Esc, which declines the whole call. Several questions, or a multi-select, end on a
        review screen whose 1 submits."""
        with self._state_lock:
            qid = self.asks.pop(aid)["q"]
            self.b.answered(aid, value=v)
            if qid not in self.open_q:
                return
            qs, i = self.open_q[qid].get("questions") or [{}], self.qstep[qid]
            q, labels = qs[i], self.q_labels(qs[i])
            if v is None:
                self.open_q.pop(qid, None)
                self.qstep[qid] = len(qs)
                self.write("\x1b")
                need_restore = not (bool(self.open_q) or any(k.startswith(("perm-", "dlg-")) for k in self.asks))
            else:
                need_restore = False
        if v is None:
            if need_restore:
                self.b.state("working" if self.busy else "your_turn")
            return
        preview = self.has_previews(q)
        if isinstance(v, dict) and str(v.get("other", "")).strip() and preview:
            # no "Type something" row: "Chat about this" (below the options) ends the dialog with the picks so far,
            # then the text goes as a message
            with self._state_lock:
                if qid in self.open_q:
                    self.qstep[qid] = len(qs)
            nav = [str(len(labels)), "\x1b[B", "\r"] if len(labels) <= 9 else [self.DOWN] * len(labels) + ["\r"]
            self.keys(nav)
            time.sleep(1)
            self.type(str(v["other"]).strip())
            self.working(True)
            return
        if isinstance(v, dict) and str(v.get("other", "")).strip():
            pos = len(labels) + 1
            paste = "\x1b[200~" + str(v["other"]).strip() + "\x1b[201~"
            keys = ([str(pos)] if pos <= 9 else [self.DOWN] * (pos - 1)) + [paste, "\r"]
        elif v in labels and preview:
            pos = labels.index(v) + 1
            keys = ([str(pos)] if pos <= 9 else [self.DOWN] * (pos - 1)) + ["\r"]
        elif isinstance(v, list) and q.get("multiSelect"):
            keys = []
            for x in v:
                if x in labels:
                    pos = labels.index(x) + 1
                    if pos <= 9:
                        keys.append(str(pos))
                    else:
                        keys.extend([self.DOWN] * (pos - 1) + [" "] + [self.UP] * (pos - 1))
            keys.append("\x1b[C")
        elif v in labels:
            pos = labels.index(v) + 1
            keys = [str(pos)] if pos <= 9 else [self.DOWN] * (pos - 1) + ["\r"]
        else:
            return
        last = i == len(qs) - 1
        if last and (len(qs) > 1 or q.get("multiSelect")):
            keys.append("1")
        for k in keys:
            self.write(k)
            time.sleep(0.4)  # one at a time: a burst is a paste; and each screen draws before the next key
        if last:
            self.working(True)
        else:
            with self._state_lock:
                if qid in self.open_q:
                    self.qstep[qid] = i + 1
                    self.ask_step(qid)

    @staticmethod
    def follow(path: Path, pos: int) -> tuple:
        """Complete JSON lines appended to path since pos: (records, new pos)."""
        try:
            with open(path, "rb") as f:
                f.seek(pos)
                data = f.read()
        except FileNotFoundError:
            return [], pos
        if b"\n" not in data:
            return [], pos
        data = data[:data.rindex(b"\n") + 1]
        out = []
        for line in data.split(b"\n"):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        return out, pos + len(data)

    def read_transcript(self) -> list:
        """Drain available records before any question cards, advancing the cursor exactly once."""
        if self.path is None:
            return []
        recs, self.pos = self.follow(self.path, self.pos)
        for r in recs:
            self.record(r)
        if recs:
            self.ask_open()
            self.redraw()
        return recs

    def run(self, first: str) -> int:
        self.prompt_lines = first.count("\n") + 1
        # The model it starts on: the session's pick, else the --model it is given (Deck's Default model), else the
        # host's own. The settings file's alone showed a host default it was not running (one host: "fable" for opus)
        flag = self.argv[self.argv.index("--model") + 1] if "--model" in self.argv[:-1] else ""
        saved_mode = self.b.prefs.get("mode") if self.b.prefs.get("mode") in self.VALID_MODES else ""
        self.redraw(self.b.prefs.get("model") or flag or self.settings().get("model") or "Claude",
                    saved_mode or ("bypassPermissions" if self.yolo else "default"))
        env = {k: v for k, v in os.environ.items() if k not in CLAUDE_SESSION_VARS}
        clean = getattr(self.b, "clean", False)
        while True:
            needs_stamp = first and not clean and not first.startswith("/") and not STAMP.match(first)
            stamped = stamp_text(first) if needs_stamp else first
            # Through cmd.exe (a .cmd shim, e.g. one that injects a token) an argument ends at its first newline and loses
            # % and ^: a multi-line first message (the bug button's report) arrived as its first line. Typed instead.
            typed = stamped if stamped and via_cmd(self.argv) else ""
            self.p = Term([*self.argv, *([stamped] if stamped and not typed else [])], self.cwd, env)
            if first:
                self.busy = True
                self.b.state("working")
            else:
                self.b.state("your_turn")
            out = threading.Thread(target=self.pump, daemon=True)
            out.start()
            if typed:
                threading.Thread(target=self.type, args=(typed,), daemon=True).start()
            while out.is_alive():
                hooks, self.hooks_pos = self.follow(self.hooks_path, self.hooks_pos)
                for h in hooks:
                    self.hook(h)
                recs = self.read_transcript()
                self.dialog_gone()
                if self.stopping is not None and time.monotonic() - self.stopping > self.STOP_WAIT:
                    self.working(False)  # Stop came but no turn_duration record: it ends anyway
                if not (hooks or recs):
                    time.sleep(0.2)
            code = self.p.wait()
            if not getattr(self, "restarting", False):
                return code
            self.restarting = False
            first = ""
            self.ready = False
            self.reading = True
            self.trust_asked = False
            self.screen = ""
            self.stopping = None
            self.dialog = None
            with self.grid_lock:
                self.grid = Screen(Term.ROWS, Term.COLS)
            self.working(False)
            resume_id = self.b.status.get("resume") or self.b.prev_resume
            self.resume = bool(resume_id)
            self.argv = self._build_argv(resume_id=resume_id)

    def run_btw(self, btw_id: str, question: str) -> None:
        """Answer /btw in a forked, non-persistent claude -p subprocess with tools disabled."""
        argv = [*util.resolve(self._bin_name), "-p", "--no-session-persistence", "--tools", "",
                "--output-format", "stream-json", "--verbose", "--include-partial-messages"]
        sid = self.b.status.get("resume") or ""
        if sid and (self.projects() / f"{sid}.jsonl").exists():
            argv.extend(["--resume", sid, "--fork-session"])
        pref_model = str(self.b.prefs.get("model") or "")
        cur_model = "" if self.model in ("Claude", "default") else (self.model or "")
        model = (pref_model if pref_model and pref_model != "default" else "") or cur_model or (
            self.default_model if self.default_model != "default" else "") or ""
        if model:
            argv.extend(["--model", model])
        env = {k: v for k, v in os.environ.items() if k not in CLAUDE_SESSION_VARS}
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=self.cwd,
            env=env,
            start_new_session=not util.WINDOWS,
            **util.SUBPROCESS_KW,
        )
        entry = {"proc": proc, "aborted": False}
        with self._btw_lock:
            self._btw_procs[btw_id] = entry
        parts: list[str] = []
        final_text, is_err = "", False
        err_chunks, err_thread = util.start_stderr_collector(proc.stderr)
        try:
            try:
                proc.stdin.write(btw_prompt(question).encode("utf-8"))
                proc.stdin.close()
            except OSError:
                pass
            for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                et = ev.get("type")
                if et == "stream_event":
                    sev = ev.get("event") or {}
                    if sev.get("type") == "content_block_delta":
                        delta = sev.get("delta") or {}
                        if delta.get("type") == "text_delta" and delta.get("text"):
                            parts.append(delta["text"])
                            self.b.btw_delta(btw_id, delta["text"])
                elif et == "assistant":
                    # Fallback if partial stream events didn't arrive
                    if not parts:
                        txt = util.text_of((ev.get("message") or {}).get("content"))
                        if txt:
                            parts.append(txt)
                            self.b.btw_delta(btw_id, txt)
                elif et == "result":
                    if isinstance(ev.get("result"), str) and ev["result"]:
                        final_text = ev["result"]
                    is_err = bool(ev.get("is_error"))
            code = proc.wait()
            stderr = util.finish_stderr_collector(err_chunks, err_thread)
            with self._btw_lock:
                aborted = bool(entry.get("aborted"))
            text = (final_text or "".join(parts)).strip()
            if aborted:
                self.b.btw_done(btw_id, f"{text}\n\n*(Stopped)*".strip() if text else "Stopped")
            elif is_err or (code != 0 and not text):
                self.b.btw_done(btw_id, text or stderr or f"claude exited ({code})", err=True)
            else:
                self.b.btw_done(btw_id, text or "(no response)")
        finally:
            with self._btw_lock:
                self._btw_procs.pop(btw_id, None)

    def kill(self) -> None:
        self.btw_abort("")
        if self.p is not None:
            self.p.kill()

    # ---- transcripts ----
    def projects(self) -> Path:
        """Where Claude keeps this folder's transcripts, one <session id>.jsonl each."""
        cfg = os.environ.get("CLAUDE_CONFIG_DIR")
        if not cfg and getattr(self.b, "custom_bin", "") == "rv-claude":
            cfg = str(Path.home() / ".config" / "rv-claude" / "home")
        base = Path(cfg) if cfg else (Path.home() / ".claude")
        return base / "projects" / project_slug(self.cwd, "claude")

    def conversations(self) -> list:
        """This folder's transcripts, labelled like claude --resume."""
        cur = self.b.status.get("resume")

        def parse(f: Path, mtime: float, lines: list[bytes]) -> tuple[str, str]:
            titles, first = {}, ""
            for line in lines:
                if not (b'-title"' in line or (not first and b'"type":"user"' in line)):
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("type") in ("custom-title", "ai-title"):
                    titles[e["type"]] = e.get("customTitle") or e.get("aiTitle") or titles.get(e["type"], "")
                elif e.get("type") == "user" and not first:
                    first = next(iter(self.typed(e)), "")
            if first and f.stem != cur:
                label = titles.get("custom-title") or titles.get("ai-title") or first
                return f"{time.strftime('%b %d %H:%M', time.localtime(mtime))}  {label}", f.stem
            return "", ""

        return self.scan_conversations(list(self.projects().glob("*.jsonl")), parse)

    @staticmethod
    def typed(ev: dict) -> list:
        """What the user typed in a transcript's "user" record: not tool results, slash command or hook wrappers, the
        summary a compaction leaves, or a subagent's prompt."""
        if ev.get("isSidechain") or ev.get("isMeta") or ev.get("isCompactSummary") or ev.get("parent_tool_use_id"):
            return []
        content = (ev.get("message") or {}).get("content")
        texts = [content] if isinstance(content, str) else [c.get("text", "") for c in content or [] if c.get("type") == "text"]
        texts = [unpaste(x) for x in texts]
        return [x for x in texts if x.strip() and not x.startswith("<")]

    # ---- the bar ----
    def redraw(self, model: str = "", mode: str = "") -> None:
        """The bar as the terminal's status line starts it: "Opus 5.5 xhigh", then the permission mode."""
        self.model, self.mode = model or self.model, mode or self.mode
        m = re.match(r"claude-([a-z]+)-(\d+)-(\d{1,2})(?!\d)", self.model)
        name = f"{m[1].capitalize()} {m[2]}.{m[3]}" if m else self.model
        self.b.bar(f"{name} {self.effort or self.settings().get('effortLevel', '')}".strip(), *self.usage,
                   *([f"Goal: {self.goal[:60]}{'…' if len(self.goal) > 60 else ''}"] if self.goal else []), mode=self.mode)

    def set_goal(self, goal: str) -> None:
        """The /goal in force (Claude Code's Stop hook), as a chip on the bar."""
        if goal != self.goal:
            self.goal = goal
            self.redraw()

    @classmethod
    def settings(cls) -> dict:
        p = Path.home() / ".claude" / "settings.json"
        try:
            st = p.stat()
            key = (str(p), st.st_mtime_ns, st.st_size)
            with cls._cache_lock:
                if cls._settings_cache.get("key") == key:
                    return dict(cls._settings_cache["data"])
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                with cls._cache_lock:
                    cls._settings_cache = {"key": key, "data": data}
                return dict(data)
            return {}
        except (OSError, ValueError):
            return {}
