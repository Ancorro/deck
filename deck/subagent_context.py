"""SubagentStart hook: gives a built-in subagent its parent session's second brain, as set when it starts."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from deck.deck_mcp import DeckClient


def context(client: DeckClient) -> str:
    if not client.session:
        return ""
    try:
        got: Any = json.loads(client.http("GET", f"/api/sessions/{client.segment(client.session)}/brain"))
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Second brain setting not read: {exc}", file=sys.stderr)
        return ""
    return str(cast(dict[str, Any], got).get("subagent") or "") if isinstance(got, dict) else ""


if __name__ == "__main__":
    if text := context(DeckClient()):
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": text}}))
