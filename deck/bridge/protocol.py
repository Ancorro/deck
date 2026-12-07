"""The chat's wire protocol: commands the page appends to <session>.in.jsonl and events the bridge writes to
<session>.jsonl (see the package docstring). JSON is decoded once (decode_command) and encoded once (encode);
everything in between is these types."""
import dataclasses
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar, Literal, NotRequired, TypedDict

type Json = dict[str, Any]  # a record in an agent's own protocol
type AskId = str | int  # a question card's id, sent back by the page as it got it


# ---- message blocks (inside a msg event) ----

class TextBlock(TypedDict):
    kind: Literal["text", "think"]
    text: str


class ToolBlock(TypedDict):
    kind: Literal["tool"]
    id: Any
    name: Any
    args: Any


class StepItem(TypedDict):
    title: str
    status: str


class StepsBlock(TypedDict):
    kind: Literal["steps"]
    items: list[StepItem]


class FileBlock(TypedDict):
    kind: Literal["file"]
    name: str
    mime: str
    size: int
    file: NotRequired[str]
    err: NotRequired[str]


type Block = TextBlock | ToolBlock | StepsBlock | FileBlock


def text_block(text: str, kind: Literal["text", "think"] = "text") -> TextBlock:
    return {"kind": kind, "text": text}


def tool_block(id_: Any, name: Any, args: Any) -> ToolBlock:
    return {"kind": "tool", "id": id_, "name": name, "args": args}


# ---- commands (page -> bridge) ----

@dataclass(frozen=True, slots=True)
class Say:
    t: ClassVar[Literal["say"]] = "say"
    text: str
    src: str = ""  # who sent it ("from": the stamp's source)
    now: bool = False  # steer at once instead of waiting for the turn to end


@dataclass(frozen=True, slots=True)
class Abort:
    t: ClassVar[Literal["abort"]] = "abort"


@dataclass(frozen=True, slots=True)
class Quit:
    t: ClassVar[Literal["quit"]] = "quit"
    pid: int | None = None  # the bridge it is for: a restart's new bridge ignores the old one's


@dataclass(frozen=True, slots=True)
class Answer:
    t: ClassVar[Literal["answer"]] = "answer"
    id: AskId
    value: Any = None  # a label, a list of labels, {"other": text}, or None for Skip


@dataclass(frozen=True, slots=True)
class SendNow:
    t: ClassVar[Literal["sendnow"]] = "sendnow"


@dataclass(frozen=True, slots=True)
class Unhold:
    t: ClassVar[Literal["unhold"]] = "unhold"


@dataclass(frozen=True, slots=True)
class Menu:
    t: ClassVar[Literal["menu"]] = "menu"
    text: str
    rid: str


@dataclass(frozen=True, slots=True)
class BtwAbort:
    t: ClassVar[Literal["btw_abort"]] = "btw_abort"
    id: str


@dataclass(frozen=True, slots=True)
class BtwDismiss:
    t: ClassVar[Literal["btw_dismiss"]] = "btw_dismiss"
    id: str


@dataclass(frozen=True, slots=True)
class Rename:
    t: ClassVar[Literal["rename"]] = "rename"
    title: str


type Command = Say | Abort | Quit | Answer | SendNow | Unhold | Menu | BtwAbort | BtwDismiss | Rename


def _s(d: Json, k: str) -> str:
    return str(d.get(k) or "")


def _pid(d: Json) -> int | None:
    p = d.get("pid")
    return None if p is None else int(p)


def _aid(d: Json) -> AskId:
    v = d.get("id")
    return v if isinstance(v, (str, int)) else _s(d, "id")


_DECODERS: dict[str, Callable[[Json], Command]] = {
    "say": lambda d: Say(_s(d, "text"), _s(d, "from"), bool(d.get("now"))),
    "abort": lambda _: Abort(),
    "quit": lambda d: Quit(_pid(d)),
    "answer": lambda d: Answer(_aid(d), d.get("value")),
    "sendnow": lambda _: SendNow(),
    "unhold": lambda _: Unhold(),
    "menu": lambda d: Menu(_s(d, "text"), _s(d, "rid")),
    "btw_abort": lambda d: BtwAbort(_s(d, "id")),
    "btw_dismiss": lambda d: BtwDismiss(_s(d, "id")),
    "rename": lambda d: Rename(_s(d, "title")),
}


def decode_command(d: Json) -> Command | None:
    """A line of <session>.in.jsonl; None for anything else."""
    fn = _DECODERS.get(_s(d, "t"))
    return fn(d) if fn else None


