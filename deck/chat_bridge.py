"""Chat sessions: the bridge between an agent and Deck's chat (the package deck/bridge), run detached (deck/bridges.py).

This file is what each chat runs (agents.build_argv starts `python chat_bridge.py ...`, and Claude Code's hooks call
`python chat_bridge.py hook|statusline ...`), by path, so it puts the checkout on sys.path itself. Stdlib only, plus
pywinpty for Claude on Windows (the server's Python has it). The package's docstring describes the files and events."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from deck.bridge.main import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
