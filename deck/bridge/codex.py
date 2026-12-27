import importlib
import json
import os
import re
import shutil
import subprocess
import time
import tomllib
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, cast, override

from . import util
from .acp import NativeModeAcp
from .bridge import Bridge
from .protocol import Json, Say


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    @override
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


_ACP_PKG = ("@agentclientprotocol", "codex-acp")
_CODEX_JS = Path("node_modules") / "@openai" / "codex" / "bin" / "codex.js"


def _codex_acp_pkg(acp_argv: list[str]) -> Path | None:
    """The codex-acp package dir behind `acp_argv` (symlink, Windows node+js, or a global npm root)."""
    target = next((a for a in reversed(acp_argv) if a.lower().endswith((".js", ".mjs", ".cjs"))),
                  acp_argv[-1] if acp_argv else "")
    cands = [Path(target)] if target and (os.sep in target or (os.altsep and os.altsep in target)) else []
    roots = ([Path(a) / "npm" for a in (os.environ.get("APPDATA"),) if a] + [Path.home() / "AppData" / "Roaming" / "npm"]
             if util.WINDOWS else [Path.home() / ".local" / "lib", Path("/usr/local/lib"), Path("/usr/lib")])
    cands += [r / "node_modules" / _ACP_PKG[0] / _ACP_PKG[1] / "package.json" for r in roots]
    for cand in cands:
        try:
            entry = cand.resolve()
        except OSError:
            continue
        for parent in [entry, *entry.parents][:5]:
            if (parent / "package.json").is_file() and \
                    util.obj(util.read_json(parent / "package.json")).get("name") == "/".join(_ACP_PKG):
                return parent
    return None


def _bundled_codex(acp_argv: list[str]) -> Path | None:
    """The codex.js codex-acp runs without CODEX_PATH: Node's require.resolve from its package dir."""
    pkg = _codex_acp_pkg(acp_argv)
    if pkg is None:
        return None
    return next((js for d in [pkg, *pkg.parents] if (js := d / _CODEX_JS).is_file()), None)


def _codex_version(argv: list[str]) -> tuple[int, ...] | None:
    """npm installs: read package.json (no process start, which can pass 3 s on a loaded small VM)."""
    try:
        js = Path(argv[-1]).resolve()
    except OSError:
        js = Path(argv[-1])
    if js.name == "codex.js":
        data = util.obj(util.read_json(js.parent.parent / "package.json"))
        if data.get("name") == "@openai/codex" and (ver := util.parse_version(str(data.get("version") or ""))):
            return ver
    if js.suffix.lower() in (".js", ".mjs", ".cjs") and len(argv) == 1:
        argv = [shutil.which("node") or "node", str(js)]
    return util.cli_version(argv, timeout=10)


def _codex_min_version(pkg: Path | None) -> tuple[int, ...] | None:
    if pkg is None:
        return None
    data = util.obj(util.read_json(pkg / "package.json"))
    return util.parse_version(str(data.get("minimumCodexVersion") or ""))


def _newer_native_codex(acp_argv: list[str]) -> str | None:
    """Native codex (PATH or ~/.local/bin) when it is newer than the copy bundled with codex-acp."""
    native = importlib.import_module("..agents.agent_programs", __package__).find_binary("codex")
    pkg = _codex_acp_pkg(acp_argv)
    bundled = _bundled_codex(acp_argv)
    if not native or bundled is None:
        return None
    argv = util.exe_argv(native)
    try:
        if Path(argv[-1]).resolve() == bundled.resolve():
            return None
    except OSError:
        pass
    native_ver = _codex_version(argv)
    bundled_ver = _codex_version([str(bundled)])
    min_ver = _codex_min_version(pkg)
    if native_ver is None or (bundled_ver is not None and native_ver <= bundled_ver):
        return None
    if min_ver is not None and native_ver < min_ver:
        return None
    return native


def chat_codex_argv() -> list[str]:
    """argv of the codex binary Deck's Codex chats run (CODEX_PATH, newer native, or codex-acp's own copy)."""
    if raw := os.environ.get("CODEX_PATH"):
        return util.exe_argv(raw)
    try:
        acp_argv = util.resolve("codex-acp")
    except SystemExit:
        acp_argv = []
    if newer := _newer_native_codex(acp_argv):
        return util.exe_argv(newer)
    if bundled := _bundled_codex(acp_argv):
        return [shutil.which("node") or "node", str(bundled)]
    return util.resolve("codex")


_live_models_cache: tuple[float, Json] | None = None
_LIVE_MODELS_TTL = 1800.0


def live_models(args: list[str]) -> Json | None:
    global _live_models_cache
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        config_path = home / "config.toml"
        config = tomllib.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
        if (config.get("model_provider", "openai") != "openai" or config.get("profile") or
                any("model_provider" in a or a in ("--profile", "-p") or a.startswith("--profile=") for a in args)):
            return None
        if _live_models_cache is not None and time.monotonic() - _live_models_cache[0] < _LIVE_MODELS_TTL:
            return _live_models_cache[1]
        auth = util.obj(json.loads((home / "auth.json").read_text(encoding="utf-8")))
        if auth.get("auth_mode") != "chatgpt":
            return None
        tokens = util.obj(auth["tokens"])
        token = str(tokens["access_token"])
        version = util.run_text([*chat_codex_argv(), "--version"], timeout=10, check=True).strip().split()[-1]
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-zA-Z0-9.\-]+)?", version):
            return None
        url = "https://chatgpt.com/backend-api/codex/models?" + urllib.parse.urlencode({"client_version": version})
        headers = {"Authorization": "Bearer " + token}
        if acct := tokens.get("account_id"):
            headers["ChatGPT-Account-Id"] = str(acct)
        with urllib.request.build_opener(_NoRedirect()).open(urllib.request.Request(url, headers=headers), timeout=10) as r:
            data = util.obj(json.load(r))
        models = [{"model": m["slug"], "displayName": m.get("display_name") or m["slug"],
                   "supportedReasoningEfforts": [{"reasoningEffort": x["effort"]}
                                                 for x in map(util.obj, util.arr(m.get("supported_reasoning_levels")))
                                                 if x.get("effort")]}
                  for m in map(util.obj, util.arr(data.get("models"))) if m.get("visibility") == "list" and m.get("slug")]
        res: Json | None = {"data": models} if models else None
        if res is not None:
            _live_models_cache = (time.monotonic(), res)
        return res
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, subprocess.SubprocessError):
        return None


