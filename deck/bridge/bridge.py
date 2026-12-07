"""The Bridge: the chat's files (its event log, command queue and state) and the events every adapter emits
through it."""
import contextlib
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from .. import git as deck_git
from . import util
from .protocol import (
    Answered,
    Ask,
    AskId,
    Block,
    ChatEvent,
    Checkpoint,
    Clear,
    Command,
    Delta,
    Hidden,
    Json,
    Msg,
    Name,
    Note,
    State,
    Status,
    StepItem,
    Steps,
    ToolBlock,
    ToolEnd,
    Unqueued,
    User,
    decode_command,
    encode,
)

EDIT_TOOLS = {"edit", "write", "multiedit", "notebookedit", "apply_patch", "patch",
              "edit_file", "write_file", "replace_file_content", "multi_replace_file_content"}
PASTED = re.compile(r'\s*<pasted_content id="([^"]*)">\n?(.*?)\n?</pasted_content(?: id="\1")?>\s*', re.S)
# /goal: Claude Code records it only as this note for the agent, never as the typed command (user: "goal is bugged")
GOAL_SET = re.compile(r'A session-scoped Stop hook is now active with condition: "(.*?)"\. Briefly acknowledge', re.S)
# What Deck puts before each message it sends an agent: "[Thu 2026-10-08 14:03 -0700 · Android phone, phone app] "
STAMP = re.compile(r"\[(\w{3} \d{4}-\d\d-\d\d \d\d:\d\d [+-]\d{4})(?: · ([^\]]*))?\] ?")
# The stamp's source when another session's agent sent the message (api/sessions.py agent_session_send): the page
# labels it, and the pane and Copy text mark it, so no one takes it for the user's (07-chat.js and sessions.chat_text)
AGENT_FROM = re.compile(r"agent in .+|another agent")
STEP_STATUS = {"completed": "done", "inprogress": "in_progress", "in-progress": "in_progress"}


def unpaste(text: str) -> str:
    """A message as typed: Claude Code wraps a long paste (how the bridge types every message) in <pasted_content> tags."""
    return PASTED.sub(lambda m: m[2], text).strip() if "<pasted_content" in text else text


def edited_path(tool: ToolBlock) -> str:
    """The file a tool call writes (Claude's Edit/Write, Codex's file changes, Pi's and OpenCode's edit/write), else \"\"."""
    a = util.obj(tool["args"])
    if str(tool["name"]).lower() not in EDIT_TOOLS:
        return ""
    keys = ("file_path", "filePath", "notebook_path", "path", "Path", "TargetFile")
    p = next((v for k in keys if (v := a.get(k))), "")
    return str(p).split(", ")[0] if p else ""


def repo_root(path: str, cwd: str) -> str:
    """The git repo (a folder holding .git, a worktree's .git file too) a path is in, as a native path; "" for none."""
    if not path:
        return ""
    if util.WINDOWS and (m := re.match(r"^/([a-zA-Z])(/.*)?$", path)):  # MSYS /c/Users/... from a Bash tool
        path = f"{m[1].upper()}:{m[2] or '/'}"
    p = Path(cwd, os.path.expanduser(path))
    try:
        return next((str(d) for d in [p, *p.parents] if (d / ".git").exists()), "")
    except OSError:
        return ""


def name_from(text: str) -> str:
    """A chat's name from its first message, as Deck's Pi extension makes one (deploy/agents/pi-name.ts)."""
    line = " ".join(text.strip().split("\n")[0].split())
    if len(line) <= 40:
        return line
    cut = line[:40]
    return (cut[:cut.rindex(" ")] if cut.rfind(" ") > 20 else cut) + "…"


def shown_answer(v: Any) -> str:
    """An answer as its card shows it: the option, the options picked, the typed text, or Skipped."""
    if v is None:
        return "Skipped"
    if isinstance(v, dict):
        return str(util.obj(v).get("other", "")).strip()
    return ", ".join(map(str, util.arr(v))) if isinstance(v, list) else str(v)


