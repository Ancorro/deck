#!/usr/bin/env bash
set -euo pipefail
[ "$(uname -s)" != Darwin ] || exec bash "$(dirname "${BASH_SOURCE[0]}")/install-macos.sh" "$@"

URL="${1:-}"
HOST_NAME="${URL#https://}"; HOST_NAME="${HOST_NAME%%.*}"; HOST_NAME="${HOST_NAME:-$(hostname)}"
DECK="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENVF="$HOME/.config/deck/env"
export PATH="$HOME/.local/bin:$PATH"
is_wsl() { grep -qi microsoft /proc/version; }
step() { printf '\n== %s\n' "$*"; }

python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null \
  || { echo "Deck needs Python 3.12 or newer (Ubuntu 24.04 or later)." >&2; exit 1; }

step "System packages (sudo)"
sudo apt-get update -qq
sudo apt-get install -y -qq git tmux python3-aiohttp python3-pytest python3-pytest-aiohttp python3-pytest-asyncio python3-qrcode nodejs npm build-essential
sudo loginctl enable-linger "$USER"

step "Deck code"
if is_wsl && [ -z "$(git config --global credential.helper || true)" ] \
   && [ -x "/mnt/c/Program Files/Git/mingw64/bin/git-credential-manager.exe" ]; then
  git config --global credential.helper "/mnt/c/Program\ Files/Git/mingw64/bin/git-credential-manager.exe"
fi
if [ -e "$DECK/.git" ]; then
  git -C "$DECK" pull -q --ff-only
  git -C "$DECK" config core.autocrlf false
fi
[ -n "$(git config --global user.name || true)" ] || git config --global user.name "$USER"
[ -n "$(git config --global user.email || true)" ] || git config --global user.email "$USER@$(hostname)"

step "Agents (Claude Code, Codex, Pi)"
command -v claude >/dev/null || curl -fsSL https://claude.ai/install.sh | bash
npm config set prefix "$HOME/.local"
command -v codex >/dev/null || npm install -g -s @openai/codex
command -v claude-agent-acp >/dev/null && command -v codex-acp >/dev/null || npm install -g -s @agentclientprotocol/claude-agent-acp @agentclientprotocol/codex-acp
[ -x "$HOME/.pi/agent/bin/pi" ] || curl -fsSL https://pi.dev/install.sh | sh </dev/null
[ -x "$HOME/.pi/agent/bin/pi" ] && ln -sf "$HOME/.pi/agent/bin/pi" "$HOME/.local/bin/pi"

step "Workspace + key builder"
mkdir -p "$HOME/work/deck-keys/scripts" "$HOME/work/deck-keys/.claude" "$HOME/.config/deck" "$HOME/.local/bin"
cp "$DECK/deploy/agents/deck-keys/settings.json" "$HOME/work/deck-keys/.claude/settings.json"
if [ ! -d "$HOME/work/deck-keys/.git" ]; then
  (cd "$HOME/work/deck-keys" && git init -q -b main && printf '.claude/settings.local.json\n' > .gitignore && git add -A && git commit -qm "Deck key builder workspace")
fi
for tool in deck-key deck-notes deck-pair deck-serve; do
  ln -sf "$DECK/deploy/$tool" "$HOME/.local/bin/$tool"
done
python3 "$DECK/deploy/agents/trust.py" "$HOME/work" "$HOME/work/deck-keys"

step "Settings"
touch "$ENVF"
set_env() { { grep -v "^$1=" "$ENVF" || true; echo "$1=$2"; } > "$ENVF.new"; mv "$ENVF.new" "$ENVF"; }
grep -q '^DECK_HOST_NAME=' "$ENVF" || set_env DECK_HOST_NAME "$HOST_NAME"
[ -z "$URL" ] || set_env DECK_ORIGINS "$URL"
if [ -n "${DECK_NOTES_REPO:-}" ] && ! grep -q '^DECK_NOTES=' "$ENVF"; then
  [ -d "$HOME/deck-notes/.git" ] || git clone -q "$DECK_NOTES_REPO" "$HOME/deck-notes"
  set_env DECK_NOTES "$HOME/deck-notes"
fi
while IFS='=' read -r k v; do
  case "$k" in ""|\#*) continue ;; esac
  k="${k#"${k%%[![:space:]]*}"}"; k="${k%"${k##*[![:space:]]}"}"
  case "$k" in [A-Za-z_][A-Za-z0-9_]*) export "$k=$v" ;; esac
done < "$ENVF"