def _merge_config(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge_config(out[k], cast(dict[str, Any], v))
        else:
            out[k] = v
    return out


class Codex(NativeModeAcp):
    YOLO = "--dangerously-bypass-approvals-and-sandbox"
    YOLO_MODE = "agent-full-access"
    DEFAULT_LABEL = "Codex"
    QUOTA_CACHE = ".codex-limits.json"
    REQUIRE_FORK_CAP = False
    ASK_MODE = "workspace-write"
    CLIENT_CAPS: Json = {
        "fs": {"readTextFile": True, "writeTextFile": True},
        "elicitation": {"form": {}},
        "_meta": {
            "terminal_output_delta": True,
            "jetbrains": {"air": {"version": 1, "capabilities": []}},
        },
    }
    MODES = (
        ("Read-only (ask)", "read-only"),
        ("Workspace write (ask)", "workspace-write"),
        ("Auto review", "agent"),
        ("Skip permissions (YOLO)", "agent-full-access"),
    )
    MODE_ALIASES = {
        "ask": "workspace-write", "default": "workspace-write", "auto": "agent", "plan": "read-only",
        "readonly": "read-only", "yolo": "agent-full-access", "bypass": "agent-full-access",
        "bypasspermissions": "agent-full-access", "danger-full-access": "agent-full-access",
    }

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str) -> None:
        super().__init__(b, args, resume, cwd)
        self._goal_objective = ""
        self.spawn()

    def _spawn_env(self, acp_argv: list[str]) -> dict[str, str] | None:
        overrides: dict[str, Any] = {}
        kept: list[str] = []
        i = 0
        while i < len(self.args):
            if self.args[i] == "-c" and i + 1 < len(self.args):
                try:
                    overrides = _merge_config(overrides, tomllib.loads(self.args[i + 1]))
                except ValueError:
                    kept.extend(self.args[i:i + 2])
                i += 2
            else:
                kept.append(self.args[i])
                i += 1
        self.args = kept
        desired = self._desired_mode()
        codex_path = self._custom_bin_path() if self.b.custom_bin else \
            None if os.environ.get("CODEX_PATH") else _newer_native_codex(acp_argv)
        if not overrides and not codex_path and not desired:
            return None
        env = dict(os.environ)
        if codex_path:
            env["CODEX_PATH"] = codex_path
        if desired:
            env["INITIAL_AGENT_MODE"] = desired
        if overrides:
            raw = env.get("CODEX_CONFIG") or ""
            try:
                existing = util.obj(json.loads(raw)) if raw.strip() else {}
            except ValueError:
                existing = {}
            env["CODEX_CONFIG"] = json.dumps(_merge_config(existing, overrides))
        return env

    def spawn(self) -> None:
        acp_argv = util.resolve("codex-acp")
        env = self._spawn_env(acp_argv)  # first: it moves the -c overrides out of self.args
        self.start([*acp_argv, *self.args], env=env)

    def slash_plan(self, arg: str) -> None:
        if "collaboration_mode" in self.config_options and self.ready and self.session_id:
            self.request("session/set_config_option",
                         {"sessionId": self.session_id, "configId": "collaboration_mode", "value": "plan"},
                         self._on_config_reply,
                         lambda e: self.b.note(f"Couldn't enter plan mode: {e.get('message', e)}", err=True))
        else:
            self.slash_mode("read-only")
        if arg:
            self.command(Say(arg))

    def set_goal(self, goal: Any) -> None:
        if isinstance(goal, dict):
            goal = cast(dict[str, Any], goal)
            if not goal or str(goal.get("status") or "") == "complete":
                self._goal_objective = ""
            elif obj := str(goal.get("objective") or "").strip():
                self._goal_objective = obj
        else:
            self._goal_objective = str(goal or "").strip()
        super().set_goal(goal)

    def _goal_cleared(self) -> None:
        self._goal_objective = ""
        self.set_goal(None)
        self.b.note("Goal cleared")

    def _goal_paused(self) -> None:
        self.set_goal({"objective": self._goal_objective, "status": "paused"} if self._goal_objective else None)
        self.b.note("Goal paused")

    def _change_goal(self, arg: str, word: str) -> None:
        if word in ("clear", "stop"):
            self._goal_request("clear", lambda _: self._goal_cleared())
        elif word == "pause":
            self._goal_request("pause", lambda _: self._goal_paused())
        elif word == "resume":
            if self._goal_objective:
                self.set_goal({"objective": self._goal_objective, "status": "active"})
            self._send_prompt("/goal resume", show_user=False)
        else:
            self._goal_objective = arg
            self.set_goal({"objective": arg, "status": "active"})
            self._send_prompt(f"/goal {arg}", show_user=False)
