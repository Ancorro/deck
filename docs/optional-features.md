# Optional features

Deck works out of the box with agent chats, terminals, the tab column and the shelf. Everything on this page is off,
hidden or not installed until you turn it on. Settings are in the page (tap the Deck name); `DATA/env` means
`~/.config/deck/env` on the host, and changes there need a Deck restart. Full details are in the
[reference](guide.md) and [install guide](install.md).

| Feature | What it adds | Turn it on | Default |
|---|---|---|---|
| [Tailscale access](#tailscale-access) | Reach Deck from any browser on your tailnet | `tailscale serve` on the host | Off (the iroh tunnel is used) |
| [Multi-host iroh](#multi-host-iroh) | Several PCs in one tab list over iroh without Tailscale | `iroh = "<key>"` in `inventory.toml` | Tailscale URL only |
| [Machine notes](#machine-notes) | A shared git repository of notes every host and agent reads | `DECK_NOTES`, `inventory.toml`, `infra` | Synced via `infra` |
| [Phone alerts](#phone-alerts) | A notification when an agent finishes or asks a question | `DECK_NTFY` in `DATA/env` | Off |
| [Extra agents](#extra-agents) | OpenCode and agy in the `+` picker | Install the agent | Hidden until installed |
| [Default agent](#default-agent) | `+` starts your usual agent with no picker | Settings → General → New sessions | Off (the picker asks) |
| [Skip permissions (YOLO)](#skip-permissions-yolo) | Agents run commands without asking | Settings → General → New sessions | Off |
| [Scripts](#scripts) | One-tap keys for commands and saved prompts | Settings → General → Advanced → Scripts | Hidden |
| [Agents can see sessions](#agents-can-see-sessions) | Agents list, read and message your other sessions | Settings → General → Advanced → Agents can see sessions | Off |
| [Agents read the shelf](#agents-read-the-shelf) | Agents read your saved items | The shelf's Agents box | Off |
| [Screen tab](#screen-tab) | The host's desktop, streamed over VNC | `vnc.json` | Hidden |
| [Agent browser](#agent-browser) | Headless Chrome for agents, with your logins | `agent-browser.sh` | Not installed |
| [Host dictation](#host-dictation) | Speech-to-text on your own server instead of Google | `DECK_TRANSCRIBE_URL` | Off |
| [OpenCode sampling](#opencode-sampling) | Sampling settings for OpenCode | Harness → Sampling | Off |
| [Client-only PC](#client-only-pc) | A PC that controls others but runs no sessions | Settings → General → Advanced → Host sessions on this PC | Off (every PC hosts) |

## Access

### Tailscale access

The default way in is the iroh tunnel built into the phone app: no account and no open ports. If you already use
[Tailscale](https://tailscale.com), it lets any browser on your tailnet reach Deck.

1. On the host: `sudo tailscale serve --bg 8787`.
2. Install or re-run with the URL: `bash deploy/install.sh https://<host>.<tailnet>.ts.net`.
3. Pair each device as usual. `DECK_AUTH` controls whether tailnet devices must pair ([security](security.md)).

Never point a reverse proxy at port 8787; use the tunnel port 8788 and list it in `DECK_ORIGINS`.

### Multi-host iroh

Copy `~/.config/deck/host-key` (mode 0600) to each host in `inventory.toml` and set `iroh = "<public key>"` (`~/.config/deck/iroh.id`) on each host entry so Deck connects peers over local `deck-iroh connect` forwarders with Tailscale fallback.

Details: [Hosts](guide.md#hosts).

### Machine notes

A git repository of notes (`infra`, synced via `infra/bin/fleet-sync.py` and `deploy/deck-notes`) that every host keeps (`~/infra` or `DECK_NOTES`). Agents started from Deck are pointed at its `AGENTS.md` and `hosts/<host>.md`, and its `inventory.toml` lists Deck hosts. Details: [Machine notes](guide.md#machine-notes).

## Agents

### Phone alerts

1. Add `DECK_NTFY=https://ntfy.sh/<long random topic>` to `DATA/env` and restart Deck.
2. Subscribe to that topic in the [ntfy](https://ntfy.sh) app.

Alerts carry the tab name, state and host only, never terminal text. The topic name is the only protection on
ntfy.sh, so make it long and random, or run your own ntfy server.

### Extra agents

The Linux installer installs Claude Code, Codex and Pi. Others appear in the `+` picker once installed on the host:

| Agent | Install | Notes |
|---|---|---|
| OpenCode | See [OpenCode](guide.md#opencode) | Works without a login on OpenCode Zen's free model |
| agy (Google's Antigravity CLI, command-line interface) | Google's installer | [agy](guide.md#agy) |

### Default agent

`+` normally asks which agent to start, offering only the agents set up on that host. Turn off Settings → General → New
sessions → Choose agent each time and pick a Default agent: `+` then starts it straight away. On a host where that
agent is not set up, the picker still opens. Hold `+` (right-click on a PC) to open the picker anyway.

### Skip permissions (YOLO)

YOLO ("you only live once") mode lets agents run commands and edit files without asking. Settings → General → New sessions →
Skip permissions (YOLO) by default turns it on for new sessions; the New session sheet and each agent key have their
own toggle. Use it only in folders where a mistake is cheap.

### Scripts

One-tap keys at the top of the tab column. A key runs a shell command or starts an agent with a saved prompt.
Turn on Settings → General → Advanced → Scripts, then tap `+` to add one, or let an agent write and test the script for you
(**Or have an agent build it**). Keys sync to every host. Details: [Scripts](guide.md#scripts).

### Agents can see sessions

Settings → General → Advanced → Agents can see sessions lets agents list your sessions on every host, read their recent output
and send them messages. Messages between agents are outlined in both chats. Deck does not check who sent a message,
so this is a convenience, not a security boundary. Details: [Agents can see sessions](guide.md#agents-can-see-sessions).

### Agents read the shelf

The Agents box on the shelf lets agents on the host read your saved replies and documents. Agents can always pin
pages and link files to the shelf; this box only controls reading.

## Host extras

### Screen tab

Streams the host's desktop with noVNC (VNC: Virtual Network Computing). You run a VNC server on loopback and a
websockify bridge, then describe them in `DATA/vnc.json`. View-only unless Control is ticked. Setup:
[screen.md](screen.md).

### Agent browser

Headless Chrome for agents through Playwright MCP (Model Context Protocol), with your site logins.

- Linux: `bash deploy/agents/agent-browser.sh`.
- Windows: `powershell -ExecutionPolicy Bypass -File deploy\agents\agent-browser.ps1`.

Run `agent-chrome` to sign in to sites once; every agent context then loads those cookies.
Details: [Agent browser](guide.md#agent-browser).

### Host dictation

The PC mic button uses the browser's speech recognition, which in Chrome sends audio to Google. Set
`DECK_TRANSCRIBE_URL` in `DATA/env` to a speech-to-text endpoint that takes a POSTed audio file and returns
`{"text"}` (for example WhisperWriter's `/transcribe`), and the host transcribes instead. Optionally set
`DECK_TRANSCRIBE_CMD` in `DATA/env` to start or restart the speech-to-text server automatically on demand if it stops.
The phone app always uses Android's on-device recognizer where available.

### OpenCode sampling

For OpenCode only. Harness → Sampling sets temperature, top_p and top_k. Details: [OpenCode](guide.md#opencode).

### Client-only PC

Settings → General → Advanced → Host sessions on this PC, off. The PC controls your other hosts in `inventory.toml` but starts no sessions of
its own. A new install asks on first open.