def normalize_steps(raw: Any) -> list[StepItem]:
    """Step/todo payloads (agy update_steps, ACP plans, Claude's TodoWrite) as [{title, status}]."""
    out: list[StepItem] = []
    for it in map(util.obj, util.arr(raw)):
        title = str(it.get("title") or it.get("content") or it.get("step") or "").strip()
        status = str(it.get("status") or "pending").strip().lower()
        status = STEP_STATUS.get(status, status)
        if title:
            out.append({"title": title, "status": status if status in
                        ("pending", "in_progress", "done", "skipped", "failed") else "pending"})
    return out


class Bridge:
    def __init__(self, folder: str, session: str) -> None:
        self.session = session
        self.repo, self.edits = "", dict[str, int]()  # the repo the session's project follows, edits per repo
        d = Path(folder)
        d.mkdir(parents=True, exist_ok=True)
        self.out_path, self.in_path, self.state_path = (d / f"{session}{x}" for x in (".jsonl", ".in.jsonl", ".state"))
        prev = util.obj(util.read_json(self.state_path))  # the previous start's: its "resume" id continues on Restart
        # A chat's first start (or restored fresh from trash) reads every queued command from byte 0. A mid-swap start
        # resumes from the recorded byte offset so messages typed during the swap are delivered.
        first = not self.state_path.exists() or bool(prev.get("fresh"))
        in_size = self.in_path.stat().st_size if self.in_path.exists() else 0
        pos = prev.get("command_pos")
        self.command_pos = 0 if first else max(0, min(pos, in_size)) if isinstance(pos, int) else in_size
        self.command_seen = self.command_pos  # how far commands() has read (stop_asked)
        self.media = d / f"{session}.media"  # made when a reply first carries a file; kept across starts (a cache)
        self.out = open(self.out_path, "w", encoding="utf-8")  # a new log each start; the page sees "clear" first
        self.lock = threading.Lock()
        self.prev_resume = str(prev.get("resume") or "")
        self.started_before = bool(prev) and not prev.get("fresh")  # a chat of ours: no resume id is a new one
        # the session's own choices (/model, /effort, /mode): every start applies them, so Restart, /resume and /new
        # keep them
        self.prefs: Json = util.obj(prev.get("prefs"))
        self.status: Json = {"state": "working", "preview": "", "name": "", "resume": self.prev_resume,
                             "prefs": self.prefs}
        # Moved here from another host (session_move.py): {id, path} of a Codex rollout its index hasn't seen yet
        self.moved: Json = util.obj(prev.get("moved"))
        if self.moved:
            self.status["moved"] = self.moved
        self.closed = False  # the pane is gone: a restart's new bridge may already own the files
        self.switch_to: str | None = None  # Adapter.switch: main() restarts on that conversation ("" = a new one)
        self.waiting: list[tuple[str, str]] = []  # messages typed while it works, not yet taken in (user() drops them)
        self.clean = False  # --clean: no Deck stamp or context, the agent as it comes
        self.custom_bin = ""  # --bin: the agent's program under another name (rv-claude)
        self._was_working = False

    def clear_waiting(self, ids: set[str] | None = None) -> list[tuple[str, str]]:
        """Drop waiting messages (all, or those in ids) and emit Unqueued for each removed one."""
        with self.lock:
            if ids is None:
                removed, self.waiting = list(self.waiting), []
            else:
                removed = [w for w in self.waiting if w[0] in ids]
                self.waiting = [w for w in self.waiting if w[0] not in ids]
        for qid, _ in removed:
            self.emit(Unqueued(qid))
        return removed

    def emit(self, ev: ChatEvent) -> None:
        with self.lock:
            if not self.closed:
                self.out.write(encode(ev, round(time.time())) + "\n")
                self.out.flush()

    def new_log(self) -> None:
        """Start the log over (/resume, /new, a restart on new settings): the page starts over at "clear"."""
        with self.lock:
            self.waiting.clear()
            self.out.flush()
            self.out.close()
            self.out = open(self.out_path, "w", encoding="utf-8")
        self.emit(Clear(time.time_ns()))

    def save(self, **fields: Any) -> None:
        """The .state file: the session's state, preview, name (its tab title), and resume: the agent's own id for
        this conversation (session id, thread id, session file), so a Restart continues this one and not merely the
        folder's newest. Agent output and the command pump save together: the lock keeps their writes apart."""
        with self.lock:
            if "resume" in fields and fields["resume"] == self.status.get("resume"):
                del fields["resume"]  # unchanged (Pi reports it after every turn)
                if not fields:
                    return
            if "preview" in fields:
                fields["preview"] = " ".join(fields["preview"].split())[:160]
            self.status.update(fields)
            if not self.closed:
                with contextlib.suppress(PermissionError):  # still held by a reader: the next save writes it
                    util.write_atomic(self.state_path, json.dumps(self.status, ensure_ascii=False))

    def pref(self, **fields: Any) -> None:
        """Remember a choice (model, effort, mode) for this session's later starts."""
        self.prefs.update(fields)
        self.save(prefs=dict(self.prefs))

    def state(self, s: str, preview: str | None = None) -> None:
        self.emit(State(s))
        self.save(state=s, **({} if preview is None else {"preview": preview}))
        if s == "working":
            self._was_working = True
        elif self._was_working and s in ("your_turn", "idle"):
            self._was_working = False
            self.checkpoint()

    def checkpoint(self) -> None:
        """A turn-end Git checkpoint, when Settings → General → Advanced → Git turn checkpoints is on."""
        root = self.repo or os.getcwd()
        if not repo_root(root, os.getcwd()):
            return
        maybe_checkpoint: Callable[[str, str, int | None], Any] = cast(Any, deck_git).maybe_checkpoint_cwd

        def snap() -> None:
            with contextlib.suppress(OSError, RuntimeError, subprocess.SubprocessError):
                res = util.obj(maybe_checkpoint(root, self.session, None))
                if res:
                    self.emit(Checkpoint(res["ref"], res["turn"]))
        threading.Thread(target=snap, daemon=True).start()

    def user(self, text: str) -> None:
        raw = text  # as the agent got it, stamp and all: the page's debug mode shows it
        m = STAMP.match(text)  # sent from Deck: its stamp says when and from where (a resumed conversation's too)
        if m:
            text = text[m.end():]
        said = " ".join(text.split())
        with self.lock:
            self.waiting = [w for w in self.waiting if " ".join(w[1].split()) not in said]
        if not self.status["name"] and said and not said.startswith(("/", "[Deck]")):
            self.name(name_from(said))  # till the agent names it (Codex never does; OpenCode's titler can fail)
        ts = round(datetime.strptime(m[1], "%a %Y-%m-%d %H:%M %z").timestamp()) if m else None
        self.emit(User(text, raw if raw != text else None, ts, (m[2] or "") if m else None))
        agent = bool(m and AGENT_FROM.fullmatch(m[2] or ""))
        util.show(f"\n\x1b[1m> {f'[from {m and m[2]}, not the user] ' if agent else ''}{text}\x1b[0m\n")

    def hidden(self, why: str, text: Any) -> None:
        """Something the agent got that the chat doesn't show (a system reminder, hook output, a command's wrapper): the
        page shows it only in its debug mode (Settings → General → Advanced → Debug view)."""
        text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False, indent=1)
        if text.strip():
            self.emit(Hidden(why, text[:20000]))

    def delta(self, m: Any, i: Any, kind: str, d: str) -> None:
        if d:
            self.emit(Delta(m, i, kind, d))

    def msg(self, m: Any, blocks: list[Block], final: bool = True) -> None:
        """An assistant message (all its blocks so far). final: show it in the pane and take its text as the preview."""
        blocks = [x for x in blocks if x["kind"] in ("tool", "file", "steps") or x.get("text")]
        self.emit(Msg(m, blocks))
        if not final:
            return
        for x in blocks:
            if x["kind"] == "tool":
                self.follow_repo(x)
                util.show(f"\x1b[90m- {x['name']} {json.dumps(x['args'])[:100]}\x1b[0m\n")
            elif x["kind"] == "file":
                util.show(f"[{x['name']}]\n")
            elif x["kind"] == "text":
                util.show(f"\n{x['text']}\n")
        if text := next((x["text"] for x in reversed(blocks) if x["kind"] == "text"), ""):
            self.save(preview=text)

    def follow_repo(self, tool: ToolBlock) -> None:
        """The session's project follows the repo its agent edits files in (sessions mostly start in the work folder,
        and agents forget to tell Deck), so its main-page bar shows that project's page. Edits only: reading another
        repo's notes (infra's AGENTS.md at the start) is not working in it. Once it follows one, another takes two edits:
        a note recorded in another repo (infra's AGENTS.md) doesn't move it."""
        root = repo_root(edited_path(tool), os.getcwd())
        if not root:
            return
        self.edits[root] = self.edits.get(root, 0) + 1
        if root == self.repo or (self.repo and self.edits[root] < 2):
            return
        self.repo = root

        def put() -> None:
            req = urllib.request.Request(
                f"http://127.0.0.1:{os.environ.get('DECK_PORT', '8787')}"
                f"/api/sessions/{urllib.parse.quote(self.session)}/project",
                data=json.dumps({"folder": root}).encode(), method="PUT", headers={"Content-Type": "application/json"})
            # the server restarting, or the folder in no project: the next edit elsewhere tries again
            with contextlib.suppress(OSError):
                urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10).close()
        threading.Thread(target=put, daemon=True).start()

    def tool_end(self, id_: Any, out: Any, err: Any = False) -> None:
        self.emit(ToolEnd(id_, util.clip(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)),
                          bool(err)))

    def note(self, text: str, err: bool = False) -> None:
        self.emit(Note(text, err))

    def name(self, name: str | None) -> None:
        if name and name != self.status["name"]:
            self.emit(Name(name))
            self.save(name=name)

    def bar(self, *parts: Any, mode: str = "", orchestrator: bool = False) -> None:
        """The status bar's chips; mode (a permission mode) goes last, coloured like the terminal's."""
        self.emit(Status([str(p) for p in parts if p], mode or None, orchestrator or None))

    def steps(self, items: Any, *, msg_key: str = "") -> None:
        """A progress checklist (agy update_steps, ACP plans): the live checklist bar and, given msg_key, one checklist
        card in the turn, updated in place."""
        clean = normalize_steps(items)
        if msg_key and not clean:
            return
        self.emit(Steps(clean))
        if msg_key:
            self.msg(msg_key, [{"kind": "steps", "items": clean}], final=False)

    def ask(self, id_: AskId, title: str, options: list[str], *, multi: bool | None = None,
            other: bool | None = None, skip: bool | None = None) -> None:
        """A question card. multi: options toggle, then Submit; other: a box to type an answer; skip: a Skip button."""
        self.emit(Ask(id_, title, options, multi, other, skip))
        self.state("needs_you", title)

    def answered(self, id_: AskId, how: str = "", value: Any = False) -> None:
        """A card's question is done; how: what its card says when no choice was made here (default "Answered").
        value: the answer given through Deck (an option, a list, {"other": text}, None for Skip), which the card shows,
        so a reply typed in the message box shows on its card too, and every answer still shows after a reload."""
        choice = shown_answer(value) if value is not False else ""
        self.emit(Answered(id_, how or None, choice or None))

    def stop_asked(self) -> bool:
        """A Stop, Kill or Restart is waiting in the page's commands: a command held up (an agent's typing waiting
        for it to start) gives way, so the command after it is read. Reads the file, not the command loop it blocks."""
        recs, _ = util.tail_jsonl(self.in_path, self.command_seen)
        return any(r.get("t") in ("abort", "quit") for r in recs)

    def commands(self) -> Iterator[Command]:
        """Commands appended after this start (older ones were for the previous process)."""
        pos = self.command_pos
        while True:
            recs, new_pos = util.tail_jsonl(self.in_path, pos)
            if new_pos == pos:
                time.sleep(0.15)
                continue
            pos = self.command_seen = new_pos  # stop_asked looks past what this read
            for d in recs:
                if c := decode_command(d):
                    yield c
