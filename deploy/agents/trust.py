"""Mark folders as trusted for Claude Code and Codex, so agents start without the trust prompt.
Usage: python3 trust.py DIR [DIR ...]"""
import json
import os
import sys

dirs = [os.path.abspath(os.path.expanduser(d)) for d in sys.argv[1:]]

p = os.path.expanduser("~/.claude.json")
try:
    with open(p, encoding="utf-8") as f:
        data = json.load(f)
except (OSError, ValueError):
    data = {}
if not isinstance(data, dict):
    data = {}
for d in dirs:
    data.setdefault("projects", {}).setdefault(d, {})["hasTrustDialogAccepted"] = True
tmp = p + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2)
os.replace(tmp, p)

c = os.path.expanduser("~/.codex/config.toml")
os.makedirs(os.path.dirname(c), exist_ok=True)
if os.path.exists(c):
    with open(c, encoding="utf-8") as f:
        toml = f.read()
else:
    toml = ""
for d in dirs:
    # A TOML literal string ('...') as Codex writes them, lowercased on Windows like Codex does: in "..." Windows
    # backslashes are escapes, and Codex then can't load its config at all.
    key = "'" + (d.lower() if os.name == "nt" else d) + "'" if "'" not in d else json.dumps(d)
    if f"[projects.{key}]" not in toml and f'[projects."{d}"]' not in toml:
        toml = toml.rstrip() + f'\n\n[projects.{key}]\ntrust_level = "trusted"\n'
tmp_c = c + ".tmp"
with open(tmp_c, "w", encoding="utf-8") as f:
    f.write(toml.lstrip())
os.replace(tmp_c, c)
print("trusted:", *dirs)
