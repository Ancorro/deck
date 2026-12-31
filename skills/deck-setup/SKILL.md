---
name: deck-setup
description: Install Deck on this computer, check that it runs, and help the user sign in to their agents and pair a phone. Use when the user asks to set up, install or get started with Deck.
---

# Set up Deck

Deck runs coding agents on the user's own computers and lets them control those agents from a phone or browser.
Set it up on the computer you are running on. Finish when Deck answers locally, the user can start an agent, and
their phone is paired if they want one.

The [installation guide](https://github.com/Ancorro/deck/blob/main/docs/install.md) is the source for anything this
page leaves out. Read [security.md](https://github.com/Ancorro/deck/blob/main/docs/security.md) before changing how
Deck is reached.

## 1. Check the computer

- Find the operating system, and whether a Linux shell is running inside WSL.
- Open `http://127.0.0.1:8787/api/me`. If Deck answers, it is already installed: skip to step 3.
- Linux and WSL need Ubuntu 24.04 or later, systemd and sudo. macOS support is experimental and needs
  [Homebrew](https://brew.sh). Windows does not need WSL.
- If you are in WSL, ask whether the user wants Deck in WSL or directly on Windows.

Tell the user what the installer adds before you run it: Deck, its encrypted tunnel, a service that starts at login,
and on Linux and macOS also tmux, Node.js, Claude Code, Codex and Pi.

## 2. Install

**Linux, WSL or macOS**

```bash
git clone https://github.com/Ancorro/deck ~/deck
bash ~/deck/deploy/install.sh
```

Linux asks for the sudo password. If you cannot show that prompt, give the user the second command to run in their
own terminal, and never ask for the password in chat. On macOS, run it without sudo.

**Windows**, in PowerShell

```powershell
irm https://raw.githubusercontent.com/Ancorro/deck/main/deploy/install.ps1 | iex
```

The Windows programs are not code-signed, so Windows may show a warning. Let the user decide whether to continue.

The installers can be run again safely. If one fails, read its output and the log, fix the cause and rerun it.

## 3. Check that it runs

Open `http://127.0.0.1:8787/api/me` again. The first start on Windows can take a few minutes. If there is no answer:

| System | Where to look |
|---|---|
| Linux or WSL | `systemctl --user status deck deck-iroh` and `journalctl --user -u deck` |
| macOS | `~/Library/Logs/Deck` |
| Windows | `%LOCALAPPDATA%\Deck\server.log` |

WSL stops when idle, which also stops Deck. The installation guide has a scheduled task that keeps it running.

## 4. Hand over to the user

These steps need the user. Give them one at a time.

1. Open `http://127.0.0.1:8787` and sign in to the agents they use under **Settings → General → Logins**.
2. For an Android phone, install the `.apk` file from the
   [latest release](https://github.com/Ancorro/deck/releases/latest). In Deck on the computer, open **Settings** and
   choose **Pair a device**. In the app, tap **Scan a pairing code**, then approve the phone on the computer.
   A code lasts five minutes. For an iPhone, the browser route needs Tailscale; follow the guide.
3. Tap `+` to start an agent.

## Keep it safe

Anyone who gets into Deck has a shell on the computer. Leave pairing on, leave **Skip permissions** off unless the
user asks for it, and do not open or forward port 8787. Let the user approve each device themselves.

End with a short summary: what was installed, what you checked, and any step still left for the user.
