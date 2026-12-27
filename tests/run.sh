#!/usr/bin/env bash
set -e
cd "$(dirname "$0")/.."
group=python
if [ "$#" -eq 0 ]; then
  group=all
else
  case "$1" in
    frontend|browser|bridge|server|core|lint|live|all) group=$1; shift ;;
  esac
fi
uv=$(command -v uv || echo "$(cd .. && pwd)/uv.exe")
if [ "$group" = browser ]; then
  exec "$uv" run --no-project --with playwright python tests/browser_speed.py
fi
if [ "$group" = lint ]; then
  # Everything CI lints, so a clean run here means a clean run there. Pinned: a new release must not break old code.
  [ -d node_modules ] || npm ci
  jobs=()
  "$uv" run --no-project --python 3.12 --with ruff==0.17.8 ruff check deck deploy plugins tests & jobs+=($!)
  for platform in Linux Windows; do
    "$uv" run --no-project --python 3.12 --with pyright==1.1.414 --with aiohttp --with qrcode pyright --pythonplatform $platform & jobs+=($!)
  done
  npx --no-install tsc --noEmit & jobs+=($!)
  npx --no-install eslint deck/static/app/*.js plugins/*/page/*.js deck/static/screen.js deck/static/sw.js & jobs+=($!)
  for f in deck/static/app/*.js deck/static/*.js plugins/*/page/*.js; do node --check "$f"; done
  status=0
  for job in "${jobs[@]}"; do wait "$job" || status=1; done
  exit $status
fi
mktemp_dir() {
  local d
  d=$(mktemp -d)
  if [ "${OS:-}" = Windows_NT ] && command -v cygpath >/dev/null 2>&1; then
    d=$(cygpath -m "$d")
  fi
  printf '%s\n' "$d"
}
if [ "$group" = live ]; then
  win=$([ "$OS" = Windows_NT ] && echo "--with pywinpty" || true)
  unset TMUX TMUX_PANE
  if [ "$OS" = Windows_NT ] && [ ! -d msys ] && [ -z "$DECK_MSYS" ] && [ -d "$LOCALAPPDATA/Deck/server/msys" ]; then
    export DECK_MSYS="$LOCALAPPDATA/Deck/server/msys"
  fi
  live=$(mktemp_dir)
  export DECK_DATA="$live/data" DECK_LIVE_TMUX="$live/tmux" PYTHONUTF8=1
  mkdir -p "$DECK_LIVE_TMUX"
  status=0
  live_basetemp=(--basetemp="$live/pytest")
  for arg in "$@"; do case "$arg" in --basetemp|--basetemp=*) live_basetemp=() ;; esac; done
  "$uv" run --no-project --python 3.12 --with aiohttp --with qrcode $win --with pytest python -m pytest -q -p no:cacheprovider \
    -o asyncio_mode=strict -W ignore::pytest.PytestConfigWarning "${live_basetemp[@]}" tests/live_agents.py "$@" || status=$?
  if [ "${OS:-}" = Windows_NT ]; then
    "${DECK_MSYS:-msys}/usr/bin/env.exe" TMUX_TMPDIR="$DECK_LIVE_TMUX" "${DECK_MSYS:-msys}/usr/bin/tmux.exe" kill-server 2>/dev/null || true
  else
    TMUX_TMPDIR="$DECK_LIVE_TMUX" tmux kill-server 2>/dev/null || true
  fi
  "$uv" run --no-project --python 3.12 --with aiohttp --with qrcode $win python -c 'import sys; sys.path.insert(0, ".")
from deck.agents import bridges
for n in bridges.names(): bridges.remove(n)' || echo "run.sh: bridge cleanup failed; live test bridges may still be running" >&2
  rm -rf "$live"
  exit $status
fi
if [ "$group" = frontend ] || [ "$group" = all ]; then
  node --test tests/*.test.cjs
  [ "$group" = frontend ] && exit 0
fi
has_path=false
option_value=false
for arg in "$@"; do
  if [ "$option_value" = true ]; then option_value=false; continue; fi
  case "$arg" in
    -k|-m|-o|-c|--override-ini|--rootdir|--basetemp|--confcutdir|--deselect|--ignore|--ignore-glob|--maxfail|--tb|--capture|--color|--code-highlight|--assert|--junitxml|--junit-xml|--junitprefix|--log-level|--log-file|--log-cli-level|--asyncio-mode)
      option_value=true ;;
    -*) ;;
    *) target=${arg%%::*}; if [ -e "$target" ] || [[ "$target" = *.py ]]; then has_path=true; fi ;;
  esac
done
targets=()
if [ "$has_path" = false ]; then
  case "$group" in
    bridge) targets=(tests/test_chat_bridge.py tests/test_adapters.py tests/test_agent_errors.py tests/test_agy.py tests/test_claude*.py) ;;
    server) targets=(tests/test_server*.py) ;;
    core) targets=(tests/test_core.py tests/test_session_move.py) ;;
    *) targets=(tests) ;;
  esac
fi
has_basetemp=false
for arg in "$@"; do
  case "$arg" in
    --basetemp|--basetemp=*) has_basetemp=true ;;
  esac
done
tmp=$(mktemp_dir)
trap 'rm -rf "$tmp"' EXIT
unset TMUX TMUX_PANE
if [ -z "${UV_CACHE_DIR:-}" ]; then
  if [ "${OS:-}" = Windows_NT ] && [ -n "${LOCALAPPDATA:-}" ]; then
    export UV_CACHE_DIR="$LOCALAPPDATA/uv/cache"
  else
    export UV_CACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/uv"
  fi
fi
if [ -z "${UV_PYTHON_INSTALL_DIR:-}" ]; then
  if [ "${OS:-}" = Windows_NT ] && [ -n "${APPDATA:-}" ]; then
    export UV_PYTHON_INSTALL_DIR="$APPDATA/uv/python"
  else
    export UV_PYTHON_INSTALL_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/uv/python"
  fi
fi
keep_msys=${DECK_MSYS:-}
for k in $(env | sed -n 's/^\(DECK_[A-Z0-9_]*\)=.*/\1/p'); do unset "$k"; done
[ -n "$keep_msys" ] && export DECK_MSYS="$keep_msys"
export TMUX_TMPDIR="$tmp" LOCALAPPDATA="$tmp" DECK_DATA="$tmp/data" DECK_INVENTORY="$tmp/inventory.toml" HOME="$tmp" PYTHONUTF8=1
win=$([ "$OS" = Windows_NT ] && echo "--with pywinpty" || true)
basetemp=()
if [ "$has_basetemp" = false ]; then
  basetemp=(--basetemp="$tmp/pytest")
fi
"$uv" run --no-project --python 3.12 --with aiohttp --with qrcode $win --with pytest --with pytest-aiohttp \
  --with pytest-asyncio --with pillow python -m pytest -q "${basetemp[@]}" "${targets[@]}" "$@"
