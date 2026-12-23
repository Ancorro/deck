import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import util
from .acp import NativeModeAcp
from .bridge import Bridge
from .protocol import Json

_LOCAL_CMD_RE = re.compile(r"<local-command-(?:stdout|stderr)>(.*?)</local-command-(?:stdout|stderr)>", re.S)
_VERSION_RE = re.compile(r"(\d+(?:\.\d+)+)")
_TRANSCRIPT_TAIL = 131072
_MODEL_ID_RE = re.compile(r"claude-[a-z]+-\d+(?:-\d+)*(?:\[1m\])?")


def _parse_version(text: str) -> tuple[int, ...] | None:
    m = _VERSION_RE.search(text)
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def _cli_version(exe: Path) -> tuple[int, ...] | None:
    try:
        out = util.run_text([str(exe), "--version"], timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    return _parse_version(out)


def _native_claude_bin() -> Path | None:
    name = "claude.exe" if util.WINDOWS else "claude"
    local = Path.home() / ".local" / "bin" / name
    if local.is_file():
        return local
    found = shutil.which("claude")
    if found and (not util.WINDOWS or not found.lower().endswith((".cmd", ".bat"))):
        p = Path(found)
        if p.is_file():
            return p
    return None


def _acp_pkg_from_entry(entry: Path) -> tuple[Path | None, tuple[int, ...]]:
    exe_name = "claude.exe" if util.WINDOWS else "claude"
    if (beside := entry.parent / exe_name).is_file():
        return beside, (0,)
    pkg_dir: Path | None = None
    pkg_json: Json = {}
    for parent in entry.parents[:4]:
        pj = parent / "package.json"
        if pj.is_file():
            data = util.obj(util.read_json(pj))
            if data.get("name") == "@agentclientprotocol/claude-agent-acp" or "minimumClaudeCodeVersion" in data:
                pkg_dir, pkg_json = parent, data
                break
    if pkg_dir is None:
        return None, (0,)
    min_ver = _parse_version(str(pkg_json.get("minimumClaudeCodeVersion") or "")) or (0,)
    sdk_dir = pkg_dir / "node_modules" / "@anthropic-ai"
    if sdk_dir.is_dir():
        for cand in sorted(sdk_dir.glob(f"claude-agent-sdk-*/{exe_name}")):
            if cand.is_file():
                return cand, min_ver
    return None, min_ver


_ACP_ENTRY_REL = Path("node_modules") / "@agentclientprotocol" / "claude-agent-acp" / "dist" / "index.js"


def _path_acp_entry(cand: Path) -> Path | None:
    if not cand.is_file():
        return None
    if util.WINDOWS and cand.suffix.lower() == ".cmd":
        resolved = util._resolve_cmd_shim(str(cand))
        js = next((a for a in reversed(resolved) if a.lower().endswith((".js", ".mjs", ".cjs"))), "")
        return Path(js) if js else None
    return cand


def _fallback_acp_entries() -> list[Path]:
    if util.WINDOWS:
        roots = [*(Path(a) / "npm" for a in (os.environ.get("APPDATA"),) if a), Path.home() / "AppData" / "Roaming" / "npm"]
        names: tuple[str, ...] = ("claude-agent-acp.cmd", "claude-agent-acp.exe", "claude-agent-acp")
    else:
        roots = [Path.home() / ".local" / "lib", Path("/usr/local/lib"), Path("/usr/lib")]
        names = ("claude-agent-acp",)
    entries = [root / _ACP_ENTRY_REL for root in roots]
    for raw_dir in os.environ.get("PATH", "").split(os.pathsep):
        if raw_dir:
            entries.extend(p for name in names if (p := _path_acp_entry(Path(raw_dir) / name)))
    return entries


def _bundled_claude_info(acp_argv: list[str]) -> tuple[Path | None, tuple[int, ...]]:
    target = next((a for a in reversed(acp_argv) if a.lower().endswith((".js", ".mjs", ".cjs"))), acp_argv[-1])
    candidates: list[Path] = []
    if os.sep in target or (os.altsep and os.altsep in target):
        candidates.append(Path(target))
    elif target == "claude-agent-acp":
        candidates.extend(_fallback_acp_entries())
    seen: set[Path] = set()
    for cand in candidates:
        try:
            entry = cand.resolve()
        except OSError:
            continue
        if entry in seen:
            continue
        seen.add(entry)
        bundled, min_ver = _acp_pkg_from_entry(entry)
        if bundled is not None:
            return bundled, min_ver
    return None, (0,)


def _newer_native_claude(acp_argv: list[str]) -> str | None:
    native = _native_claude_bin()
    if native is None:
        return None
    bundled, min_ver = _bundled_claude_info(acp_argv)
    if bundled is None:
        return None
    try:
        if native.resolve() == bundled.resolve():
            return None
    except OSError:
        pass
    native_ver = _cli_version(native)
    if native_ver is None or native_ver < min_ver:
        return None
    bundled_ver = _cli_version(bundled)
    if bundled_ver is not None and native_ver <= bundled_ver:
        return None
    return str(native)


def _goal_from_record(ev: Json) -> tuple[bool, Any]:
    etype = ev.get("type")
    if etype == "attachment":
        a = util.obj(ev.get("attachment"))
        if a.get("type") == "goal_status":
            cond = str(a.get("condition") or "")
            return True, ({"objective": cond, "status": "complete"} if a.get("met") else cond)
    elif etype == "active_goal":
        val = ev.get("value")
        return True, ({"objective": "", "status": "complete"} if val is None else str(util.obj(val).get("condition") or ""))
    elif etype == "system" and ev.get("subtype") == "local_command":
        raw = str(ev.get("content") or "")
        m = _LOCAL_CMD_RE.search(raw)
        text = (m.group(1) if m else raw).strip()
        if text.startswith(("Goal cleared", "No goal set")):
            return True, ""
    return False, None

CLAUDE_SESSION_VARS = (
    "CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_PID", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN",
    "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_EFFORT", "CLAUDE_CODE_EXECPATH",
)


class Claude(NativeModeAcp):
    YOLO = "--dangerously-skip-permissions"
    YOLO_MODE = "bypassPermissions"
    DEFAULT_LABEL = "Claude"
    QUOTA_CACHE = ".claude-limits.json"
    REQUIRE_FORK_CAP = False
    ASK_MODE = "default"
    MODES = (
        ("Ask before tools", "default"),
        ("Accept edits", "acceptEdits"),
        ("Auto", "auto"),
        ("Plan", "plan"),
        ("Skip permissions (YOLO)", "bypassPermissions"),
    )
    MODE_ALIASES = {
        "ask": "default", "manual": "default", "accept-edits": "acceptEdits", "acceptedits": "acceptEdits",
        "edits": "acceptEdits", "yolo": "bypassPermissions", "bypass": "bypassPermissions",
        "bypasspermissions": "bypassPermissions",
    }

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str) -> None:
        super().__init__(b, args, resume, cwd)
        self.spawn()

    def _config_dir(self) -> Path:
        if raw := os.environ.get("CLAUDE_CONFIG_DIR"):
            return Path(os.path.expanduser(raw))
        if self.b.custom_bin == "rv-claude":
            return Path.home() / ".config" / "rv-claude" / "home"
        return Path.home() / ".claude"

    def _spawn_env(self, acp_argv: list[str]) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in CLAUDE_SESSION_VARS}
        if self.b.custom_bin:
            env["CLAUDE_CODE_EXECUTABLE"] = self._custom_bin_path()
            if self.b.custom_bin == "rv-claude" and not env.get("CLAUDE_CONFIG_DIR"):
                env["CLAUDE_CONFIG_DIR"] = str(self._config_dir())
        elif not env.get("CLAUDE_CODE_EXECUTABLE") and (newer := _newer_native_claude(acp_argv)):
            env["CLAUDE_CODE_EXECUTABLE"] = newer
        return env

    def spawn(self) -> None:
        acp_argv = util.resolve("claude-agent-acp")
        self.start([*acp_argv, *self.args], env=self._spawn_env(acp_argv))

    def slash_model(self, arg: str) -> None:
        if _MODEL_ID_RE.fullmatch(arg.strip()):
            self.set_model(arg.strip())
            return
        super().slash_model(arg)

    def _change_goal(self, arg: str, word: str) -> None:
        if word in ("clear", "stop"):
            self.set_goal("")
            if self.busy:
                self._goal_request("clear", lambda _: self.b.note("Goal cleared"))
            else:
                self._send_prompt("/goal clear", show_user=False)
        else:
            self.set_goal(arg)
            if self.busy:
                self._goal_request("set", lambda _: None, objective=arg)
            else:
                self._send_prompt(f"/goal {arg}", show_user=False)

    def _after_turn(self) -> None:
        super()._after_turn()
        if self.goal and self.session_id:
            self._sync_goal_from_transcript()

    def _transcript_path(self) -> Path | None:
        projects = self._config_dir() / "projects"
        direct = projects / util.project_slug(self.cwd, "claude") / f"{self.session_id}.jsonl"
        if direct.is_file():
            return direct
        found = sorted(projects.glob(f"*/{self.session_id}.jsonl"), key=lambda f: f.stat().st_mtime)
        return found[-1] if found else None

    def _sync_goal_from_transcript(self) -> None:
        path = self._transcript_path()
        if path is None:
            return
        try:
            with open(path, "rb") as fh:
                size = fh.seek(0, 2)
                fh.seek(max(0, size - _TRANSCRIPT_TAIL))
                chunk = fh.read()
        except OSError:
            return
        for raw in reversed(list(util.loads(chunk.splitlines()))):
            found, payload = _goal_from_record(util.obj(raw))
            if found:
                self.set_goal(payload)
                return
