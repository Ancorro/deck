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
from typing import Any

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
GOAL_SET = re.compile(r'A session-scoped Stop hook is now active with condition: "(.*?)"\. Briefly acknowledge', re.S)
STAMP = re.compile(r"\[(\w{3} \d{4}-\d\d-\d\d \d\d:\d\d [+-]\d{4})(?: · ([^\]]*))?\] ?")
AGENT_FROM = re.compile(r"agent in .+|another agent")
STEP_STATUS = {"completed": "done", "inprogress": "in_progress", "in-progress": "in_progress"}


def edited_path(tool: ToolBlock) -> str:
    if str(tool["name"]).lower() not in EDIT_TOOLS:
        return ""
    a = util.obj(tool["args"])
    keys = ("file_path", "filePath", "notebook_path", "path", "Path", "TargetFile")
    p = next((v for k in keys if (v := a.get(k))), "")
    return str(p).split(", ")[0] if p else ""


def repo_root(path: str, cwd: str) -> str:
    if not path:
        return ""
    if util.WINDOWS and (m := re.match(r"^/([a-zA-Z])(/.*)?$", path)):
        path = f"{m[1].upper()}:{m[2] or '/'}"
    p = Path(cwd, os.path.expanduser(path))
    try:
        return next((str(d) for d in [p, *p.parents] if (d / ".git").exists()), "")
    except OSError:
        return ""


_GENERIC_TITLES = frozenset({
    "brief conversation acknowledgment",
    "conversation acknowledgment",
    "initial greeting",
    "new chat",
    "untitled",
    "ok", "okay", "yes", "no", "hi", "hello", "hey", "thanks", "thank you", "got it", "k", "sure",
})


def _is_generic_title(text: str) -> bool:
    norm = re.sub(r"[.!?\s…]+$", "", " ".join(text.casefold().split()))
    return not norm or norm in _GENERIC_TITLES


def name_from(text: str) -> str:
    line = " ".join(text.strip().split("\n")[0].split())
    if len(line) <= 40:
        return line
    cut = line[:40]
    return (cut[:cut.rindex(" ")] if cut.rfind(" ") > 20 else cut) + "…"


def shown_answer(v: Any) -> str:
    if v is None:
        return "Skipped"
    if isinstance(v, dict):
        return str(util.obj(v).get("other", "")).strip()
    return ", ".join(map(str, util.arr(v))) if isinstance(v, list) else str(v)


