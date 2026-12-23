#!/usr/bin/env bash
# After deploy/install.sh on a Mac: the launchd service runs a session that survives a restart of Deck.
set -euo pipefail
B=http://127.0.0.1:8787; L="gui/$(id -u)/dev.deck.server"
pid() { launchctl print "$L" | awk '$1 == "pid" { print $3; exit }'; }
up() { for _ in $(seq 40); do curl -sf -o /dev/null $B/ && return 0; sleep 1; done; tail -20 "$HOME/Library/Logs/Deck/server.log"; return 1; }
up
id=$(curl -sf -X POST -H "Content-Type: application/json" -d '{"label": "macsmoke", "type": "shell", "text": "sleep 300"}' \
  $B/api/buttons | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
curl -sf -X POST "$B/api/run/$id" >/dev/null
sleep 2; before=$(pid); child=$(pgrep -f 'sleep 300' | head -1)
[ -n "$before" ] && [ -n "$child" ]
kill -INT "$before"   # what /api/update does under launchd
for _ in $(seq 40); do after=$(pid || true); [ -n "$after" ] && [ "$after" != "$before" ] && break; sleep 1; done
[ -n "$after" ] && [ "$after" != "$before" ]; up
kill -0 "$child"; curl -sf $B/api/sessions | grep -q macsmoke
"$HOME/.local/bin/deck-pair" --help >/dev/null; "$HOME/.local/bin/deck-key" --help >/dev/null
echo "macOS install ok: pid $before -> $after, session kept"