step "Agent settings"
python3 -c 'import json, pathlib; p = pathlib.Path.home() / ".claude" / "settings.json"; p.parent.mkdir(parents=True, exist_ok=True); d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}; d.setdefault("spinnerTipsEnabled", False); p.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")'

step "iroh tunnel (encrypted peer-to-peer access, no Tailscale needed)"
WANT_IROH=$(sed -n 's/^version = "\([^"]*\)".*/\1/p' "$DECK/tunnel/Cargo.toml" | head -n 1)
HAVE_IROH=$("$HOME/.local/bin/deck-iroh" --version 2>/dev/null | awk '{print $2}' || true)
if [ -z "${DECK_BUILD_TUNNEL:-}" ] && [ -n "$WANT_IROH" ] && [ "$HAVE_IROH" = "$WANT_IROH" ]; then
  echo "deck-iroh $HAVE_IROH already up to date"
else
  REL="https://github.com/Ancorro/deck/releases/latest/download"; BIN="deck-iroh-linux-$(uname -m)"; TMP="$(mktemp -d)"
  PREBUILT_OK=0
  if [ -z "${DECK_BUILD_TUNNEL:-}" ] && curl -fsSL -o "$TMP/$BIN" "$REL/$BIN" && curl -fsSL -o "$TMP/SHA256SUMS" "$REL/SHA256SUMS" \
     && (cd "$TMP" && grep " $BIN\$" SHA256SUMS | sha256sum -c --quiet); then
    chmod 755 "$TMP/$BIN"
    GOT_VER=$("$TMP/$BIN" --version 2>/dev/null | awk '{print $2}' || true)
    if [ -z "$WANT_IROH" ] || [ "$GOT_VER" = "$WANT_IROH" ]; then
      install -m 755 "$TMP/$BIN" "$HOME/.local/bin/deck-iroh"
      PREBUILT_OK=1
    else
      echo "Latest release deck-iroh ($GOT_VER) does not match $WANT_IROH; building from source"
    fi
  fi
  if [ "$PREBUILT_OK" -eq 0 ]; then
    echo "Building deck-iroh (no matching prebuilt binary for $(uname -m), or DECK_BUILD_TUNNEL set)"
    [ -x "$HOME/.cargo/bin/cargo" ] || curl -sSf https://sh.rustup.rs | sh -s -- -y -q --profile minimal
    (cd "$DECK/tunnel" && "$HOME/.cargo/bin/cargo" build -q --release --bin deck-iroh)
    install -m 755 "$DECK/tunnel/target/release/deck-iroh" "$HOME/.local/bin/deck-iroh"
  fi
  rm -rf "$TMP"
fi
mkdir -p "$HOME/.config/systemd/user"
cp "$DECK/deploy/deck-iroh.service" "$HOME/.config/systemd/user/deck-iroh.service"
systemctl --user daemon-reload
systemctl --user enable -q deck-iroh
systemctl --user restart deck-iroh
for _ in 1 2 3 4 5 6 7 8 9 10; do
  [ -s "$HOME/.config/deck/iroh.id" ] && break
  sleep 0.5
done

step "Service"
sed "s|^WorkingDirectory=.*|WorkingDirectory=$DECK|" "$DECK/deploy/deck.service" > "$HOME/.config/systemd/user/deck.service"
systemctl --user daemon-reload
systemctl --user enable -q deck
systemctl --user restart deck
sleep 1 && curl -fsS -o /dev/null http://127.0.0.1:8787/ && echo "Deck running on 127.0.0.1:8787"

step "Left for you"
command -v claude >/dev/null && { claude auth status 2>/dev/null | grep -q '"loggedIn": true' || echo "- run: claude   (log in)"; }
[ -f "$HOME/.codex/auth.json" ] || echo "- run: codex login"
[ -s "$HOME/.pi/agent/auth.json" ] || grep -qs defaultProvider "$HOME/.pi/agent/settings.json" || echo "- run: pi, then /login (or /model)"
echo "- pair your phone: run deck-pair and scan the code in the Deck Android app"
echo "- host local web artifacts over iroh: run deck-serve --dir /path/to/site (or --proxy http://127.0.0.1:PORT)"
echo "- connect another PC: open Deck -> Hosts -> Connect host (uses deck-host:// or your 64-char iroh key)"
is_wsl && echo "- keep WSL running after logon"
if [ -n "$URL" ]; then
  if is_wsl; then echo "- optional Tailscale access: in Windows PowerShell, tailscale serve --bg 8787"; else echo "- optional Tailscale access: sudo tailscale serve --bg 8787"; fi
fi
