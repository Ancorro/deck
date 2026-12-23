import json
import os
import re
import subprocess
import time
import tomllib
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, override

from . import util
from .acp import NativeModeAcp
from .bridge import Bridge
from .protocol import Json, Say


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    @override
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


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
        version = util.run_text([*util.resolve("codex"), "--version"], timeout=10, check=True).strip().split()[-1]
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
            out[k] = _merge_config(out[k], v)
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

    def _spawn_env(self) -> dict[str, str] | None:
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
        if not overrides and not self.b.custom_bin and not desired:
            return None
        env = dict(os.environ)
        if self.b.custom_bin:
            env["CODEX_PATH"] = self._custom_bin_path()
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
        env = self._spawn_env()  # first: it moves the -c overrides out of self.args
        self.start([*util.resolve("codex-acp"), *self.args], env=env)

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
