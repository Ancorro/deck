#!/usr/bin/env bash
# macOS counterpart of install.sh, which runs it. Must work with the bash 3.2 that macOS ships.
set -euo pipefail

URL="${1:-}"
DECK="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONF="$HOME/.config/deck"; ENVF="$CONF/env"; BIN="$HOME/.local/bin"; LOGS="$HOME/Library/Logs/Deck"
AGENTS="$HOME/Library/LaunchAgents"; PY="$CONF/venv/bin/python"
SERVICE_PATH="$BIN:$HOME/.pi/agent/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export PATH="$SERVICE_PATH:$PATH"
step() { printf '\n== %s\n' "$*"; }

[ "$(id -u)" != 0 ] || { echo "Run this as yourself, not with sudo." >&2; exit 1; }
command -v brew >/dev/null || { echo "Deck needs Homebrew: install it from https://brew.sh, then run this again." >&2; exit 1; }
mkdir -p "$CONF" "$BIN" "$LOGS" "$AGENTS" "$HOME/work"

step "Packages (Homebrew)"
for p in tmux node uv; do
  case $p in node) c=npm ;; *) c=$p ;; esac
  command -v "$c" >/dev/null || brew install -q "$p"
done

step "Deck"
if [ -z "${CI:-}" ] && [ -e "$DECK/.git" ]; then
  git -C "$DECK" pull -q --ff-only || echo "Could not update the checkout; installing what is there."
fi
[ -x "$PY" ] || uv venv -q --python 3.12 "$CONF/venv"
uv pip install -q --python "$PY" aiohttp qrcode

if [ -z "${DECK_SKIP_AGENTS:-}" ]; then
  step "Agents (Claude Code, Codex, Pi)"
  command -v claude >/dev/null || curl -fsSL https://claude.ai/install.sh | bash || echo "Claude Code was not installed."
  npm_get() { command -v "$1" >/dev/null || npm install -g -s --prefix "$HOME/.local" "$2" || echo "$2 was not installed."; }
  npm_get codex @openai/codex
  npm_get claude-agent-acp @agentclientprotocol/claude-agent-acp
  npm_get codex-acp @agentclientprotocol/codex-acp
  command -v pi >/dev/null || curl -fsSL https://pi.dev/install.sh | sh </dev/null || echo "Pi was not installed."
  "$PY" "$DECK/deploy/agents/trust.py" "$HOME/work"
fi

step "Settings"
touch "$ENVF"
set_env() { { grep -v "^$1=" "$ENVF" || true; echo "$1=$2"; } > "$ENVF.new"; mv "$ENVF.new" "$ENVF"; }
grep -q '^DECK_HOST_NAME=' "$ENVF" || set_env DECK_HOST_NAME "$(scutil --get LocalHostName 2>/dev/null || hostname -s)"
[ -z "$URL" ] || set_env DECK_ORIGINS "$URL"
# The system python3 is too old for Deck, so these run in Deck's own environment.
for t in "deck-pair auth" "deck-key cli"; do
  rm -f "$BIN/${t% *}"
  printf '#!/bin/sh\nPYTHONPATH="%s" exec "%s" -m deck.%s "$@"\n' "$DECK" "$PY" "${t#* }" > "$BIN/${t% *}"
  chmod 755 "$BIN/${t% *}"
done
ln -sf "$DECK/deploy/deck-notes" "$BIN/deck-notes"

# service LABEL LOG PROGRAM...: write a launchd agent and (re)start it. AbandonProcessGroup keeps chats running
# when Deck restarts.
service() {
  local label=$1 log=$2 domain plist; shift 2
  domain="gui/$(id -u)"; plist="$AGENTS/$label.plist"
  "$PY" - "$plist" "$label" "$log" "$DECK" "$SERVICE_PATH" "$@" <<'PY'
import plistlib, sys
plist, label, log, deck, path, *argv = sys.argv[1:]
with open(plist, "wb") as f:
    plistlib.dump({
        "Label": label, "ProgramArguments": argv, "WorkingDirectory": deck, "RunAtLoad": True, "KeepAlive": True,
        "AbandonProcessGroup": True, "ProcessType": "Interactive", "StandardOutPath": log, "StandardErrorPath": log,
        "EnvironmentVariables": {"PATH": path, "LANG": "en_US.UTF-8", "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"},
    }, f)
PY
  launchctl bootout "$domain/$label" 2>/dev/null || true
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    if launchctl bootstrap "$domain" "$plist" 2>/dev/null; then return 0; fi
    sleep 1
  done
  echo "launchd did not accept $plist. Log in to the Mac's desktop, then run this again." >&2
  return 1
}

step "Service"
service dev.deck.server "$LOGS/server.log" "$PY" -m deck.server
for _ in $(seq 30); do curl -fsS -o /dev/null http://127.0.0.1:8787/ 2>/dev/null && break; sleep 1; done
curl -fsS -o /dev/null http://127.0.0.1:8787/ || { tail -20 "$LOGS/server.log" >&2; exit 1; }
echo "Deck running on 127.0.0.1:8787"

if [ -z "${DECK_SKIP_TUNNEL:-}" ]; then
  step "iroh tunnel (phone app on any network)"
  REL="https://github.com/Ancorro/deck/releases/latest/download"; NAME="deck-iroh-macos-$(uname -m)"; TMP="$(mktemp -d)"
  if [ -z "${DECK_BUILD_TUNNEL:-}" ] && curl -fsSL -o "$TMP/$NAME" "$REL/$NAME" && curl -fsSL -o "$TMP/SHA256SUMS" "$REL/SHA256SUMS" \
     && (cd "$TMP" && grep " $NAME\$" SHA256SUMS | shasum -a 256 -c - >/dev/null); then
    install -m 755 "$TMP/$NAME" "$BIN/deck-iroh"
  else
    echo "Building deck-iroh (no prebuilt binary for this Mac, or DECK_BUILD_TUNNEL set)"
    command -v cargo >/dev/null || [ -x "$HOME/.cargo/bin/cargo" ] || curl -sSf https://sh.rustup.rs | sh -s -- -y -q --profile minimal
    (cd "$DECK/tunnel" && PATH="$HOME/.cargo/bin:$PATH" cargo build -q --release --bin deck-iroh)
    install -m 755 "$DECK/tunnel/target/release/deck-iroh" "$BIN/deck-iroh"
  fi
  rm -rf "$TMP"
  service dev.deck.iroh "$LOGS/iroh.log" "$BIN/deck-iroh" serve
fi

step "Left for you"
echo "- open http://127.0.0.1:8787 and sign in to your agents (Settings → General → Logins)"
echo "- pair your phone: $BIN/deck-pair"
echo "- a sleeping Mac is not reachable: the Energy page of System Settings can keep it awake"
[ -z "$URL" ] || echo "- Tailscale access: tailscale serve --bg 8787"
