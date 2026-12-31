# Install and update

Quick start: [README](../README.md#get-started). For an agent: [setup skill](../skills/deck-setup/SKILL.md). Access rules: [security.md](security.md).

## Linux or WSL

Needs Ubuntu 24.04 or later and sudo.

```bash
git clone https://github.com/Ancorro/deck ~/deck
bash ~/deck/deploy/install.sh
```

The installer adds system packages, Claude Code, Codex, Pi, and the `deck-iroh` daemon (started before Deck so the
local self-mirror port is ready on first launch), then starts the `deck` user service. You can run it again safely.
No Tailscale is required; passing an optional `https://` URL configures browser access over Tailscale or a reverse proxy.

WSL stops when idle, which stops Deck. To keep it running, add a Windows Task Scheduler task at log on that runs
`conhost.exe --headless wsl.exe -d Ubuntu --exec /bin/sleep infinity`.

## macOS

Experimental: tested by automated installs on Apple silicon, not yet in daily use. Needs [Homebrew](https://brew.sh).

```bash
git clone https://github.com/Ancorro/deck ~/deck
bash ~/deck/deploy/install.sh
```

Don't use sudo. The installer adds tmux, Node.js, uv, Claude Code, Codex, Pi and the tunnel, and starts Deck now and each
time you log in. Open `http://127.0.0.1:8787` in a browser. Logs are in `~/Library/Logs/Deck`.

- Keep the clone out of Desktop, Documents and Downloads: macOS may block background programs from reading them.
- A sleeping Mac can't be reached.
- The Screen tab and Computer mode are not set up on macOS.

To stop Deck and remove it from login:

```bash
launchctl bootout gui/$(id -u)/dev.deck.server; launchctl bootout gui/$(id -u)/dev.deck.iroh
rm ~/Library/LaunchAgents/dev.deck.*.plist
```

## Windows

One-command install in PowerShell:

```powershell
irm https://raw.githubusercontent.com/Ancorro/deck/main/deploy/install.ps1 | iex
```

Or manually (needs [Git for Windows](https://git-scm.com)):

1. Get the server code. Do this before unzipping:
   ```bat
   git clone https://github.com/Ancorro/deck %LOCALAPPDATA%\Deck\server
   ```
2. Download `deck-<version>-windows.zip` from the [latest release](https://github.com/Ancorro/deck/releases/latest) and
   unzip it into `%LOCALAPPDATA%\Deck`. `SHA256SUMS` in the release has its hash.
3. Start Deck and the independent `Deck Iroh` scheduled task at logon and add Deck to the Start menu:
   ```bat
   %LOCALAPPDATA%\Deck\deck.exe install
   %LOCALAPPDATA%\Deck\deck.exe shortcut
   ```
4. Open **Deck** from the Start menu. The first start takes a few minutes.

The log is `%LOCALAPPDATA%\Deck\server.log`. `deck.exe stop` stops Deck and ends its sessions (the independent
`Deck Iroh` scheduled task keeps running).

## Phone

Install `deck-<version>.apk` from the [latest release](https://github.com/Ancorro/deck/releases/latest) (Android 7 or
later, 64-bit ARM). Then [pair it](../README.md#3-pair-the-phone) by scanning the `deck://pair` code. To open mirrored
artifacts in external Chrome while Deck is in the background, enable the background tunnel toggle in the app settings.

## Hosting artifacts, sites, and plugins over iroh

Open [deck.localhost](http://deck.localhost/) on a computer running Deck. One list shows local sites
and sites from connected Iroh peers. Refresh to see new sites.

Deck automatically tries to serve this directory on IPv4 loopback port 80. If another app uses the port
or your account cannot bind it, use [Sites inside Deck](http://127.0.0.1:8787/mirror/) instead.
You can disable the short address with `DECK_SITE_DIRECTORY=0` in `~/.config/deck/env` and restart Deck.

No Tailscale is required to host local sites, HTML reports, or plugin web apps:

- **Temporary artifacts:** run `deck-serve --dir /path/to/site --name "My Report"` (or `--proxy http://127.0.0.1:PORT`).
  On Windows use `deck.exe serve`. The site stays mirrored until the command exits.
- **Persistent sites:** list ports in `~/.config/deck/sites.json`, mapping each port to `{"proxy": "http://127.0.0.1:PORT", "name": "..."}`
  or `{"path": "/abs/dir", "mount": "/", "name": "..."}`.
- **Plugin web apps:** local browser sessions open loopback plugin web apps directly on their own
  `http://127.0.0.1:<plugin_port>` origin, while remote iroh tunnel and cross-host peer sessions automatically mirror
  them onto isolated `http://s<port>.localhost:<tunnel_port>` origins.
- **Optional service forwarding:** configure `[services]` and `allow = ["<peer-key>"]` in `~/.config/deck/iroh.toml`,
  run `deck-iroh reload`, and connect with `deck-iroh dial <host-or-key> <service>`.

## Update

| What | How |
|---|---|
| Linux or WSL | `git -C ~/deck pull && systemctl --user restart deck` (or `POST /api/update` also upgrades `deck-iroh` safely) |
| macOS | `git -C ~/deck pull && launchctl kill INT gui/$(id -u)/dev.deck.server` |
| Windows server | `POST /api/update` (or `deploy/update-all`) pulls code and swaps `deck-iroh.exe` safely; manually run `git -C %LOCALAPPDATA%\Deck\server pull`, then `deck.exe stop` and open Deck again |
| All your hosts | `~/deck/deploy/update-all` (verifies restarted commits and `deck-iroh` process identifiers) |
| Phone app | Install the new APK over the old one |

## Settings file

`~/.config/deck/env`, one `KEY=VALUE` per line. Restart Deck after a change.

| Variable | Default | Effect |
|---|---|---|
| `DECK_HOST_NAME` | computer name | This host's name |
| `DECK_ORIGINS` | none | Extra addresses Deck may be opened from, separated by commas |
| `DECK_AUTH` | `on` | Pairing rule, see [security.md](security.md) |
| `DECK_LOCAL_IPS` | none | This host's own Tailscale addresses, which skip pairing |
| `DECK_PORT` | `8787` | Deck's port. The tunnel uses the next one. |
| `DECK_NOTES` | `~/deck-notes` | Shared machine notes; `inventory.toml` there lists your hosts |
| `DECK_TEMP` | off | `1` on a host that exists for a few hours. It never becomes the main copy or shares its logins. List it with `POST /api/temp-hosts` (`name`, `iroh`, `expires`, and optionally `until`, the latest time `POST /api/temp-hosts/NAME/extend` may reach) |
| `DECK_TEMP_HOST_CMD` | none | Command that starts and deletes temporary hosts, for **Hosts** in the session column. Deck adds `up NAME --hours N [--keep]`, `resume NAME --hours N`, `stop NAME --force`, `down NAME --force`, `reap [NAME...]` (hourly, and after an end time: stop what is over), or `kept` (JSON list of stopped hosts: `name`, `usd_month`). `up` must list the host itself; `--keep` means a machine its provider cannot take back |
| `DECK_SKILLS` | `~/.config/deck/skills` | Shared skills folder |
| `DECK_BRAIN` | (off) | Second brain: a notes wiki with `CLAUDE.md` and `wiki/index.md`. Adds a Brain button beside Model that attaches a chat to it |
| `DECK_NTFY` | none | ntfy topic address for phone alerts |
| `DECK_TRANSCRIBE_URL` | none | Your speech-to-text service for the microphone button |
| `DECK_ACP_CMD` | none | Command that starts another ACP (Agent Client Protocol) agent |
