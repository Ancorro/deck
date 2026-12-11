"""Agent and tool logins on this host (Settings → General → Logins, and the setup's login step): whether each installed CLI
(command-line tool) is signed in, by its own read-only status command, and a terminal tab that runs its own login
(user 2026-11-08: "an easy way to new CLI users to log in, they are not used to cli"; "part of a set up sequence, not
a script"; "also in settings"). Deck never sees or stores the login itself: each tool keeps its own."""
import concurrent.futures
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import agents, config

# Each tool: its name in the page, how to find it, its status command (exit 0 = signed in, read-only: it never starts a
# login or changes one), its login command (run in a Deck terminal tab; each prints a sign-in link the tab makes
# clickable) and, for the page, what the login is for. Pi signs in inside its own app, so it is not here. agy has no
# login or status command: `agy models` answers only when signed in, and its tab opens agy itself, which asks to sign in
# (user 2026-11-10: add agy to the login list).
TOOLS = {
    "claude": {"name": "Claude Code", "status": ["claude", "auth", "status"], "login": "claude auth login",
               "switch": "claude auth logout; claude auth login",
               "what": "Anthropic account: Claude Code sessions"},
    "codex": {"name": "Codex", "status": ["codex", "login", "status"], "login": "codex login --device-auth",
              "switch": "codex logout; codex login --device-auth",
              "what": "ChatGPT account: Codex sessions"},
    "opencode": {"name": "OpenCode", "status": ["opencode", "auth", "list"], "login": "opencode auth login",
                 "switch": "opencode auth logout; opencode auth login",
                 "what": "model providers for OpenCode (its free model needs none)", "optional": True},
    "gh": {"name": "GitHub", "status": ["gh", "auth", "status"],
           "login": "printf 'Y\\n' | gh auth login --hostname github.com --git-protocol https --web",
           "switch": "printf 'Y\\n' | gh auth login --hostname github.com --git-protocol https --web",
           "what": "GitHub account: agents push code and open pull requests"},
    "agy": {"name": "Gemini", "status": ["agy", "models"], "login": "agy", "switch": "agy logout; agy",
            "what": "Google account: Gemini (agy) sessions", "optional": True},
    "hf": {"name": "Hugging Face", "status": ["hf", "auth", "whoami"], "login": "hf auth login",
           "switch": "hf auth logout; hf auth login",
           "what": "Hugging Face account: models and datasets", "optional": True},
}
_cache: dict = {"at": 0.0, "list": []}
_lock = threading.Lock()
TTL = 20  # seconds a check is reused: the page polls while a login tab is open


def find(tool: str) -> str:
    """The tool's program, or "" where it isn't installed. Also the user-level folders a service's PATH may lack."""
    return agents.find_binary(tool)


def _signed_in(tool: str, path: str) -> bool:
    argv = [path, *TOOLS[tool]["status"][1:]]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
                           stdin=subprocess.DEVNULL, env={**os.environ, "NO_COLOR": "1"}, **config.OWN_CONSOLE)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if tool == "opencode":  # always exits 0: signed in when it lists a credential ("N credentials", N > 0)
        clean = re.sub(r"\x1b\[[0-9;]*m", "", r.stdout)
        return r.returncode == 0 and any(w.isdigit() and int(w) > 0 for line in clean.splitlines()
                                         if "credential" in line for w in line.split())
    if tool == "agy":  # no status command: its model list comes back only when signed in
        return r.returncode == 0 and "sign in" not in (r.stdout + r.stderr).lower() and "\t" in r.stdout
    return r.returncode == 0


def status(fresh: bool = False) -> list[dict]:
    """[{tool, name, what, installed, signedin, optional}] for every tool installed here, checked in parallel."""
    with _lock:
        if not fresh and time.time() - _cache["at"] < TTL:
            return _cache["list"]
        found = {t: find(t) for t in TOOLS}
        here = [t for t in TOOLS if found[t]]
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(here) or 1, 3)) as pool:
            signed = dict(zip(here, pool.map(lambda t: _signed_in(t, found[t]), here)))
        out = [{"tool": t, "name": TOOLS[t]["name"], "what": TOOLS[t]["what"], "optional": bool(TOOLS[t].get("optional")),
                "signedin": signed[t]} for t in here]
        _cache.update(at=time.time(), list=out)
        return out


def merge(per_host: list[tuple[str, list[dict]]]) -> list[dict]:
    """Combine per-host login status lists into one unified list in TOOLS order."""
    by_tool: dict[str, dict] = {}
    for host, items in per_host:
        for item in items or []:
            tool = item.get("tool")
            if not tool:
                continue
            entry = by_tool.setdefault(tool, {
                "tool": tool,
                "name": item.get("name") or TOOLS.get(tool, {}).get("name", tool),
                "what": item.get("what") or TOOLS.get(tool, {}).get("what", ""),
                "optional": bool(item.get("optional", TOOLS.get(tool, {}).get("optional", False))),
                "hosts": [],
                "missing": [],
            })
            if host not in entry["hosts"]:
                entry["hosts"].append(host)
            if not item.get("signedin") and host not in entry["missing"]:
                entry["missing"].append(host)
    ordered = [k for k in TOOLS if k in by_tool] + [k for k in by_tool if k not in TOOLS]
    return [
        {**by_tool[k], "signedin": not by_tool[k]["missing"]}
        for k in ordered
    ]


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


def login_key(tool: str, switch: bool = False) -> dict:
    """The script key a login tab runs: the tool's own login (switch: its sign-out, then login, so another account
    can sign in), then its status, in the home folder (user 2026-12-11: "switch accounts", "all")."""
    if tool not in TOOLS:
        raise ValueError(f"unknown tool: {tool}")
    if not find(tool):
        raise ValueError(f"{TOOLS[tool]['name']} isn't installed on {config.HOST_NAME}")
    signed = _signed_in(tool, find(tool))
    # Never over a working login: some tools drop the saved one as their login starts (Codex removes auth.json)
    if signed and not switch:
        raise ValueError(f"{TOOLS[tool]['name']} is already signed in on {config.HOST_NAME}")
    _cache["at"] = 0.0  # the next check is fresh
    run = (fleet_switch(tool) or TOOLS[tool]["switch"]) if switch else TOOLS[tool]["login"]
    status_cmd = " ".join(TOOLS[tool]["status"])
    if tool == "opencode":
        check = (f'esc=$(printf "\\033"); {status_cmd} 2>/dev/null | sed "s/${{esc}}\\[[0-9;]*m//g" '
                 "| grep -Eq '(^|[[:space:]])[1-9][0-9]*[[:space:]]+credential'")
    elif tool == "agy":
        check = (f"_out=$({status_cmd} 2>&1) && ! printf '%s' \"$_out\" | grep -qi 'sign in' "
                 "&& printf '%s' \"$_out\" | grep -q \"$(printf '\\t')\"")
    else:
        check = f"{status_cmd} >/dev/null 2>&1"
    done = f"echo; {check} && echo 'Signed in. You can close this tab.' " \
           "|| echo 'Not signed in yet: run it again from Settings → General → Logins.'"
    what = "account switch" if switch else "login"
    return {"id": f"login-{tool}", "label": f"{TOOLS[tool]['name']} {what}", "type": "shell",
            "cwd": str(Path.home()), "text": f"{run}; {done}"}
