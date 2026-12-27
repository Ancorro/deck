"""What each agent supports: its name, models, effort levels and how Deck passes it context."""
import re
from dataclasses import dataclass
from typing import Any, Literal, cast, get_args

AgentKind = Literal["claude", "codex", "opencode", "pi", "agy", "acp"]
ContextVia = Literal["deck-context", "append", "env"]
RenameVia = Literal["bridge", "transcript", "none"]


@dataclass(frozen=True, slots=True)
class AgentSpec:
    id: AgentKind
    name: str
    glyph: str
    context: ContextVia
    yolo: tuple[str, ...] = ()
    efforts: tuple[str, ...] = ()
    effort_flag: tuple[str, ...] = ()
    model_list: tuple[str, ...] = ()
    model_hint: str = ""
    bins: tuple[str, ...] = ()
    rename: RenameVia = "none"
    movable: bool = False
    computer_home: bool = False
    writable_root: tuple[str, ...] = ()
    launch_bin: str = ""

    def effort_args(self, level: str) -> list[str]:
        return [a.format(level) for a in self.effort_flag]

    def client(self) -> dict[str, Any]:
        row: dict[str, Any] = {"id": self.id, "name": self.name, "glyph": self.glyph}
        if self.efforts:
            row["effort"] = list(self.efforts)
        if self.model_hint:
            row["modelHint"] = self.model_hint
        if not self.yolo:
            row["noYolo"] = True
        if self.id == "acp":
            row["noModelList"] = True
        return row


EFFORTS_5 = ("low", "medium", "high", "xhigh", "max")
CLAUDE_MODELS = (
    "fable", "opus", "sonnet", "haiku",
    "claude-fable-5-2", "claude-fable-5-1", "claude-fable-5",
    "claude-opus-5-6", "claude-opus-5-5", "claude-opus-5", "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-6",
    "claude-sonnet-5-6", "claude-sonnet-5-5", "claude-sonnet-5", "claude-sonnet-4-6",
    "claude-haiku-5-5", "claude-haiku-4-5",
)
SPECS: dict[AgentKind, AgentSpec] = {s.id: s for s in (
    AgentSpec("claude", "Claude", "✳", "deck-context", yolo=("--dangerously-skip-permissions",), efforts=EFFORTS_5,
              effort_flag=("--effort", "{}"),
              bins=(".local/bin/claude", ".local/bin/claude.exe"),
              rename="bridge", movable=True, computer_home=True, launch_bin="claude-agent-acp"),
    AgentSpec("codex", "Codex", "❖", "deck-context", yolo=("--dangerously-bypass-approvals-and-sandbox",),
              efforts=("low", "medium", "high", "xhigh", "max", "ultra", "persistent"), effort_flag=("--effort", "{}"),
              bins=(".local/bin/codex", "AppData/Roaming/npm/codex.cmd"), rename="bridge", movable=True,
              writable_root=("-c", "sandbox_workspace_write.writable_roots=[{}]"), launch_bin="codex-acp"),
    AgentSpec("opencode", "OpenCode", "▣", "env", yolo=("--auto",), model_list=("models",), model_hint="provider/model",
              bins=(".local/bin/opencode", ".opencode/bin/opencode"), rename="bridge", movable=True),
    AgentSpec("pi", "Pi", "π", "append", efforts=("off", "minimal", "low", "medium", "high", "xhigh", "max"),
              effort_flag=("--thinking", "{}"), model_list=("--list-models",),
              bins=(".local/bin/pi", ".pi/agent/bin/pi", ".pi/agent/bin/pi.cmd"), rename="bridge", movable=True),
    AgentSpec("agy", "Gemini", "✦", "deck-context", yolo=("--dangerously-skip-permissions",), efforts=EFFORTS_5,
              effort_flag=("--effort", "{}"), model_list=("models",), model_hint="agy"),
    AgentSpec("acp", "ACP", "◈", "deck-context", yolo=("--yolo",)),
)}
AGENTS: tuple[AgentKind, ...] = get_args(AgentKind)
TYPES = ("shell", *AGENTS)
MODEL_ROWS = (*AGENTS, "computer")
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+~-]{0,255}")


def spec(kind: object) -> AgentSpec | None:
    return SPECS.get(cast(AgentKind, kind)) if isinstance(kind, str) else None


def valid_model(kind: object, model: object) -> bool:
    return kind in MODEL_ROWS and isinstance(model, str) and bool(MODEL_ID.fullmatch(model))


def client_specs() -> list[dict[str, Any]]:
    return [s.client() for s in SPECS.values()]
