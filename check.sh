#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
command -v node >/dev/null || PATH="$(python3 -c 'import nodejs_wheel, os; print(os.path.dirname(nodejs_wheel.__file__))')/bin:$PATH"
bash tests/run.sh all "$@"
