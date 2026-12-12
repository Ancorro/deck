"""Claude Code's adapter: run interactively in a pseudo-terminal (its own UI drives permissions and questions), read
through its transcript and hooks."""
import contextlib
import importlib
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from ..config import project_slug
from . import util
from .adapter import Adapter, Side, btw_prompt, scan_conversations, stamp_text
from .bridge import GOAL_SET, STAMP, Bridge, normalize_steps, unpaste
from .protocol import Abort, Answer, AskId, Block, Clear, Command, Json, Say, text_block, tool_block
from .util import WINDOWS


def claude_blocks(content: Any) -> list[Block]:
    out: list[Block] = []
    for c in map(util.obj, util.arr(content)):
        match c.get("type"):
            case "text":
                out.append(text_block(str(c.get("text") or "")))
            case "thinking":
                out.append(text_block(str(c.get("thinking") or ""), "think"))
            case "tool_use":
                inp = util.obj(c.get("input"))
                if (c.get("name") == "TodoWrite" and isinstance(inp.get("todos"), list)
                        and (clean := normalize_steps(inp["todos"]))):
                    out.append({"kind": "steps", "items": clean})
                    continue
                out.append(tool_block(c.get("id"), c.get("name"), inp))
            case _:
                pass
    return out


def content_texts(content: Any) -> list[str]:
    """A transcript message's text: the string, or its text blocks."""
    if isinstance(content, str):
        return [content]
    return [str(c.get("text") or "") for c in map(util.obj, util.arr(content)) if c.get("type") == "text"]


@dataclass(frozen=True, slots=True)
class KeyCard:
    """A card whose options are keys pressed in the terminal: a tool approval, or a dialog read off the screen."""
    keys: dict[str, list[str]]


@dataclass(frozen=True, slots=True)
class QuestionCard:
    """One question of an AskUserQuestion call (q: its tool_use id); its answer goes into Claude's dialog."""
    q: str
    multi: bool


type Card = KeyCard | QuestionCard


@dataclass(slots=True)
class Dialog:
    """The screen dialog a KeyCard shows, and since when it has been off the screen."""
    aid: str
    labels: list[str]
    gone_at: float | None = None


def via_cmd(argv: list[str]) -> bool:
    """Windows runs a .cmd or .bat program through cmd.exe, which cuts an argument at its first newline."""
    return WINDOWS and bool(argv) and argv[0].lower().endswith((".cmd", ".bat"))


