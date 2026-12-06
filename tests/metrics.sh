#!/usr/bin/env bash
# Size, branch and lint counts for the de-slop work: Python and JS line counts, total McCabe complexity, and issue counts
# from ruff (ruff.toml), pyright (pyrightconfig.json), tsc --checkJs (tsconfig.json) and eslint (eslint.config.mjs).
cd "$(dirname "$0")/.."
uv=$(command -v uv || echo "$(cd .. && pwd)/uv.exe")
ruff=("$uv" run --no-project --python 3.12 --with ruff ruff)
loc() { cat "$@" 2>/dev/null | grep -cv '^\s*$'; }
echo "python_loc $(loc $(git ls-files 'deck/*.py'))"
echo "js_loc $(loc deck/static/app/*.js deck/static/screen.js deck/static/sw.js)"
echo "html_css_loc $(loc deck/static/index.html deck/static/style.css)"
echo "test_loc $(loc tests/*.py tests/*.cjs)"
echo "py_complexity $("${ruff[@]}" check deck --select C901 --config 'lint.mccabe.max-complexity=0' --output-format concise --exit-zero -q \
  | sed -nE 's/.*\(([0-9]+) > 0\).*/\1/p' | awk '{s+=$1} END {print s+0}')"
echo "ruff_issues $("${ruff[@]}" check deck deploy tests --output-format concise --exit-zero -q | grep -c ':[0-9]*:[0-9]*:')"
echo "pyright_errors $("$uv" run --no-project --python 3.12 --with pyright --with aiohttp --with qrcode pyright 2>/dev/null | grep -c ' error: ')"
echo "tsc_errors $(npx --no-install tsc -p tsconfig.json 2>/dev/null | grep -c 'error TS')"
echo "eslint_issues $(npx --no-install eslint -f json 2>/dev/null | node -e '
let s = ""; process.stdin.on("data", d => s += d).on("end", () => {
  const m = JSON.parse(s).flatMap(f => f.messages), by = {};
  for (const x of m) by[x.ruleId] = (by[x.ruleId] || 0) + 1;
  console.log(m.length, JSON.stringify(by));
});')"
