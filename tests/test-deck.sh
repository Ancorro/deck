#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
cmd=${1:-}
port=${2:-8790}
case "$port" in *[!0-9]*|"") echo "test-deck: port must be a number" >&2; exit 2 ;; esac
root=/tmp; [ -d "$root" ] && [ -w "$root" ] || root=${TMPDIR:-.}
base=$root/deck-test-$port
pidf=$base/pid
py=${PYTHON:-$(command -v python3 || command -v python || echo python3)}

alive() { [ -f "$pidf" ] && kill -0 "$(cat "$pidf")" 2>/dev/null; }
answers() { command -v curl >/dev/null && curl -s -o /dev/null -m 2 "http://127.0.0.1:$port/"; }

case "$cmd" in
  start)
    if alive; then echo "test-deck: already running (pid $(cat "$pidf")): http://127.0.0.1:$port/"; exit 0; fi
    if answers; then echo "test-deck: port $port is taken by another Deck; pick a port at least 2 away" >&2; exit 1; fi
    rm -rf "$base"
    mkdir -p "$base/home/.config/deck" "$base/data" "$base/tm"
    echo test > "$base/home/.config/deck/app-version"
    msys=()
    if [ "${OS:-}" = Windows_NT ] && [ ! -d msys ]; then
      kit=${DECK_MSYS:-${LOCALAPPDATA:-}/Deck/server/msys}
      if [ -d "$kit" ]; then msys=(DECK_MSYS="$kit"); fi
    fi
    run=(env -u TMUX -u TMUX_PANE $(env | sed -n 's/^\(DECK_[A-Z_]*\)=.*/-u \1/p') DECK_PORT="$port" HOME="$base/home" USERPROFILE="$base/home" DECK_DATA="$base/data"
         DECK_INVENTORY="$base/inventory.toml" ${msys[@]+"${msys[@]}"}
         LOCALAPPDATA="$base/tm" TMUX_TMPDIR="$base/tm" "$py" -m deck.server)
    if command -v setsid >/dev/null; then setsid "${run[@]}" >"$base/log" 2>&1 </dev/null &
    else "${run[@]}" >"$base/log" 2>&1 </dev/null & fi
    echo $! > "$pidf"
    for _ in $(seq 1 60); do
      answers && { echo "test-deck: http://127.0.0.1:$port/ (pid $(cat "$pidf"), folder $base)"; exit 0; }
      alive || break
      sleep 0.5
    done
    echo "test-deck: it did not start; the end of $base/log:" >&2
    tail -20 "$base/log" >&2
    exit 1 ;;
  stop)
    if alive; then
      pid=$(cat "$pidf")
      kill -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true
      for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.25; done
      kill -9 "$pid" 2>/dev/null || true
    fi
    command -v tmux >/dev/null && TMUX_TMPDIR="$base/tm" tmux kill-server 2>/dev/null || true
    rm -f "$pidf"
    echo "test-deck: stopped (port $port)" ;;
  url)
    alive && { echo "http://127.0.0.1:$port/"; exit 0; }
    echo "test-deck: not running (port $port)" >&2; exit 1 ;;
  log)
    tail -40 "$base/log" ;;
  *)
    echo "usage: tests/test-deck.sh start|stop|url|log [port]" >&2; exit 2 ;;
esac
