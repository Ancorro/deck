# Developing Deck

Design and build status: [ARCHITECTURE.md](../ARCHITECTURE.md). Contribution rules: [CONTRIBUTING.md](../CONTRIBUTING.md).

## Repository layout

| Path | Role |
|---|---|
| `deck/` | Python backend. `server.py` starts the web server; the API is the package `deck/api/` (`app.py` builds the application from every route module, `__init__.py` holds the shared request helpers, `access.py` guards and pairing, `host.py` page/settings/models/logins/updates, `sessions.py` sessions/agents/keys/runs/streams, `terminal.py` terminal/chat WebSockets and uploads, `shelf_board.py` shelf/board/skills/code views, `git.py` Git status/diff/actions/checkpoints, `web_proxy.py` external Web view probe/proxy, `transcribe.py` speech-to-text proxy/WebSocket, `plugins.py` plugins and MCP Apps, `site_peers.py` site sync and `/peer` proxy). Host modules: `config.py` (paths, environment, platform), `store.py` (atomic file I/O and shared `TrashStore`), `settings.py` (settings and their defaults), `agents.py` (agent command lines and Deck context), `buttons.py` (script keys), `sessions.py` (sessions: tmux, and chats through `bridges.py`), `bridges.py` (chat bridges run detached: start, list, stop), `session_trash.py`, `session_move.py`, `projects.py`, `screen.py`, `computer_mcp.py` (a Computer session's desktop tools), `auth.py` (pairing), `site.py` (revisioned snapshot replication), `links.py` (`inventory.toml` iroh tunnel forwarders), `plugins.py`, `chrome_window.py`, `chrome_pane.py`, `shelf.py`, `board.py`, `alerts.py`, `code.py`, `git.py`, `skills.py`, `logins.py`, and `cli.py` (`deck-key`). |
| `deck/bridge/` | Chat sessions: the bridge between an agent and the chat, run detached by `deck/bridges.py` (`main.py` CLI entry point, `protocol.py` typed command/event wire protocol, `util.py` shared platform/JSON/process/ACP helpers, `adapter.py` shared adapters + `JsonRpcAdapter`, `bridge.py` event log and command loop, `acp.py` shared ACP adapter + generic third-party ACP agents, `agy.py` ACP subclass, plus `claude.py`, `codex.py`, `opencode.py`, `pi.py`, and `hooks.py` for Claude's hooks and status line). `deck/chat_bridge.py` runs each chat; it puts the checkout on `sys.path` and calls `main.main`. |
| `deck/static/` | The web page, served as static files with no build step: `index.html`, `style.css` (palette tokens, layout, and component rules), `sw.js` (service worker), `screen.js` (Screen tab), `manifest.webmanifest`, plus `dom.d.ts` and `types.d.ts` for type checking. |
| `deck/static/app/` | The page script as native ES modules (`"type": "module"` in `package.json`), loaded from `/static/app/14-start.js`: `01-core` (shared agent config, helpers, shared state, the API, polling), `02-prefs` (settings that shape the page, theme, views, PC columns), `03-pairing` (devices and pairing), `04-pad` (script keys, the ask sheet, the key editor), `05-tabs` (the tab column, new sessions, session trash), `06-terminal` (xterm.js, input, touch scrolling), `07-chat` (chat sessions and their events), `08-markdown`, `09-composer` (the message box: tool row, Harness, Send, dictation, drafts, attachments), `10-shelf` (the shelf, documents onto it, the project bar, the Board), `11-review` (Review, inline skill editing, and Web panes), `12-code` (Code view + CodeMirror 6 editor), `13-plugins` (plugins and MCP Apps UI), `13-settings` (hosts, Settings), `14-start` (boot). |
| `deck/win/` | Phone screen for the Screen tab on WSL hosts ([screen.md](screen.md#phone-screen-wsl-hosts)): `phonescreen.ps1` turns a Windows virtual monitor on, off and to the phone's size, compiling `DeckDisplay.cs` at run time. |
| `tunnel/` | iroh tunnel, Rust crate `deck-tunnel`: the `deck-iroh` binary for hosts, and a `cdylib` (`libdeck_tunnel.so`) that the Android app calls through the Java Native Interface (JNI). |
| `app/` | Android app (Capacitor): `www/` (host list page), `native/` (`MainActivity`, Dictation, Tunnel and Hosts plugins, copied into the generated `android/` by `build.sh`), `build.sh`, `push.sh` (build and install over Android Debug Bridge (adb)). |
| `desktop/` | PC app, Go, standard library only: `deck run`/`open`/`stop`/`install`; `msys-kit.sh` builds the MSYS2 tmux kit for Windows. |
| `deploy/` | `install.sh` (Linux and Windows Subsystem for Linux (WSL)), `windows-setup.py`, systemd units `deck.service` and `deck-iroh.service`, the `deck-key`, `deck-notes` (delegating to `infra/bin/fleet-sync.py`) and `deck-pair` commands, `update-all`, `cdn-sri`. |
| `deploy/agents/` | Deck agent setup helpers: folder trust (`trust.py`), Pi session naming (`pi-name.ts`), OpenCode sampling plugin, and the key builder's rules (`deck-keys/`). Agent skills, rules, statuslines, and browser login sync live in `infra`. |
| `tests/` | Python tests (`test_*.py`), browser behavior tests (`*.test.cjs`, `node --test`), and the runner `run.sh`. |
| `docs/` | User docs: `user-guide.md`, `optional-features.md`, `guide.md` (reference), `install.md`, `security.md`, `screen.md`, this file. |
| `.github/` | Workflows `ci.yml` and `release.yml`, issue and pull request templates. |
| `pyproject.toml` | pytest settings only (`asyncio_mode = "auto"`). |

## Tests

Run the relevant group for each patch:

```sh
bash tests/run.sh [GROUP] [pytest args]
```

| Group | Runs |
|---|---|
| `frontend` | `node --test tests/*.test.cjs` only. |
| `bridge` | `test_chat_bridge.py`, `test_adapters.py` (Pi, Codex, OpenCode, the shared adapter, each agent's command line), `test_agent_errors.py`, `test_agy.py`, `test_claude*.py` |
| `server` | `test_server*.py` |
| `core` | `test_core.py`, `test_saves.py`, `test_session_move.py` |
| `lint` | `ruff check deck deploy tests` (settings in `ruff.toml`) and `node --check` on every page script. |
| `live` | `live_agents.py`: each installed agent CLI for real (one short turn, its `/model` menu), started as Deck starts a chat. Spends one small model call per agent; `DECK_LIVE_AGENTS=codex,pi` picks some. Not part of `all`. Run it after updating an agent CLI. |
| `all` (default with no arguments) | `frontend`, then all of `tests/`. |
| none, flags only (e.g. `-k stop`) | All Python tests in `tests/`, filtered; no frontend. |
| none, with a pytest path | Only the given Python tests, e.g. `bash tests/run.sh tests/test_claude_stop.py` or `tests/test_core.py::test_name`. |

- `test_site.py` (the site's journal, roles, snapshots) is in no named group; only `all` or an explicit path runs it.
- Flags filter the group: `bash tests/run.sh bridge -k stop`. An explicit path replaces the group's default paths.
- A frontend-only patch does not need the Python suite. Use `all` for shared changes.
- Requirements: `uv` (fetches Python 3.12, `aiohttp`, `qrcode`, `pytest`, `pytest-aiohttp`, `pytest-asyncio`) and Node.js for `frontend`. On Windows (`OS=Windows_NT`, Git Bash or MSYS2 bash) it adds `pywinpty` and falls back to `uv.exe` in the checkout's parent folder.
- Isolation: the runner unsets `TMUX` and `TMUX_PANE` and points `TMUX_TMPDIR`, `LOCALAPPDATA`, `HOME` and `DECK_DATA` at a temp folder, so tests never touch a real Deck's tmux server or data. Running `python -m pytest` directly skips this; set the same variables yourself.
- `live` keeps the real `HOME` (the agents' logins) but gives Deck a temp `DECK_DATA`, its own pytest `--basetemp` (unless you pass one) and its own tmux server (`DECK_LIVE_TMUX`), stopped at the end. On Windows it uses the checkout's `msys` kit, else the installed server's.
- The chat bridge tests look up `claude` on `PATH` (they never run it).
- Add regression tests for features when practical. Fix or remove broken or skipped tests; never keep them. Check user interface (UI) and agent changes live too.

Running a test Deck next to a real install: `bash tests/test-deck.sh start|stop|url|log [PORT]` (`DECK_PORT=8790`, temp `HOME`, `USERPROFILE`, `DECK_DATA`, `LOCALAPPDATA`, `TMUX_TMPDIR`; stopped by pid file); details in [install.md, Testing next to a real install](install.md#testing-next-to-a-real-install).

### Continuous integration (CI)

`.github/workflows/ci.yml` runs on pushes to `main`, pull requests, and by hand (Actions → CI → Run workflow):

- `checks` (`ubuntu-latest`): lint (`ruff` + `node --check`), browser behavior tests (`node --test`), and `desktop/` Go vet, tests, and Windows/macOS cross-compile checks.
- `smoke` (`ubuntu-latest` and `macos-latest`):
  1. All of `tests/` with pytest (including `pillow`), with a stand-in `claude` on `PATH`.
  2. Starts `python -m deck.server`, creates a shell button through `/api/buttons`, runs it, and checks that the session appears in `/api/sessions`.
  3. Checks that the tunnel port (8788) returns 401 for `/api/sessions`, `/api/settings` and `/api/devices`.

## Content delivery network (CDN) libraries and Subresource Integrity (SRI)

The page loads libraries from jsDelivr and cdnjs, each pinned to a `sha384` hash. A file whose hash doesn't match won't load.

| Where | What is pinned |
|---|---|
| `deck/static/index.html` | `integrity` on `<script>` and stylesheet tags (xterm.js, addon-fit, KaTeX); the import map's `integrity` block for modules (noVNC `rfb.js` and every module it imports, CodeMirror 6). |

After changing a library version, run `deploy/cdn-sri` and paste its output over the old hashes. It prints:

- Classic files: one hash per CDN `.js`/`.css` URL found in `index.html` and `app/*.js`.
- Import map: the module list in `MODULES` (noVNC `rfb.js`, CodeMirror 6 packages), followed through relative imports, as a JavaScript Object Notation (JSON) `integrity` object.

A new module URL must be added to `MODULES` in `deploy/cdn-sri`.

## Releases

`.github/workflows/release.yml`. Plain pushes never build.

| Trigger | Builds |
|---|---|
| Run by hand (Actions → release → Run workflow) | `app` always; tunnel and Android package (APK) when the `tunnel` and `apk` inputs are ticked. Results are run artifacts only. |
| Push a tag matching `v*` (e.g. `v0.1.0`) | All jobs, then a draft GitHub release of that tag titled `Deck <tag>`; publish it on GitHub. |

| Job | Runner | Output |
|---|---|---|
| `app` | `windows-latest` | `go vet` and `go test` on `desktop/`; `deck.exe`, `uv.exe` and the MSYS2 kit in `server/msys` (artifact `deck-windows`). Also cross-compiles `desktop/` for Linux and macOS arm64 as a build check (not uploaded). |
| `tunnel` | `windows-latest` | `deck-iroh.exe` (artifact `deck-iroh-windows`). |
| `tunnel-linux` | `ubuntu-22.04` (x86_64), `ubuntu-22.04-arm` (aarch64) | `deck-iroh-linux-<arch>`, built on 22.04 for older glibc; `install.sh` downloads these. |
| `apk` | `ubuntu-latest` | `app/build.sh` with `DECK_APP_VERSION` set: no host list, release-signed when the secrets `DECK_KEYSTORE_B64` and `DECK_KEYSTORE_PASS` exist (key alias `deck`), otherwise debug-signed. |
| `release` | `ubuntu-latest` | Needs all four jobs. Attaches `deck-<tag>-windows.zip` (app, `deck-iroh.exe`, `NOTICE`, `LICENSE`), the Linux tunnels, the APK only if release-signed, and `SHA256SUMS`. |

Local builds: [install.md, PC app](install.md#pc-app) and [Phone app](install.md#phone-app).

## Roadmap

Ideas, not done and not promised:

- A Windows installer and a code-signed `deck.exe`.
- The in-page host switcher lists `inventory.toml` uniform resource locators (URLs) and iroh forwarders; add ad-hoc hosts the phone app reaches over iroh outside the inventory.
- Optional features stay off until set up: a feature this host or connection lacks is hidden or says why, never an empty panel. Done for Screen; other features not yet checked.
- Failover without Tailscale: the phone app learns a host's iroh key only after opening that host or another host sharing the same `inventory.toml`, so failover reaches only those.
- Notifications while the app is closed: Firebase Cloud Messaging (FCM), or a foreground service holding the iroh connection. Today alerts go through ntfy ([Phone alerts](guide.md#phone-alerts)).
