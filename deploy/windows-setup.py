"""Set up this Windows user for Deck: what install.sh does on Linux, minus the services (the PC app runs Deck).
The PC app runs it with the server's Python on first start and after each app update. Re-runnable.
Prints "STEP <text>" lines, which the app shows as progress.
    python deploy/windows-setup.py <host name>
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HOME = Path.home()
DECK = Path(__file__).resolve().parent.parent
HOST_NAME = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("COMPUTERNAME", "pc").lower()
NO_WINDOW = 0x08000000  # no console flashing up for each command


def step(text: str) -> None:
    print(f"STEP {text}", flush=True)


def warn(label: str, res: subprocess.CompletedProcess[str] | OSError) -> None:
    if isinstance(res, OSError):
        detail = str(res)
    else:
        raw = (res.stderr or res.stdout or "").strip().splitlines()
        detail = f"exit {res.returncode}" + (f": {raw[-1]}" if raw else "")
    print(f"WARN {label}: {detail}", flush=True)


def run(*args: str, **kw) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          creationflags=NO_WINDOW, **kw)


def find(exe: str, *extra: Path) -> str | None:
    return shutil.which(exe) or next((str(p) for p in extra if p.exists()), None)


step("Checking Git for Windows")
git = find("git", Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "cmd" / "git.exe")
if not git:  # Claude Code needs Git Bash; the notes are a git repo
    step("Installing Git for Windows (approve the Windows prompt)")
    try:
        r = run("winget", "install", "--id", "Git.Git", "-e", "--silent", "--accept-source-agreements",
                "--accept-package-agreements")
        if r.returncode != 0:
            warn("Git for Windows install", r)
    except OSError:  # no winget: Deck still runs; Claude Code asks for Git itself
        step("Install Git for Windows (git-scm.com), then restart Deck")
    git = find("git", Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "cmd" / "git.exe")
if git:
    # Deck commits to the notes repo, so git needs an identity: yours if set, else a local one.
    if not run(git, "config", "--global", "user.name").stdout.strip():
        run(git, "config", "--global", "user.name", os.environ.get("USERNAME", "deck"))
    if not run(git, "config", "--global", "user.email").stdout.strip():
        run(git, "config", "--global", "user.email", f"{os.environ.get('USERNAME', 'deck')}@{HOST_NAME}")
    os.environ["PATH"] = str(Path(git).parent) + os.pathsep + os.environ["PATH"]

step("Setting up agents (Claude Code, Codex, Pi)")
local_bin = HOME / ".local" / "bin"
if not find("claude", local_bin / "claude.exe"):
    try:
        r = run("powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                "irm https://claude.ai/install.ps1 | iex")
        if r.returncode != 0:
            warn("Claude Code install", r)
    except OSError as e:
        warn("Claude Code install", e)
npm = find("npm")
if not npm:
    print("WARN Codex skipped: npm not found (install Node.js 20+ to add Codex)", flush=True)
elif not find("codex", Path(os.environ.get("APPDATA", "")) / "npm" / "codex.cmd"):
    try:
        r = run(npm, "install", "-g", "-s", "@openai/codex")
        if r.returncode != 0:
            warn("Codex install", r)
    except OSError as e:
        warn("Codex install", e)
if not find("pi", HOME / ".pi" / "agent" / "bin" / "pi.cmd", local_bin / "pi.cmd"):
    try:
        r = run("powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
                "irm https://pi.dev/install.ps1 | iex")
        if r.returncode != 0:
            warn("Pi install", r)
    except OSError as e:
        warn("Pi install", e)

step("Settings")
data = HOME / ".config" / "deck"
data.mkdir(parents=True, exist_ok=True)
env = data / "env"
lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
if not any(line.startswith("DECK_HOST_NAME=") for line in lines):
    env.write_text("\n".join(lines + [f"DECK_HOST_NAME={HOST_NAME}"]) + "\n", encoding="utf-8")
(HOME / "work").mkdir(exist_ok=True)
py = sys.executable
r = run(py, str(DECK / "deploy" / "agents" / "trust.py"), str(HOME / "work"))
if r.returncode != 0:
    warn("folder trust setup", r)
claude_cfg = HOME / ".claude" / "settings.json"
claude_cfg.parent.mkdir(parents=True, exist_ok=True)
try:
    cfg = json.loads(claude_cfg.read_text(encoding="utf-8")) if claude_cfg.exists() else {}
except (OSError, ValueError):
    cfg = {}
if not isinstance(cfg, dict):
    cfg = {}
if cfg.get("spinnerTipsEnabled") is not False:
    cfg["spinnerTipsEnabled"] = False
    tmp = claude_cfg.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, claude_cfg)
step("Done")
