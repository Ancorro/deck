# Deck

[![CI](https://github.com/Ancorro/deck/actions/workflows/ci.yml/badge.svg)](https://github.com/Ancorro/deck/actions/workflows/ci.yml)

**Remote Control Distributed Agents.** Run coding agents on your own computers and control them from your phone or
a browser.

Start Claude Code, Codex, OpenCode, Pi, Gemini (agy), or any ACP (Agent Client Protocol) agent on any of your PCs,
then watch, answer and steer them from anywhere. Every agent runs as its own process on the PC, detached from Deck,
so it keeps working when your phone sleeps or loses signal and when Deck restarts. No cloud account, no open ports:
the phone app reaches your PCs through an encrypted peer-to-peer tunnel.

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/img/pad-dark.png">
    <img src="docs/img/pad.png" alt="A phone with the tab column open over a chat: the Scripts section and each PC's sessions" width="260">
  </picture>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/img/terminal-dark.png">
    <img src="docs/img/terminal.png" alt="A Claude chat on a phone, with the key row and message box" width="260">
  </picture>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/desktop-dark.png">
  <img src="docs/img/desktop.png" alt="Deck on a PC: the tab column with sessions and scripts, a Claude chat, and the shelf">
</picture>

## What it does

- **Agents as chats.** Streamed replies, inline tool rows, expandable thinking blocks, live step checklists, a
  customizable status line, and native question and permission prompts as buttons. Supports Claude Code, Codex,
  OpenCode, Pi, Gemini (`agy`, Google's Antigravity CLI, command-line interface), and generic ACP (Agent Client
  Protocol) agents.
- **Sessions that survive.** Close the phone, lose signal or restart Deck; the agent keeps going and the chat is
  there when you come back. Closed chats wait in **Archive** for 30 days.
- **Code and Git beside the chat.** Edit project files on any host in Code view (CodeMirror 6), inspect changes in the
  **Files | Git** sidebar with an editable inline diff, stage/commit/pull/push/open PRs (pull requests), and optionally
  start sessions in Git worktrees or take automatic per-turn Git checkpoints.
- **All your PCs in one list.** Add hosts in your machine notes `inventory.toml` and their sessions share one tab
  column, with no main host. Move a chat to another PC mid-conversation.
- **A board for every agent.** Agents post notes, links, lists and status cards to one shared filterable card grid
  (opens beside Chat on a PC, full-screen on a phone); each project keeps one status card that every session updates.
- **Terminals too.** A shell with a key row (Esc, Tab, arrows, ^C) and swipe scrollback.
- **A shelf beside the chat.** Save replies, pin pages, add documents, and browse or edit shared skills; read them in
  Review beside the chat on a PC (with a Source / Rendered toggle for Markdown).
- **Private by default.** Deck listens only on the PC itself. Only devices you pair get in, with a one-time code you
  approve.

## Get started

You need a PC to run Deck (Linux, Windows Subsystem for Linux (WSL) or Windows) and an Android phone or any phone
browser.

### 1. Install Deck on a PC

**Linux or WSL** (Ubuntu 24.04 or later):

```bash
git clone https://github.com/Ancorro/deck ~/deck
bash ~/deck/deploy/install.sh
```

The installer asks for sudo once, installs tmux, Claude Code, Codex, Pi and the tunnel, and starts Deck as a
background service. Then sign in to `claude` and `codex` once.

**Windows** (no WSL): clone this repo into `%LOCALAPPDATA%\Deck\server` first, then unzip
`deck-<version>-windows.zip` from the [latest release](https://github.com/Ancorro/deck/releases/latest) into
`%LOCALAPPDATA%\Deck`, run `deck.exe install` and `deck.exe shortcut`, and follow
[the PC app steps](docs/install.md#pc-app). The executable is not code-signed, so Windows may warn on first run.

### 2. Get the phone app

Install `deck-<version>.apk` from the [latest release](https://github.com/Ancorro/deck/releases/latest), or
use any phone browser and "Add to Home screen". The app is needed for the no-account tunnel; a browser works over
[Tailscale](docs/optional-features.md#tailscale-access).

### 3. Pair the phone

1. On the PC, open `http://127.0.0.1:8787`, tap the Deck name at the top, then Settings → General → More → Devices → Pair a device (or
   run `deck-pair`).
2. In the app, tap **Scan a pairing code** and scan the QR code.
3. Approve the phone on the PC.

That's it: tap `+` to start an agent. The [user guide](docs/user-guide.md) walks through everyday tasks.

## Optional features

Off or hidden until you set them up. Details and steps: [docs/optional-features.md](docs/optional-features.md).

| Feature | What it adds |
|---|---|
| Multi-host tab list | Several PCs in one Deck, chats that move between them |
| Phone alerts | A notification ([ntfy](https://ntfy.sh)) when an agent finishes or asks you something |
| Tailscale access | Reach Deck from any browser on your tailnet |
| Scripts | One-tap keys for commands and saved prompts, with optional input fields and file downloads |
| Skip permissions (YOLO, "you only live once") | Agents run commands without asking; off by default |
| Agents can see sessions | Agents read and message your other sessions |
| Git worktrees and turn checkpoints | Opt-in isolated worktrees per session and hidden per-turn snapshot refs with safe rollback |
| Machine notes | One shared notes repository every host and agent reads |
| Screen tab and Computer mode | Your PC's desktop beside Chat over VNC (Virtual Network Computing), plus desktop control via MCP (Model Context Protocol) for any agent |
| Agent browser | Headless Chrome for agents, signed in to your sites |
| More agents | OpenCode, Gemini (`agy`), and any ACP (Agent Client Protocol) agent via `DECK_ACP_CMD` |

## Guides

| For | Read |
|---|---|
| Everyday use | [User guide](docs/user-guide.md), and the in-app Guide (Settings → General → More → Guide) |
| Turning features on | [Optional features](docs/optional-features.md) |
| Every screen, setting and route | [Reference](docs/guide.md) |
| Installing, updating, ports and environment variables | [Install guide](docs/install.md) |
| Who can get in, and how | [Security](docs/security.md) |
| Coding agents working on or inside Deck | [Agent guide](AGENTS.md) |
| Contributors | [Development](docs/development.md), [Contributing](CONTRIBUTING.md), [Architecture](ARCHITECTURE.md) |
| What changed | [Changelog](CHANGELOG.md) |

## Security

Deck gives whoever gets in a shell on your PC, so it is locked down by default: it binds to the PC's loopback address
only, the tunnel always requires a paired device, and agents ask before running commands unless you turn on YOLO.
Never point a reverse proxy at port 8787. Read [docs/security.md](docs/security.md) before exposing Deck any other
way. Report vulnerabilities as described in [SECURITY.md](SECURITY.md).

## Status

Deck is young and changes often. It is used daily on Linux (including WSL) and Windows with Android phones. Not
supported yet: an iOS app, a bundled tmux for macOS, a Windows installer and a code-signed Windows
executable. Features marked experimental may change or be removed.

## Sources and attribution

Deck builds on other people's work, each under its own license:

- Server: [aiohttp](https://github.com/aio-libs/aiohttp), [qrcode](https://github.com/lincolnloop/python-qrcode),
  [pywinpty](https://github.com/andfoy/pywinpty) on Windows, [tmux](https://github.com/tmux/tmux) for terminals,
  and [uv](https://github.com/astral-sh/uv) to install them.
- Page (loaded from public CDNs, pinned by hash): [xterm.js](https://github.com/xtermjs/xterm.js),
  [KaTeX](https://github.com/KaTeX/KaTeX), [noVNC](https://github.com/novnc/noVNC),
  [CodeMirror 6](https://codemirror.net/) (including `@codemirror/merge`).
- Tunnel: [iroh](https://github.com/n0-computer/iroh) by n0.
- Phone app: [Capacitor](https://github.com/ionic-team/capacitor) and [jsQR](https://github.com/cozmo/jsQR)
  (bundled in `app/www/vendor/`).
- Windows PC app and build: Go standard library (Chrome/Edge app mode) and programs from
  [MSYS2](https://www.msys2.org).

Licenses for each are in [NOTICE](NOTICE).

## License

MIT, see [LICENSE](LICENSE). Third-party notices: [NOTICE](NOTICE).
