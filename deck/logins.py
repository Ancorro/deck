"""Agent and tool logins on this host: read-only status checks and terminal tabs that run each tool's own login."""
import concurrent.futures
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import agents, config


@dataclass(frozen=True, slots=True)
class LoginTool:
    name: str
    status: tuple[str, ...]
    login: str
    switch: str
    what: str
    optional: bool = False


TOOLS: dict[str, LoginTool] = {
    "claude": LoginTool("Claude Code", ("claude", "auth", "status"), "claude auth login",
                        "claude auth logout; claude auth login", "Anthropic account: Claude Code sessions"),
    "codex": LoginTool("Codex", ("codex", "login", "status"), "codex login --device-auth",
                       "codex logout; codex login --device-auth", "ChatGPT account: Codex sessions"),
    "opencode": LoginTool("OpenCode", ("opencode", "auth", "list"), "opencode auth login",
                          "opencode auth logout; opencode auth login",
                          "model providers for OpenCode (its free model needs none)", optional=True),
    "gh": LoginTool("GitHub", ("gh", "auth", "status"),
                    "printf 'Y\\n' | gh auth login --hostname github.com --git-protocol https --web",
                    "printf 'Y\\n' | gh auth login --hostname github.com --git-protocol https --web",
                    "GitHub account: agents push code and open pull requests"),
    "agy": LoginTool("Gemini", ("agy", "models"), "agy", "agy logout; agy",
                     "Google account: Gemini (agy) sessions", optional=True),
    "hf": LoginTool("Hugging Face", ("hf", "auth", "whoami"), "hf auth login",
                    "hf auth logout; hf auth login", "Hugging Face account: models and datasets", optional=True),
}
_cache: dict[str, Any] = {"at": 0.0, "list": []}
_lock = threading.Lock()
TTL = 20


def find(tool: str) -> str:
    return agents.find_binary(tool)


def _signed_in(tool: str, path: str) -> bool:
    argv = [path, *TOOLS[tool].status[1:]]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
                           stdin=subprocess.DEVNULL, env={**os.environ, "NO_COLOR": "1"}, **config.OWN_CONSOLE)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if tool == "opencode":
        clean = re.sub(r"\x1b\[[0-9;]*m", "", r.stdout)
        return r.returncode == 0 and any(w.isdigit() and int(w) > 0 for line in clean.splitlines()
                                         if "credential" in line for w in line.split())
    if tool == "agy":
        return r.returncode == 0 and "sign in" not in (r.stdout + r.stderr).lower() and "\t" in r.stdout
    return r.returncode == 0


def status(fresh: bool = False) -> list[dict[str, Any]]:
    """[{tool, name, what, optional, signedin}] for every tool installed here, checked in parallel."""
    with _lock:
        if not fresh and time.time() - float(_cache["at"]) < TTL:
            return list(_cache["list"])
        found = {t: find(t) for t in TOOLS}
        here = [t for t in TOOLS if found[t]]
        def _check(tool: str) -> bool:
            return _signed_in(tool, found[tool])

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(here) or 1, 3)) as pool:
            signed = dict(zip(here, pool.map(_check, here)))
        out = [{"tool": t, "name": TOOLS[t].name, "what": TOOLS[t].what, "optional": TOOLS[t].optional,
                "signedin": signed[t]} for t in here]
        _cache.update(at=time.time(), list=out)
        return out


def merge(per_host: list[tuple[str, list[dict[str, Any]]]]) -> list[dict[str, Any]]:
    """Combine per-host login status lists into one unified list in TOOLS order."""
    by_tool: dict[str, dict[str, Any]] = {}
    for host, items in per_host:
        for item in items or []:
            tool = str(item.get("tool") or "")
            if not tool:
                continue
            spec = TOOLS.get(tool)
            entry = by_tool.setdefault(tool, {
                "tool": tool,
                "name": item.get("name") or (spec.name if spec else tool),
                "what": item.get("what") or (spec.what if spec else ""),
                "optional": bool(item.get("optional", spec.optional if spec else False)),
                "hosts": [], "missing": [],
            })
            if host not in entry["hosts"]:
                entry["hosts"].append(host)
            if not item.get("signedin") and host not in entry["missing"]:
                entry["missing"].append(host)
    ordered = [k for k in TOOLS if k in by_tool] + [k for k in by_tool if k not in TOOLS]
    return [{**by_tool[k], "signedin": not by_tool[k]["missing"]} for k in ordered]


def fleet_switch(tool: str) -> str:
    """The machine notes' own account switch for tool, or "". A notes repo whose shims pass a stored token to a
    tool (bin/switch-login.py) must also store the new account there, or the shim keeps using the old one."""
    script = config.NOTES / "bin" / "switch-login.py"
    if not script.is_file():
        return ""
    try:
        r = subprocess.run([sys.executable, str(script), "--tools"], capture_output=True, text=True, timeout=20,
                           stdin=subprocess.DEVNULL, **config.OWN_CONSOLE)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if r.returncode != 0 or tool not in r.stdout.split():
        return ""
    return f"{shlex.quote(Path(sys.executable).as_posix())} {shlex.quote(script.as_posix())} {tool}"


def login_key(tool: str, switch: bool = False) -> dict[str, Any]:
    """The script key a login tab runs: the tool's own login (switch: its sign-out, then login, so another account
    can sign in), then its status, in the home folder (user 2026-12-11: "switch accounts", "all")."""
    spec = TOOLS.get(tool)
    if not spec:
        raise ValueError(f"unknown tool: {tool}")
    exe = find(tool)
    if not exe:
        raise ValueError(f"{spec.name} isn't installed on {config.HOST_NAME}")
    # Never over a working login: some tools drop the saved one as their login starts (Codex removes auth.json)
    if _signed_in(tool, exe) and not switch:
        raise ValueError(f"{spec.name} is already signed in on {config.HOST_NAME}")
    _cache["at"] = 0.0
    run = (fleet_switch(tool) or spec.switch) if switch else spec.login
    status_cmd = " ".join(spec.status)
    match tool:
        case "opencode":
            check = (f'esc=$(printf "\\033"); {status_cmd} 2>/dev/null | sed "s/${{esc}}\\[[0-9;]*m//g" '
                     "| grep -Eq '(^|[[:space:]])[1-9][0-9]*[[:space:]]+credential'")
        case "agy":
            check = (f"_out=$({status_cmd} 2>&1) && ! printf '%s' \"$_out\" | grep -qi 'sign in' "
                     "&& printf '%s' \"$_out\" | grep -q \"$(printf '\\t')\"")
        case _:
            check = f"{status_cmd} >/dev/null 2>&1"
    done = f"echo; {check} && echo 'Signed in. You can close this tab.' " \
           "|| echo 'Not signed in yet: run it again from Settings → General → Logins.'"
    what = "account switch" if switch else "login"
    return {"id": f"login-{tool}", "label": f"{spec.name} {what}", "type": "shell",
            "cwd": str(Path.home()), "text": f"{run}; {done}"}
