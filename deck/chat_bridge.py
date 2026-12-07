"""Chat sessions: the bridge between an agent and Deck's chat (the package deck/bridge), run detached (deck/bridges.py).

This file is what each chat runs (agents.build_argv starts `python chat_bridge.py ...`, and Claude Code's hooks call
`python chat_bridge.py hook|statusline ...`), by path, so it puts the checkout on sys.path itself. Stdlib only, plus
pywinpty for Claude on Windows (the server's Python has it). The package's docstring describes the files and events."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from deck.bridge import main as _main
from deck.bridge.adapter import Adapter
from deck.bridge.agy import Agy
from deck.bridge.bridge import AGENT_FROM, STAMP, Bridge
from deck.bridge.claude import Claude
from deck.bridge.codex import Codex
from deck.bridge.opencode import OpenCode
from deck.bridge.pi import Pi
from deck.bridge.util import OUT_LIMIT, WINDOWS, resolve

main = _main.main
__all__ = ["AGENT_FROM", "OUT_LIMIT", "STAMP", "WINDOWS", "Adapter", "Agy", "Bridge", "Claude", "Codex", "OpenCode",
           "Pi", "main", "resolve"]

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
