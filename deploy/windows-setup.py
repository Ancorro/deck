import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HOME = Path.home()
DECK = Path(__file__).resolve().parent.parent
HOST_NAME = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("COMPUTERNAME", "pc").lower()
NO_WINDOW = 0x08000000


def step(text: str) -> None:
    print(f"STEP {text}", flush=True)


def run(*args: str, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, creationflags=NO_WINDOW, **kw)


def find(exe: str, *extra: Path) -> str | None:
    return shutil.which(exe) or next((str(p) for p in extra if p.exists()), None)


step("Checking Git for Windows")
GIT_EXE = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "cmd" / "git.exe"
git = find("git", GIT_EXE)
if not git:
    step("Installing Git for Windows (approve the Windows prompt)")
    try:
        run("winget", "install", "--id", "Git.Git", "-e", "--silent", "--accept-source-agreements",
            "--accept-package-agreements")
    except OSError:
        step("Install Git for Windows (git-scm.com), then restart Deck")
    git = find("git", GIT_EXE)
if git:
    if not run(git, "config", "--global", "user.name").stdout.strip():
        run(git, "config", "--global", "user.name", os.environ.get("USERNAME", "deck"))
    if not run(git, "config", "--global", "user.email").stdout.strip():
        run(git, "config", "--global", "user.email", f"{os.environ.get('USERNAME', 'deck')}@{HOST_NAME}")
    os.environ["PATH"] = str(Path(git).parent) + os.pathsep + os.environ["PATH"]

step("Setting up agents (Claude Code, Codex, Pi)")
local_bin = HOME / ".local" / "bin"
if not find("claude", local_bin / "claude.exe"):
    run("powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
        "irm https://claude.ai/install.ps1 | iex")
npm = find("npm", Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs" / "npm.cmd")
if npm:
    npm_bin = Path(os.environ.get("APPDATA", "")) / "npm"
    missing_npm = [
        pkg for exe, pkg in (
            ("codex", "@openai/codex"),
            ("claude-agent-acp", "@agentclientprotocol/claude-agent-acp"),
            ("codex-acp", "@agentclientprotocol/codex-acp"),
        )
        if not find(exe, npm_bin / f"{exe}.cmd")
    ]
    if missing_npm:
        run(npm, "install", "-g", "-s", *missing_npm)
if not (HOME / ".pi" / "agent" / "bin" / "pi.cmd").exists():
    run("powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
        "irm https://pi.dev/install.ps1 | iex")

step("Settings")
data = HOME / ".config" / "deck"
data.mkdir(parents=True, exist_ok=True)
env = data / "env"
lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
if not any(l.startswith("DECK_HOST_NAME=") for l in lines):
    env.write_text("\n".join(lines + [f"DECK_HOST_NAME={HOST_NAME}"]) + "\n", encoding="utf-8")
(HOME / "work").mkdir(exist_ok=True)
py = sys.executable
run(py, str(DECK / "deploy" / "agents" / "trust.py"), str(HOME / "work"))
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
step("Checking deck-iroh")
try:
    sys.path.insert(0, str(DECK))
    from deck.api import update as deck_update
    deck_update.maybe_upgrade_iroh(install_missing=True)
except (OSError, ImportError, ValueError, RuntimeError) as e:
    step(f"Skipping deck-iroh update ({e})")
step("Done")