# ---- events (bridge -> page) ----
# encode() writes "t" first, then the fields in order; a field whose default is None is left out while None.

@dataclass(frozen=True, slots=True)
class Clear:
    T: ClassVar[Literal["clear"]] = "clear"
    log: int | None = None  # this log's id: a page reconnecting to the same one carries on


@dataclass(frozen=True, slots=True)
class User:
    T: ClassVar[Literal["user"]] = "user"
    text: str
    raw: str | None = None  # as the agent got it, stamp and all (debug view)
    ts: int | None = None
    from_: str | None = None


@dataclass(frozen=True, slots=True)
class Hidden:
    T: ClassVar[Literal["hidden"]] = "hidden"
    why: str
    text: str


@dataclass(frozen=True, slots=True)
class Delta:
    T: ClassVar[Literal["delta"]] = "delta"
    m: Any
    i: Any
    kind: str
    d: str


@dataclass(frozen=True, slots=True)
class Msg:
    T: ClassVar[Literal["msg"]] = "msg"
    m: Any
    blocks: list[Block]


@dataclass(frozen=True, slots=True)
class ToolEnd:
    T: ClassVar[Literal["tool_end"]] = "tool_end"
    id: Any
    out: str
    err: bool


@dataclass(frozen=True, slots=True)
class State:
    T: ClassVar[Literal["state"]] = "state"
    s: str


@dataclass(frozen=True, slots=True)
class Note:
    T: ClassVar[Literal["note"]] = "note"
    text: str
    err: bool = False


@dataclass(frozen=True, slots=True)
class Name:
    T: ClassVar[Literal["name"]] = "name"
    text: str


@dataclass(frozen=True, slots=True)
class Status:
    T: ClassVar[Literal["status"]] = "status"
    parts: list[str]
    mode: str | None = None
    orchestrator: bool | None = None


@dataclass(frozen=True, slots=True)
class Steps:
    T: ClassVar[Literal["steps"]] = "steps"
    items: list[StepItem]


@dataclass(frozen=True, slots=True)
class Ask:
    T: ClassVar[Literal["ask"]] = "ask"
    id: AskId
    title: str
    options: list[str]
    multi: bool | None = None
    other: bool | None = None
    skip: bool | None = None


@dataclass(frozen=True, slots=True)
class Answered:
    T: ClassVar[Literal["answered"]] = "answered"
    id: AskId
    how: str | None = None
    choice: str | None = None


@dataclass(frozen=True, slots=True)
class Queued:
    T: ClassVar[Literal["queued"]] = "queued"
    id: str
    text: str
    keys: list[str]
    from_: str | None = None


@dataclass(frozen=True, slots=True)
class Unqueued:
    T: ClassVar[Literal["unqueued"]] = "unqueued"
    id: str


@dataclass(frozen=True, slots=True)
class Btw:
    T: ClassVar[Literal["btw"]] = "btw"
    id: str
    q: str | None = None
    status: Literal["working", "done", "error"] = "working"
    text: str = ""


@dataclass(frozen=True, slots=True)
class BtwDelta:
    T: ClassVar[Literal["btw_delta"]] = "btw_delta"
    id: str
    d: str


@dataclass(frozen=True, slots=True)
class BtwGone:
    T: ClassVar[Literal["btw_dismiss"]] = "btw_dismiss"
    id: str


@dataclass(frozen=True, slots=True)
class Checkpoint:
    T: ClassVar[Literal["checkpoint"]] = "checkpoint"
    ref: Any
    turn: Any


@dataclass(frozen=True, slots=True)
class MenuReply:
    """The answer to a Menu command: the options of a pick() (answered by id), or none (with why)."""
    T: ClassVar[Literal["menu"]] = "menu"
    rid: str
    id: str | None = None
    title: str | None = None
    options: list[str] = dataclasses.field(default_factory=list[str])
    message: str | None = None


type ChatEvent = (Clear | User | Hidden | Delta | Msg | ToolEnd | State | Note | Name | Status | Steps | Ask | Answered
                  | Queued | Unqueued | Btw | BtwDelta | BtwGone | Checkpoint | MenuReply)


def encode(ev: ChatEvent, ts: int) -> str:
    """One line of <session>.jsonl; ts (when it happened) unless the event has its own."""
    out: Json = {"t": ev.T}
    for f in dataclasses.fields(ev):
        v = getattr(ev, f.name)
        if v is not None or f.default is not None:
            out[f.name.rstrip("_")] = v
    out.setdefault("ts", ts)
    return json.dumps(out, ensure_ascii=False)