class Term:
    """A program in a pseudo-terminal of its own, so it runs as it does for a person (Claude's -p mode lacks some tools,
    e.g. Artifact). Windows: a ConPTY (pywinpty: Deck's server runs with it, and the bridge with the server's Python);
    elsewhere the pty module. Not the tmux pane itself: under MSYS2's tmux a native program sees pipes, not a terminal."""

    ROWS, COLS = 40, 120

    def __init__(self, argv: list[str], cwd: str, env: dict[str, str]) -> None:
        self._closed = False
        self.p: Any = None
        self.fd = -1
        self.proc: subprocess.Popen[bytes] | None = None
        if sys.platform == "win32":
            pty_cls: Any = importlib.import_module("winpty").PtyProcess
            self.p = pty_cls.spawn(argv, cwd=cwd, env=env, dimensions=(self.ROWS, self.COLS))
            self.pid = int(self.p.pid)
        else:
            import fcntl  # noqa: PLC0415
            import pty  # noqa: PLC0415
            import struct  # noqa: PLC0415
            import termios  # noqa: PLC0415
            self.fd, slave_fd = pty.openpty()
            try:
                self.proc = subprocess.Popen(
                    argv, cwd=cwd, env=env, stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
                    start_new_session=True, close_fds=True,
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
            if sys.platform == "win32":
                while True:
                    if data := str(self.p.read(65536)):
                        return data
                    if not self.p.isalive():
                        return ""
                    time.sleep(0.05)
            return os.read(self.fd, 65536).decode("utf-8", errors="replace")
        except (EOFError, OSError):
            return ""

    def write(self, s: str) -> None:
        if sys.platform == "win32":
            self.p.write(s)
        else:
            view = memoryview(s.encode("utf-8"))
            while view:
                n = os.write(self.fd, view)
                view = view[n:]

    def wait(self) -> int:
        if sys.platform == "win32":
            while self.p.isalive():
                time.sleep(0.2)
            return int(self.p.exitstatus or 0)
        assert self.proc is not None
        return self.proc.wait()

    def kill(self) -> None:
        util.kill_pid(self.pid)
        if sys.platform != "win32" and not self._closed:
            self._closed = True
            with contextlib.suppress(OSError):
                os.close(self.fd)


# Set by a Claude session for its own children: inherited, they make a new Claude a "child" (no transcript, no
# session of its own). A chat started from inside a Claude session must not pass them on.
CLAUDE_SESSION_VARS = ("CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_ENTRYPOINT",
                       "CLAUDE_PID", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN",
                       "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_EFFORT", "CLAUDE_CODE_EXECPATH")

ANSI = re.compile(r"\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][0-9A-Z]|\x1b.")
RULE = re.compile(r"\s*[─━]{8,}\s*")
# Claude's prompt mark: ❯, or > where it draws ASCII (on Windows with no TERM, as Deck's detached bridges start it).
# Matching ❯ alone never saw the box there, so every new chat's first line waited the whole READY_WAIT (2026-11-11)
PROMPT = ("❯", ">")


class Screen:
    """Just enough of a terminal to read a dialog back: Claude's Ink UI (user interface) draws by moving the cursor,
    and redraws only what changed, so the text alone loses which column a row starts at and skips letters already
    there. Cursor moves, erases and printable characters; everything else is ignored."""

    CSI = re.compile(r"\x1b\[([0-9;?<>=]*)[ -/]*([@-~])")
    WHOLE = re.compile(r"\x1b(?:\[[0-9;?<>=]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[()][0-9A-Z]|[^\[\]()])")

    def __init__(self, rows: int, cols: int) -> None:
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

    def _erase(self, mode: int, kind: str) -> None:
        if kind == "K":
            a, b = {0: (self.c, self.cols), 1: (0, self.c + 1)}.get(mode, (0, self.cols))
            self.grid[self.r][a:b] = [" "] * (b - a)
            return
        rows = {0: range(self.r + 1, self.rows), 1: range(self.r)}.get(mode, range(self.rows))
        for r in rows:
            self.grid[r] = [" "] * self.cols
        if mode in (0, 1):
            self._erase(mode, "K")

    def csi(self, ps: list[int], f: str) -> None:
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
        elif f in "KJ":
            self._erase(ps[0], f)

    def lines(self) -> list[str]:
        return ["".join(r).rstrip() for r in self.grid]


def input_box(lines: list[str]) -> bool:
    """Claude's input box is on the screen: a row starting ❯ (or >) right under a rule (a choice dialog's ❯ rows are
    indented, so they are not)."""
    return any(line.startswith(PROMPT) and RULE.fullmatch(lines[i - 1]) for i, line in enumerate(lines) if i)


def screen_dialog(lines: list[str]) -> tuple[str, list[str], int] | None:
    """The choice dialog at the bottom of Claude's screen (rows of options, one marked ❯, above "enter to confirm"):
    (its text above the options, [option labels], index of the marked one), or None while none shows."""
    end = next((i for i in range(len(lines) - 1, -1, -1) if re.search(r"enter to confirm", lines[i], re.I)), None)
    mark = next((i for i in range(end - 1, -1, -1) if lines[i].lstrip().startswith("❯")), None) if end else None
    if mark is None or end is None:
        return None
    col = lines[mark].index("❯") + 2  # each option's label starts in this column; the marker sits two to its left

    def is_opt(i: int) -> bool:
        return i == mark or (bool(lines[i].strip()) and len(lines[i]) - len(lines[i].lstrip()) == col)

    top = bot = mark
    while top > 0 and is_opt(top - 1):
        top -= 1
    while bot + 1 < end and is_opt(bot + 1):
        bot += 1
    labels = [re.sub(r"^\d+\.\s+", "", lines[i].replace("❯", "", 1).strip()) for i in range(top, bot + 1)]
    head: list[str] = []
    for line in reversed(lines[:top]):  # up to the dialog's top rule
        if RULE.fullmatch(line):
            break
        head.insert(0, " ".join(line.split()))
    return "\n".join(h for h in head if h), labels, mark - top


class Claude(Adapter):
    """Claude as a person runs it (in a Term), so it has every tool. Its transcript
    (~/.claude/projects/<folder>/<session id>.jsonl) becomes the chat; hooks given with --settings (`chat_bridge.py
    hook` appends their input to <session>.hooks.jsonl) tell the bridge the session and when each turn starts and ends;
    the page's messages are typed into its terminal. Nothing streams: text shows a block at a time."""

    MODEL_IN_PROTOCOL = True
    NATIVE_QUEUE = True
    QUEUE_KEYS = ["sendnow", "edit"]
    YOLO = "--dangerously-skip-permissions"
    HOOKS = ("SessionStart", "UserPromptSubmit", "Stop", "StopFailure", "Notification", "PreToolUse")
    STOP_WAIT = 10.0  # seconds after the Stop hook to wait for the turn's turn_duration record
    READY_WAIT = 90.0  # seconds typing waits at most for Claude's input box at start (slowest seen: 36 s)
    PENDING_WAIT = 20.0  # seconds a /model or /effort may take to answer before the next line goes anyway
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
        "ask": "default", "manual": "default", "accept-edits": "acceptEdits", "acceptedits": "acceptEdits",
        "edits": "acceptEdits", "dont-ask": "dontAsk", "dontask": "dontAsk",
        "yolo": "bypassPermissions", "bypass": "bypassPermissions", "bypasspermissions": "bypassPermissions",
    }
    # What a /model or /effort saves in ~/.claude/settings.json: the model, and the effort (2.1.322: per model, under
    # modelSettings; before, effortLevel)
    DEFAULT_KEYS = ("model", "effortLevel", "modelSettings")
    # A tool approval's notification; any other permission_prompt is a dialog of its own choices. Claude Code 2.1.317
    # sends "Session paused" for two: a refused message and a model that needs usage credits
    TOOL_PROMPT = re.compile(r"Claude needs your permission\b|.* needs your (permission|approval) to use ")
    DOWN, UP = "\x1b[B", "\x1b[A"

    # Class defaults so unit tests using __new__ still have sane state without defensive getattr guards.
    ready: bool = True
    reading: bool = True
    pending_until: float = 0.0
    saved_defaults: Json | None = None
    _state_lock = threading.RLock()
    _cache_lock = threading.Lock()
    _settings_cache: dict[str, Any] = {"key": None, "data": {}}

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str) -> None:
        super().__init__(b, args, resume, cwd)
        session = b.out_path.name.removesuffix(".jsonl")
        self.hooks_path = b.out_path.with_name(f"{session}.hooks.jsonl")
        self.hooks_pos = self.hooks_path.stat().st_size if self.hooks_path.exists() else 0  # this start's hooks only
        self.path: Path | None = None
        self.pos = 0
        self.blocks: dict[Any, list[Block]] = {}
        self.open_q: dict[str, Json] = {}
        self.asks: dict[AskId, Card] = {}
        self.qstep: dict[str, int] = {}
        self.model, self.mode, self.screen, self.trust_asked = "", "", "", False
        self.grid = Screen(Term.ROWS, Term.COLS)  # the terminal as drawn: a choice dialog's options (dialog_ask)
        self.grid_lock = threading.Lock()
        self._state_lock = threading.RLock()
        self.dialog: Dialog | None = None
        self.goal = ""
        self.usage: list[str] = []
        self.quiet = time.time()  # when it last went idle: transcript records older than this don't start a turn
        self.retry_tail, self.retry_reported = "", False
        self.prompt_lines = 1
        self.cancelled_at: float | None = None
        self.stopping: float | None = None  # when Stop hook came, while turn_duration is awaited
        self.ready = False  # its input box hasn't shown yet (wait_ready)
        self.reading = True
        self.pending_until = 0.0
        self.saved_defaults = None
        saved_mode = str(b.prefs.get("mode") or "")
        if saved_mode in self.VALID_MODES:
            self.yolo = saved_mode == "bypassPermissions"
        self.effort = str(b.prefs.get("effort") or self.flag("--effort") or "")
        self._hooks_settings = self._make_hooks_settings(b.out_path.parent, session)
        self._bin_name = b.custom_bin or "claude"
        self.argv = self._build_argv()

    def _make_hooks_settings(self, folder: Path, session: str) -> str:
        # The hook and status line need only the stdlib: run them on the base Python. The server's own may be a
        # temporary environment (the PC app's uv run) that a server restart deletes, and with it every running
        # chat's hooks: Stop never arrived and the tab said Working forever
        py = str(getattr(sys, "_base_executable", "") or sys.executable)
        base = f"{shlex.quote(Path(py).as_posix())} {shlex.quote(util.SCRIPT.as_posix())}"
        tail = f"{shlex.quote(folder.as_posix())} {shlex.quote(session)}"
        hooks = {e: [{**({"matcher": "AskUserQuestion"} if e == "PreToolUse" else {}),
                      "hooks": [{"type": "command", "command": f"{base} hook {tail}"}]}] for e in self.HOOKS}
        return json.dumps({"hooks": hooks, "statusLine": {"type": "command", "command": f"{base} statusline {tail}"}})

    def _build_argv(self, resume_id: str = "") -> list[str]:
        pr = self.b.prefs
        own = resume_id or (self.b.prev_resume if self.resume else "")
        if own and not (self.projects() / f"{own}.jsonl").exists():  # nothing was said in it, or it's gone: a new one
            own, self.resume = "", False
        conv = ["--resume", own] if own else ["--continue"] if self.resume else []
        model = str(pr.get("model") or self.default_model)
        saved_mode = str(pr.get("mode") or "")
        mode = saved_mode if saved_mode in self.VALID_MODES else ("bypassPermissions" if self.yolo else "default")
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

    def wait_ready(self) -> None:
        """Hold typing until Claude can take it (first input box, and after /model or /effort until its reply)."""
        end = time.monotonic() + self.READY_WAIT
        while not self.ready and self.reading and time.monotonic() < end and not self.b.stop_asked():
            time.sleep(0.1)
        self.ready = True  # once: after the wait, whatever ended it, the next line goes straight in
        while self.reading and time.monotonic() < self.pending_until and not self.b.stop_asked():
            time.sleep(0.1)
        self.pending_until = 0.0

    def type(self, text: str) -> None:
        """Pasted (bracketed: newlines stay in the message), then Enter on its own. A slash command is typed a key at a
        time: pasted, or sent in one burst (which Claude also takes for a paste), it would be a message."""
        self.wait_ready()
        if self.cancelled_at is not None:
            # A cancelled retry restores its prompt into Claude's composer. The next Deck message replaces it.
            time.sleep(max(0.0, 0.3 - (time.monotonic() - self.cancelled_at)))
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

    def pump_term(self) -> None:
        """Its output: drained (it blocks when nobody reads), ConPTY's start-up query answered, the screen kept to see
        when its input box first shows (wait_ready) and to spot the folder trust question."""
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
            if not self.trust_asked and re.search(r"trust\s+this\s+folder", self.screen, re.I):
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
        m = re.search(r"API error\s*·\s*Retrying in\s+\S+\s*·\s*attempt\s+\d+/\d+(?!\d)", ANSI.sub(" ", self.retry_tail), re.I)
        if m:
            self.retry_reported = True
            self.b.note("Claude: " + " ".join(m[0].split()) + ". Stop cancels the retry.", err=True)

    # ---- its queue (messages typed while it works) ----
    def send_now(self) -> None:
        """Its send-now key (Ctrl+X Ctrl+S): the queued messages reach it now; a running command goes to the background."""
        self.write("\x18")
        time.sleep(0.2)
        self.write("\x13")

    def asking(self) -> bool:
        with self._state_lock:
            return bool(self.open_q) or any(isinstance(x, KeyCard) for x in self.asks.values())

    def take_back(self) -> None:
        """Up pulls every queued message into its input; Ctrl+U, twice a line, empties it."""
        if not (waiting := self.b.clear_waiting()):
            return
        self.write("\x1b[A")
        time.sleep(0.6)
        for _ in range(2 * sum(t.count("\n") + 1 for _, t in waiting) + 2):
            self.write("\x15")
            time.sleep(0.02)

    # ---- the page's commands ----
    def command(self, c: Command) -> None:
        match c:
            case Say(text=text) if text.strip() and (aid := self.open_ask()):
                with self._state_lock:
                    card = self.asks.get(aid)
                if isinstance(card, QuestionCard) and card.multi:
                    self.b.note("Pick the options above and Submit, or Skip")
                else:
                    self.answer_q(aid, {"other": text})
            case Say(text=text) if text.strip():
                self.type(text)
                self.working(True)
            case Abort():
                self.write("\x1b")
                self.cancelled_at = time.monotonic()
                # Escape also cancels a rate-limit retry before any assistant reply (no Stop hook follows).
                self.working(False)
            case Answer(id=aid, value=val):
                self._answer_claude(aid, val)
            case _:
                pass

    def _answer_claude(self, aid: AskId, val: Any) -> None:
        with self._state_lock:
            card = self.asks.get(aid)
            match card:
                case QuestionCard():
                    self.answer_q(str(aid), val)
                    return
                case KeyCard():
                    del self.asks[aid]
                case None:
                    return
        self.b.answered(aid)
        self.keys(card.keys.get(val, []) if isinstance(val, str) else [])
        self.working(True)

    def switch(self, resume_id: str) -> None:
        self.type(f"/resume {resume_id}" if resume_id else "/clear")

    def slash_model(self, arg: str) -> None:
        """This session's model. Claude Code saves a /model pick as its default for new sessions (~/.claude/settings.json);
        Deck restores the host's own once Claude reports the save (restore_defaults)."""
        if arg:
            self.b.pref(model=arg)
            self.type(f"/model {arg}")
        else:
            self.pick("Which model?", [(m, m) for m in ("default", "fable", "opus", "sonnet", "haiku")], self.slash_model)

    def restore_defaults(self) -> None:
        """Undo Claude's "saved as your default for new sessions" after this session's /model or /effort."""
        prev = self.saved_defaults
        if prev is None:
            return
        self.saved_defaults = None
        path = Path.home() / ".claude" / "settings.json"
        data = util.obj(util.read_json(path))
        if not data or all(data.get(k) == prev.get(k) for k in self.DEFAULT_KEYS):
            return
        for k in self.DEFAULT_KEYS:
            if k in prev:
                data[k] = prev[k]
            else:
                data.pop(k, None)
        with contextlib.suppress(OSError):
            util.write_atomic(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")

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

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.yolo = mode == "bypassPermissions"
        self.b.pref(mode=mode, yolo=self.yolo)
        self.redraw(mode=mode)
        self.b.note(f"Mode: {mode}")
        self.restart()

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

    def fresh(self, ev: Json) -> bool:
        """A record written since it last went idle (not a replayed or already-ended turn's)."""
        try:
            return datetime.fromisoformat(str(ev["timestamp"])).timestamp() > self.quiet
        except (KeyError, AttributeError, ValueError):
            return False

    def hook(self, h: Json) -> None:
        match h.get("hook_event_name"):
            case "SessionStart" if h.get("transcript_path") and Path(str(h["transcript_path"])) != self.path:
                is_switch = self.path is not None
                if is_switch:  # /clear, /resume: another conversation
                    self.b.emit(Clear())
                    self.working(False)
                with self._state_lock:
                    self.path, self.pos = Path(str(h["transcript_path"])), 0
                    self.blocks, self.open_q, self.qstep = {}, {}, {}
                self.quiet = time.time()  # its earlier records are history
                self.b.save(resume=h.get("session_id") or "", preview="", **({"name": ""} if is_switch else {}))
            case "DeckStatus":
                self.usage = [str(p) for p in util.arr(h.get("parts"))]
                self.redraw()
            case "UserPromptSubmit":
                self.working(True)
            case "StopFailure":  # the turn ended on an API error
                self.read_transcript()
                self.b.note(str(h.get("error_details") or h.get("error")
                                or "The model request failed. Try again or choose another model."), err=True)
                self.working(False)
            case "Stop":
                # Claude Code 2.1.318 can write the reply seconds after Stop; end on turn_duration or STOP_WAIT.
                self.read_transcript()
                if (self.busy or self.b.status.get("state") == "working") and self.stopping is None:
                    self.stopping = time.monotonic()
            case "PreToolUse" if h.get("tool_name") == "AskUserQuestion" and h.get("tool_use_id"):
                # Hooks arrive before the transcript: flush preceding explanation first.
                self.read_transcript()
                with self._state_lock:
                    self.open_q[str(h["tool_use_id"])] = util.obj(h.get("tool_input"))
                    self.ask_open()
            case "Notification":
                self._on_notification(h)
            case _:
                pass

    def _on_notification(self, h: Json) -> None:
        ntype = h.get("notification_type")
        if ntype == "idle_prompt":
            self.read_transcript()
            self.working(False)
        elif ntype == "permission_prompt":
            with self._state_lock:
                if self.open_q:
                    return
            msg = str(h.get("message") or "")
            if self.TOOL_PROMPT.match(msg):
                aid = f"perm-{time.monotonic_ns()}"
                with self._state_lock:
                    self.asks[aid] = KeyCard({"Allow": ["1"], "Deny": ["\x1b"]})
                self.b.ask(aid, msg, ["Allow", "Deny"])
            else:  # "Session paused" and other dialogs whose choices are not Allow or Deny
                self.dialog_ask(msg or "Claude needs your input")

    def dialog_ask(self, why: str, wait: float = 3.0) -> None:
        """The dialog on Claude's screen as a card: its own options, each pressing the arrow keys to it, then Enter."""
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
            self.asks[aid] = KeyCard({x: [self.DOWN if i > at else self.UP] * abs(i - at) + ["\r"]
                                      for i, x in enumerate(labels)})
            self.dialog = Dialog(aid, labels)
        self.b.ask(aid, f"**{why}**\n\n{text}" if text else why, labels)

    def dialog_gone(self) -> None:
        """Its card goes grey once the dialog leaves the screen (answered in the terminal, or by its card)."""
        with self._state_lock:
            if not self.dialog:
                return
        with self.grid_lock:
            d = screen_dialog(self.grid.lines())
        with self._state_lock:
            if not (dlg := self.dialog):
                return
            if d is not None and d[1] == dlg.labels:
                dlg.gone_at = None
            elif dlg.gone_at is None:
                dlg.gone_at = time.monotonic()  # gone a full second, not one frame
            elif time.monotonic() - dlg.gone_at > 1:
                self.dialog = None
                if self.asks.pop(dlg.aid, None) is not None:
                    self.b.answered(dlg.aid)
        if not self.asking() and self.b.status.get("state") == "needs_you":
            self.idle_state()

    # ---- transcript records ----
    def record(self, ev: Json) -> None:
        """One transcript record."""
        if ev.get("isSidechain"):
            return  # subagents' own steps: their result shows as the Task tool's output
        if ev.get("isMeta") or ev.get("isCompactSummary"):
            self._record_meta(ev)
            return
        match ev.get("type"):
            case "assistant":
                self._record_assistant(ev)
            case "user":
                self._record_user(ev)
            case "attachment":
                self._record_attachment(util.obj(ev.get("attachment")))
            case "system":
                self._record_system(ev)
            case "permission-mode" if ev.get("permissionMode"):
                self.mode = str(ev["permissionMode"])
                if self.fresh(ev) and self.mode in self.VALID_MODES:
                    self.yolo = self.mode == "bypassPermissions"
                    self.b.pref(mode=self.mode, yolo=self.yolo)
            case "custom-title" | "ai-title":
                self.b.name(str(ev.get("customTitle") or ev.get("aiTitle") or ""))
            case _:
                pass

    def _record_meta(self, ev: Json) -> None:
        for x in content_texts(util.obj(ev.get("message")).get("content")):
            self.b.hidden("compaction summary" if ev.get("isCompactSummary") else "added for the agent", x)
            if (g := GOAL_SET.search(x)) and not ev.get("isCompactSummary"):  # /goal: shown as typed + bar chip
                self.b.user(f"/goal {g[1]}")
                self.set_goal(g[1])

    def _record_assistant(self, ev: Json) -> None:
        msg = util.obj(ev.get("message"))
        if ev.get("isApiErrorMessage"):
            self.b.note(util.text_of(msg.get("content")) or str(ev.get("error") or "The model request failed"), err=True)
            if (self.busy or self.b.status.get("state") == "working") and self.fresh(ev):
                self.working(False)
            return
        if (m := str(msg.get("model") or "")) and not m.startswith("<"):
            self.model = m
        if not self.busy and self.fresh(ev) and msg.get("stop_reason") != "end_turn":
            self.working(True)
        new = claude_blocks(msg.get("content"))
        mid = msg.get("id")
        if mid not in self.blocks:
            util.put_bounded(self.blocks, mid, [], limit=500)
        self.blocks[mid].extend(new)
        self.b.msg(mid, self.blocks[mid])
        with self._state_lock:
            for x in new:
                if x["kind"] == "tool" and x["name"] == "AskUserQuestion":
                    self.open_q[str(x["id"])] = util.obj(x["args"])

    def _record_user(self, ev: Json) -> None:
        content = util.obj(ev.get("message")).get("content")
        for c in map(util.obj, util.arr(content)):
            if c.get("type") == "tool_result":
                self._record_tool_result(c)
        # wrappers (system reminders, slash commands, hook output) the chat leaves out
        for x in map(unpaste, content_texts(content)):
            if x.strip().startswith("<local-command-"):  # Claude Code 2.1.322 writes a slash command's reply here
                self.local_reply(x.strip(), fresh=self.fresh(ev))
            elif x.strip().startswith("<"):
                self.b.hidden("added for the agent", x)
        for text in self.typed(ev):
            self.b.user(text)
            if text.startswith("[Request interrupted by user") and self.fresh(ev):  # Esc: no Stop hook follows
                self.working(False)

    def _record_tool_result(self, c: Json) -> None:
        tid = str(c.get("tool_use_id") or "")
        self.b.tool_end(tid, util.text_of(c.get("content")), c.get("is_error"))
        answered_in_term = False
        with self._state_lock:
            self.open_q.pop(tid, None)
            self.qstep.pop(tid, None)
            for aid in [a for a, x in self.asks.items() if isinstance(x, QuestionCard) and x.q == tid]:
                del self.asks[aid]  # answered in the terminal, not with its buttons
                self.b.answered(aid)
                answered_in_term = True
        if answered_in_term and not self.asking():
            self.idle_state()

    def _record_attachment(self, a: Json) -> None:
        atype = a.get("type")
        if atype == "goal_status":
            self.set_goal("" if a.get("met") else str(a.get("condition") or ""))
            if a.get("met"):
                self.b.note("Goal met")
        elif atype == "queued_command":
            # typed while it worked (Send now): Claude takes it in mid-turn as an attachment, wrapped in <pasted_content>
            text = unpaste(util.text_of(a.get("prompt"))).strip()
            if text and not text.startswith("<"):
                self.b.user(text)
        elif atype is not None:
            self.b.hidden(f"attachment: {atype}", {k: v for k, v in a.items() if k != "type"})

    def _record_system(self, ev: Json) -> None:
        match ev.get("subtype"):
            case "local_command":  # before 2.1.322, a slash command's reply
                self.local_reply(str(ev.get("content") or ""), fresh=self.fresh(ev))
            case "turn_duration":
                if (self.busy or self.b.status.get("state") == "working") and (self.stopping is not None or self.fresh(ev)):
                    self.working(False)
            case "compact_boundary":
                self.b.note("Conversation compacted")
            case _:
                pass

    def local_reply(self, content: str, fresh: bool = False) -> None:
        """A slash command's reply, "<local-command-stdout>Set model to …</local-command-stdout>", as a note."""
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

    # ---- AskUserQuestion dialog ----
    def ask_open(self) -> None:
        """AskUserQuestion: a card per question, in turn, as its dialog goes from one to the next."""
        with self._state_lock:
            for qid in list(self.open_q):
                if qid not in self.qstep:
                    self.qstep[qid] = 0
                    self.ask_step(qid)

    @staticmethod
    def q_labels(q: Json) -> list[str]:
        return [str(o.get("label") or "") for o in map(util.obj, util.arr(q.get("options")))]

    def ask_step(self, qid: str) -> None:
        with self._state_lock:
            qs = [util.obj(x) for x in util.arr(self.open_q[qid].get("questions"))] or [cast(Json, {})]
            i = self.qstep[qid]
            q, aid = qs[i], f"{qid}#{i}"
            multi = bool(q.get("multiSelect"))
            self.asks[aid] = QuestionCard(qid, multi)
        title = str(q.get("question") or "") + (f" ({i + 1} of {len(qs)})" if len(qs) > 1 else "")
        # typing into a multi-select's own "Type something" row doesn't take (tried), so it gets no box; a question with
        # previews has no such row, so its typed answer goes by "Chat about this" (answer_q)
        self.b.ask(aid, title, self.q_labels(q), multi=multi, other=not multi, skip=True)

    @staticmethod
    def has_previews(q: Json) -> bool:
        """Options with previews: Claude's dialog shows them side by side, where a number only moves the cursor (Enter
        picks), and there is no "Type something" row."""
        return not q.get("multiSelect") and any(util.obj(o).get("preview") for o in util.arr(q.get("options")))

    def open_ask(self) -> str | None:
        """The card of the question its dialog is on, if one is open."""
        with self._state_lock:
            return next((str(a) for a, x in self.asks.items() if isinstance(x, QuestionCard) and x.q in self.open_q), None)

    def _q_keys(self, q: Json, labels: list[str], v: Any, preview: bool) -> list[str] | None:
        if isinstance(v, dict) and (other := str(util.obj(v).get("other") or "").strip()):
            pos = len(labels) + 1
            paste = f"\x1b[200~{other}\x1b[201~"
            return ([str(pos)] if pos <= 9 else [self.DOWN] * (pos - 1)) + [paste, "\r"]
        if isinstance(v, list) and q.get("multiSelect"):
            keys: list[str] = []
            for x in util.arr(v):
                if x in labels:
                    pos = labels.index(x) + 1
                    keys.extend([str(pos)] if pos <= 9 else [self.DOWN] * (pos - 1) + [" "] + [self.UP] * (pos - 1))
            return [*keys, "\x1b[C"]
        if v in labels:
            pos = labels.index(v) + 1
            if preview:
                return ([str(pos)] if pos <= 9 else [self.DOWN] * (pos - 1)) + ["\r"]
            return [str(pos)] if pos <= 9 else [self.DOWN] * (pos - 1) + ["\r"]
        return None

    def _answer_preview_other(self, qid: str, total: int, labels: list[str], other: str) -> None:
        # no "Type something" row: "Chat about this" ends the dialog with picks so far, then types the text
        with self._state_lock:
            if qid in self.open_q:
                self.qstep[qid] = total
        self.keys([str(len(labels)), self.DOWN, "\r"] if len(labels) <= 9 else [self.DOWN] * len(labels) + ["\r"])
        time.sleep(1)
        self.type(other)
        self.working(True)

    def _cancel_q(self, qid: str, total: int) -> None:
        with self._state_lock:
            self.open_q.pop(qid, None)
            self.qstep[qid] = total
            self.write("\x1b")
            need_restore = not self.asking()
        if need_restore:
            self.idle_state()

    def answer_q(self, aid: str, v: Any) -> None:
        """One question's answer, as keys into Claude's dialog."""
        with self._state_lock:
            card = self.asks.pop(aid)
            assert isinstance(card, QuestionCard)
            qid = card.q
            self.b.answered(aid, value=v)
            if qid not in self.open_q:
                return
            qs = [util.obj(x) for x in util.arr(self.open_q[qid].get("questions"))] or [cast(Json, {})]
            i = self.qstep[qid]
            q, labels = qs[i], self.q_labels(qs[i])
        if v is None:
            self._cancel_q(qid, len(qs))
            return
        preview = self.has_previews(q)
        if preview and isinstance(v, dict) and (other := str(util.obj(v).get("other") or "").strip()):
            self._answer_preview_other(qid, len(qs), labels, other)
            return
        keys = self._q_keys(q, labels, v, preview)
        if keys is None:
            return
        last = i == len(qs) - 1
        if last and (len(qs) > 1 or q.get("multiSelect")):
            keys.append("1")
        for k in keys:
            self.write(k)
            time.sleep(0.4)  # one at a time: a burst is a paste; and each screen draws before the next key
        if last:
            self.working(True)
            return
        with self._state_lock:
            if qid in self.open_q:
                self.qstep[qid] = i + 1
                self.ask_step(qid)

    def read_transcript(self) -> list[Json]:
        """Drain available records before any question cards, advancing the cursor exactly once."""
        if self.path is None:
            return []
        recs, self.pos = util.tail_jsonl(self.path, self.pos)
        for r in recs:
            self.record(r)
        if recs:
            self.ask_open()
            self.redraw()
        return recs

    # ---- main loop & /btw ----
    def _reset_for_restart(self) -> None:
        self.restarting = False
        self.ready, self.reading, self.trust_asked = False, True, False
        self.screen, self.stopping, self.dialog = "", None, None
        with self.grid_lock:
            self.grid = Screen(Term.ROWS, Term.COLS)
        self.working(False)
        resume_id = str(self.b.status.get("resume") or self.b.prev_resume)
        self.resume = bool(resume_id)
        self.argv = self._build_argv(resume_id=resume_id)

    def run(self, first: str) -> int:
        self.prompt_lines = first.count("\n") + 1
        # The model it starts on: the session's pick, else --model (Deck's Default model), else the host's settings file.
        flag = self.argv[self.argv.index("--model") + 1] if "--model" in self.argv[:-1] else ""
        saved_mode = str(self.b.prefs.get("mode") or "")
        self.redraw(str(self.b.prefs.get("model") or flag or self.settings().get("model") or "Claude"),
                    saved_mode if saved_mode in self.VALID_MODES else ("bypassPermissions" if self.yolo else "default"))
        env = {k: v for k, v in os.environ.items() if k not in CLAUDE_SESSION_VARS}
        while True:
            needs_stamp = first and not self.b.clean and not first.startswith("/") and not STAMP.match(first)
            stamped = stamp_text(first) if needs_stamp else first
            # Through cmd.exe (a .cmd shim) an argument ends at its first newline and loses % and ^: type it instead.
            typed = stamped if stamped and via_cmd(self.argv) else ""
            self.p = Term([*self.argv, *([stamped] if stamped and not typed else [])], self.cwd, env)
            if first:
                self.busy = True
                self.b.state("working")
            else:
                self.b.state("your_turn")
            out = threading.Thread(target=self.pump_term, daemon=True)
            out.start()
            if typed:
                threading.Thread(target=self.type, args=(typed,), daemon=True).start()
            while out.is_alive():
                hooks, self.hooks_pos = util.tail_jsonl(self.hooks_path, self.hooks_pos)
                for h in hooks:
                    self.hook(h)
                recs = self.read_transcript()
                self.dialog_gone()
                if self.stopping is not None and time.monotonic() - self.stopping > self.STOP_WAIT:
                    self.working(False)  # Stop came but no turn_duration record: it ends anyway
                if not (hooks or recs):
                    time.sleep(0.2)
            code = int(self.p.wait())
            if not self.restarting:
                return code
            first = ""
            self._reset_for_restart()

    def _btw_parse(self, ev: Json, side: Side) -> str | None:
        et = ev.get("type")
        if et == "stream_event":
            sev = util.obj(ev.get("event"))
            if sev.get("type") == "content_block_delta":
                delta = util.obj(sev.get("delta"))
                if delta.get("type") == "text_delta":
                    side.add(self.b, str(delta.get("text") or ""))
        elif et == "assistant" and not side.text:  # fallback if partial stream events didn't arrive
            side.add(self.b, util.text_of(util.obj(ev.get("message")).get("content")))
        elif et == "result":
            if isinstance(ev.get("result"), str) and ev["result"]:
                side.text = ev["result"]
            if ev.get("is_error"):
                return side.text.strip()
        return None

    def run_btw(self, bid: str, question: str) -> None:
        """Answer /btw in a forked, non-persistent claude -p subprocess with tools disabled."""
        argv = [*util.resolve(self._bin_name), "-p", "--no-session-persistence", "--tools", "",
                "--output-format", "stream-json", "--verbose", "--include-partial-messages"]
        sid = str(self.b.status.get("resume") or "")
        if sid and (self.projects() / f"{sid}.jsonl").exists():
            argv.extend(["--resume", sid, "--fork-session"])
        pref_model = str(self.b.prefs.get("model") or "")
        cur_model = "" if self.model in ("Claude", "default") else self.model
        model = (pref_model if pref_model and pref_model != "default" else "") or cur_model or (
            self.default_model if self.default_model != "default" else "")
        if model:
            argv.extend(["--model", model])
        env = {k: v for k, v in os.environ.items() if k not in CLAUDE_SESSION_VARS}
        self.btw_proc(bid, argv, self._btw_parse, stdin=btw_prompt(question), env=env)

    def kill(self) -> None:
        self.btw_abort("")
        if self.p is not None:
            self.p.kill()

    # ---- transcripts ----
    def projects(self) -> Path:
        """Where Claude keeps this folder's transcripts, one <session id>.jsonl each."""
        cfg = os.environ.get("CLAUDE_CONFIG_DIR")
        if not cfg and self.b.custom_bin == "rv-claude":
            cfg = str(Path.home() / ".config" / "rv-claude" / "home")
        base = Path(cfg) if cfg else (Path.home() / ".claude")
        return base / "projects" / project_slug(self.cwd, "claude")

    def conversations(self) -> list[tuple[str, str]]:
        """This folder's transcripts, labelled like claude --resume."""
        cur = self.b.status.get("resume")

        def parse(f: Path, mtime: float, lines: list[bytes]) -> tuple[str, str]:
            titles: dict[str, str] = {}
            first = ""
            for line in lines:
                if b'-title"' not in line and (first or b'"type":"user"' not in line):
                    continue
                try:
                    e = util.obj(json.loads(line))
                except ValueError:
                    continue
                if e.get("type") in ("custom-title", "ai-title"):
                    titles[str(e["type"])] = str(e.get("customTitle") or e.get("aiTitle") or titles.get(str(e["type"]), ""))
                elif e.get("type") == "user" and not first:
                    first = next(iter(self.typed(e)), "")
            if first and f.stem != cur:
                label = titles.get("custom-title") or titles.get("ai-title") or first
                return f"{time.strftime('%b %d %H:%M', time.localtime(mtime))}  {label}", f.stem
            return "", ""

        return scan_conversations(list(self.projects().glob("*.jsonl")), parse)

    @staticmethod
    def typed(ev: Json) -> list[str]:
        """What the user typed in a transcript's "user" record: not tool results, slash command or hook wrappers, the
        summary a compaction leaves, or a subagent's prompt."""
        if ev.get("isSidechain") or ev.get("isMeta") or ev.get("isCompactSummary") or ev.get("parent_tool_use_id"):
            return []
        return [u for u in map(unpaste, content_texts(util.obj(ev.get("message")).get("content")))
                if u.strip() and not u.startswith("<")]

    # ---- the bar ----
    def redraw(self, model: str = "", mode: str = "") -> None:
        """The bar as the terminal's status line starts it: "Opus 5.5 xhigh", then the permission mode."""
        self.model, self.mode = model or self.model, mode or self.mode
        m = re.match(r"claude-([a-z]+)-(\d+)-(\d{1,2})(?!\d)", self.model)
        name = f"{m[1].capitalize()} {m[2]}.{m[3]}" if m else self.model
        effort = self.effort or str(self.settings().get("effortLevel") or "")
        self.b.bar(f"{name} {effort}".strip(), *self.usage,
                   *([f"Goal: {self.goal[:60]}{'…' if len(self.goal) > 60 else ''}"] if self.goal else []), mode=self.mode)

    def set_goal(self, goal: str) -> None:
        """The /goal in force (Claude Code's Stop hook), as a chip on the bar."""
        if goal != self.goal:
            self.goal = goal
            self.redraw()

    @classmethod
    def settings(cls) -> Json:
        p = Path.home() / ".claude" / "settings.json"
        try:
            st = p.stat()
            key = (str(p), st.st_mtime_ns, st.st_size)
            with cls._cache_lock:
                if cls._settings_cache.get("key") == key:
                    return dict(cls._settings_cache["data"])
            data = util.obj(util.read_json(p))
            if data:
                with cls._cache_lock:
                    cls._settings_cache = {"key": key, "data": data}
                return dict(data)
            return {}
        except OSError:
            return {}
