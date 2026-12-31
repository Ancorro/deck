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

- Ask whether the user is the only person with an account on this computer. Any other account on it can open a shell
  through Deck without pairing, so do not install Deck on a shared computer.
- Find the operating system, and whether a Linux shell is running inside WSL.
- Open `http://127.0.0.1:8787/api/me`. If Deck answers, it is already installed: skip to step 3.
- Linux and WSL need Ubuntu 24.04 or later, systemd and sudo. macOS support is experimental and needs
  [Homebrew](https://brew.sh). Windows does not need WSL.
- If you are in WSL, ask whether the user wants Deck in WSL or directly on Windows.

Before you install, tell the user what will change and get their agreement:

- Deck, its encrypted tunnel, and a background service or task that starts them.
- Claude Code, Codex and Pi, if missing. On Windows this happens the first time Deck opens, and Codex needs npm.
- System packages such as tmux and Node.js on Linux and macOS, or Git on Windows, if missing.
- A `~/work` folder, which Claude Code and Codex are set to trust without asking.

## 2. Install

**Linux, WSL or macOS**

```bash
git clone https://github.com/Ancorro/deck ~/deck && bash ~/deck/deploy/install.sh
```

If `~/deck` already has files in it, the clone stops there. Check that the folder is an unmodified clone of
`https://github.com/Ancorro/deck` before you run its `deploy/install.sh`. If it is anything else, ask the user.

Linux asks for the sudo password. If you cannot show that prompt, clone and check the folder yourself, then give the
user the `bash` command to run in their own terminal. Never ask for the password in chat. On macOS, run it without
sudo.

**Windows**, in PowerShell

```powershell
irm https://raw.githubusercontent.com/Ancorro/deck/main/deploy/install.ps1 | iex
```

The Windows programs are not code-signed, so Windows may show a warning. Let the user decide whether to continue.

If an installer fails, read its output and the log, fix the cause and run it again. On Windows, running it again stops
Deck and ends its open sessions, so check with the user first if they have any.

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
   A code lasts five minutes.
   An iPhone uses its browser instead, which needs an `https://` address for Deck through Tailscale or a reverse
   proxy. Read [security.md](https://github.com/Ancorro/deck/blob/main/docs/security.md) and agree on one with the
   user before setting it up.
3. Tap `+` to start an agent.

## Keep it safe

Anyone who gets into Deck has a shell on the computer. Leave pairing on, leave **Skip permissions** off unless the
user asks for it, and do not open or forward port 8787. Let the user approve each device themselves. Tell the user
that Pi runs commands without asking, whatever that setting is.

End with a short summary: what was installed, what you checked, and any step still left for the user.