def normalize_steps(raw: Any) -> list[StepItem]:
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
        self.repo, self.edits = "", dict[str, int]()
        d = Path(folder)
        d.mkdir(parents=True, exist_ok=True)
        self.out_path, self.in_path, self.state_path = (d / f"{session}{x}" for x in (".jsonl", ".in.jsonl", ".state"))
        prev = util.obj(util.read_json(self.state_path))
        first = not self.state_path.exists() or bool(prev.get("fresh"))
        in_size = self.in_path.stat().st_size if self.in_path.exists() else 0
        pos = prev.get("command_pos")
        self.command_pos = 0 if first else max(0, min(pos, in_size)) if isinstance(pos, int) else in_size

        self.out = open(self.out_path, "w", encoding="utf-8")
        self.lock = threading.Lock()
        self.prev_resume = str(prev.get("resume") or "")
        self.swap_note = str(prev.get("swap_note") or "")
        self.started_before = bool(prev) and not prev.get("fresh")
        self.prefs: Json = util.obj(prev.get("prefs"))
        self.status: Json = {"state": "working", "preview": "", "name": str(prev.get("name") or ""),
                             "resume": self.prev_resume, "prefs": self.prefs, "command_pos": self.command_pos}
        self.moved: Json = util.obj(prev.get("moved"))
        if self.moved:
            self.status["moved"] = self.moved
        self.closed = False
        self.switch_to: str | None = None
        self.waiting: list[tuple[str, str]] = []
        self.clean = False
        self.custom_bin = ""
        self.take_checkpoint: Callable[[str, str], Any] | None = None
        self._was_working = False

    def clear_waiting(self, ids: set[str] | None = None) -> list[tuple[str, str]]:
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
        with self.lock:
            self.waiting.clear()
            self.out.flush()
            self.out.close()
            self.out = open(self.out_path, "w", encoding="utf-8")
        self.emit(Clear(time.time_ns()))

    def save(self, **fields: Any) -> None:
        with self.lock:
            if "resume" in fields and fields["resume"] == self.status.get("resume"):
                del fields["resume"]
                if not fields:
                    return
            if "preview" in fields:
                fields["preview"] = " ".join(fields["preview"].split())[:160]
            self.status.update(fields)
            if not self.closed:
                with contextlib.suppress(PermissionError):
                    util.write_atomic(self.state_path, json.dumps(self.status, ensure_ascii=False))

    def pref(self, **fields: Any) -> None:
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
        root, take = self.repo or os.getcwd(), self.take_checkpoint
        if take is None or not repo_root(root, os.getcwd()):
            return

        def snap() -> None:
            with contextlib.suppress(OSError, RuntimeError, subprocess.SubprocessError):
                res = util.obj(take(root, self.session))
                if res:
                    self.emit(Checkpoint(res["ref"], res["turn"]))
        threading.Thread(target=snap, daemon=True).start()

    def user(self, text: str) -> None:
        raw = text
        m = STAMP.match(text)
        if m:
            text = text[m.end():]
        text = re.sub(r"\n\n\[Deck: attached note[^\]]*\]\n[\s\S]*?\n\[/Deck: attached note\]", "", text)
        said = " ".join(text.split())
        with self.lock:
            for i, (_, pending) in enumerate(self.waiting):
                if " ".join(pending.split()) == said:
                    self.waiting.pop(i)
                    break
        cur_name = str(self.status["name"] or "")
        if ((not cur_name or _is_generic_title(cur_name)) and said
                and not said.startswith(("/", "[Deck]")) and not _is_generic_title(said)):
            self.name(name_from(said))
        ts = round(datetime.strptime(m[1], "%a %Y-%m-%d %H:%M %z").timestamp()) if m else None
        self.emit(User(text, raw if raw != text else None, ts, (m[2] or "") if m else None))
        agent = bool(m and AGENT_FROM.fullmatch(m[2] or ""))
        util.show(f"\n\x1b[1m> {f'[from {m and m[2]}, not the user] ' if agent else ''}{text}\x1b[0m\n")

    def hidden(self, why: str, text: Any) -> None:
        text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False, indent=1)
        if text.strip():
            self.emit(Hidden(why, text[:20000]))

    def delta(self, m: Any, i: Any, kind: str, d: str) -> None:
        if d:
            self.emit(Delta(m, i, kind, d))

    def msg(self, m: Any, blocks: list[Block], final: bool = True) -> None:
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
            with contextlib.suppress(OSError):
                urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10).close()
        threading.Thread(target=put, daemon=True).start()

    def tool_end(self, id_: Any, out: Any, err: Any = False) -> None:
        self.emit(ToolEnd(id_, util.clip(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)),
                          bool(err)))

    def note(self, text: str, err: bool = False) -> None:
        self.emit(Note(text, err))

    def name(self, name: str | None) -> None:
        cur = str(self.status["name"] or "")
        if name and name != cur:
            if cur and not _is_generic_title(cur) and _is_generic_title(name):
                return
            self.emit(Name(name))
            self.save(name=name)

    def bar(self, *parts: Any, mode: str = "", orchestrator: bool = False) -> None:
        self.emit(Status([str(p) for p in parts if p], mode or None, orchestrator or None))

    def steps(self, items: Any, *, msg_key: str = "") -> None:
        clean = normalize_steps(items)
        if msg_key and not clean:
            return
        self.emit(Steps(clean))
        if msg_key:
            self.msg(msg_key, [{"kind": "steps", "items": clean}], final=False)

    def ask(self, id_: AskId, title: str, options: list[str], *, multi: bool | None = None,
            other: bool | None = None, skip: bool | None = None, hints: list[str] | None = None) -> None:
        self.emit(Ask(id_, title, options, multi, other, skip, hints))
        self.state("needs_you", title)

    def answered(self, id_: AskId, how: str = "", value: Any = False) -> None:
        choice = shown_answer(value) if value is not False else ""
        self.emit(Answered(id_, how or None, choice or None))

    def commands(self) -> Iterator[Command]:
        pos = self.command_pos
        while True:
            recs, new_pos = util.tail_jsonl(self.in_path, pos)
            if new_pos == pos:
                time.sleep(0.15)
                continue
            pos = self.command_pos = new_pos
            self.save(command_pos=pos)
            for d in recs:
                if c := decode_command(d):
                    yield c
