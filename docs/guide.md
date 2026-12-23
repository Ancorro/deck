# Deck reference

Deck is a web app that runs coding agents and shells in tmux sessions on one or more hosts and lets you control them from a phone or a PC (personal computer) browser. This document describes every screen, setting, file and HTTP (Hypertext Transfer Protocol) route. Installation, ports and server environment variables are in [install.md](install.md); access control is in [security.md](security.md).

Conventions: "PC" means a screen at least 1100 pixels wide driven by a mouse; "phone" means anything narrower. `DATA` is the data folder, `~/.config/deck` unless `DECK_DATA` is set.

## Contents

- [Overview](#overview)
- [Interface](#interface)
- [Sessions](#sessions)
- [Agents](#agents)
- [Button types](#button-types)
- [Key builder](#key-builder)
- [Agent context](#agent-context)
- [Board](#board)
- [Shelf](#shelf)
- [Documents and Review](#documents-and-review)
- [Settings](#settings)
- [Hosts](#hosts)
- [Skills](#skills)
- [Machine notes](#machine-notes)
- [Phone app](#phone-app)
- [Phone alerts](#phone-alerts)
- [Screen tab](#screen-tab)
- [Computer sessions](#computer-sessions)
- [Agent browser](#agent-browser)
- [Reference](#reference)

## Overview

| Item | Value |
|---|---|
| Server | `python3 -m deck.server`, bound to `127.0.0.1:8787` (`DECK_HOST`, `DECK_PORT`) |
| Tunnel port | `127.0.0.1:8788` (`DECK_TUNNEL_PORT`); `deck-iroh` forwards here |
| Linux, including WSL (Windows Subsystem for Linux) | `deck` and `deck-iroh` systemd user services |
| Windows | Run by the PC app; sessions use the bundled MSYS2 tmux |
| Sessions | Agent chats: detached bridge processes; terminals and script keys: tmux sessions. Both survive Deck restarts and updates |
| Clients | Deck Android app, or any browser (installable with "Add to Home screen") |

Ways in:

| Path | Needs | Reaches |
|---|---|---|
| iroh | The Deck phone app; no account, any network. See [iroh tunnel](install.md#iroh-tunnel) | The tunnel port; pairing is always required |
| Tailscale | `tailscale serve` in front of port 8787, giving `https://<host>.<tailnet>.ts.net` | Phone app or any browser |
| SSH (Secure Shell) | Any SSH client | `tmux attach -t <name>` |

The Android app (`app/`, see [Phone app](install.md#phone-app)) is downloadable from the host after `app/build.sh` has built it (or a release's APK was placed at `deck/static/deck.apk`): Settings → General → More → App. In an Android browser it downloads; in the app itself, which can't save downloads, it shows a link for the phone's browser, good for 10 minutes (`POST /api/app/link`). Dependencies and versions: [Dependencies](install.md#dependencies).

## Interface

### Header

| Element | Behaviour |
|---|---|
| Name | The active site host's alias (Settings → Hosts → Names and colours; falls back to this host when single-host or no writer is known), else the Deck's name (Settings → General → Deck → Name), else the host name. Tap to open Settings |
| Power LED (light-emitting diode) | The active site host's colour (see [Hosts](#hosts)) |
| View tabs | Chat; Review (native built-in Review + Shelf plugin); Code (PC only); Plugins ▾ dropdown (enabled external UI plugins); Stream (Desktop VNC and embedded native Browser modes); Board |
| Readout | `NO LINK` when the host is unreachable. Hidden otherwise |
| PC buttons | Layouts (UI size 75–150%, UI text 75–150% and Text size, then save the current layout as a button: the columns plus those three sizes, all restored by its button; each saved one has Edit: Rename, Save current layout here, Delete. Right-clicking a layout's button opens the same menu), Keys and message box (hides both; not shown in chats) |
| Bug (top right) | Type what went wrong; starts your Default agent (YOLO) in Deck's checkout to fix it and commit locally |

Opening Deck always lands on Terminal. It restores the session last open on any device of the same class (phones share one, PCs another; phone app or browser), else the newest running session, else a new shell.

A browser on a mouse-driven screen gets the PC layout at the plain URL (Uniform Resource Locator). `/?pc` forces the PC layout and `/?pc=0` forces the phone layout; the choice is remembered per browser.

### Tab column

The column left of the terminal. Shut, it is a strip of tab icons (on a PC, each with the start of its title under it); tap it or `›` to open it (over the screen's edge on a phone, beside it on a PC; remembered per browser).

Contents, top to bottom:

1. **`+`**: opens New session: Terminal and each agent set up on that host (Claude, Codex, OpenCode, Pi, Gemini (agy); `agents` in `GET /api/settings`, cached per remote host so repeat opens appear immediately while refreshing in the background). Picking an agent opens a local draft chat tab immediately (changing agent, model, effort, or folder on a draft stays local until the first message is sent, which spawns the host bridge). With Settings → General → New sessions → Choose agent each time off (`agentpick`), `+` skips the picker and opens Default agent (`agent`), falling back to the picker on a host where that agent is not set up. With Default agent set to **Last used** (`agentlast`), every agent session started (from `+` or the picker) saves its agent as `agent`, so the next `+` opens the agent used last. Holding `+` (or right-clicking it on a PC) always opens the picker.
2. **Session tabs**, oldest first. With more than one host, tabs are grouped under each host's name (this host first, "offline" when unreachable), each group with its own `+`.
3. **Scripts**: opens the **Scripts** modal (`#scriptsdlg`) with all script keys and **+ New script** (shown when Settings → General → Advanced → Scripts is on or any script exists; see [Scripts](#scripts)).
4. **Archive**: closed agent chats (see [Closing a session](#closing-a-session)).

Tab appearance:

- The agent logo takes a colour derived from the session name (the same on every screen); the open tab is washed in that colour.
- Text is the title the program set (for example the Claude, Codex, OpenCode or Pi task name), else the script's name for a script key, else the folder. Long titles scroll like a ticker on touch screens and end in "…" on a PC (full title in the tooltip).
- Orange: the session needs you. Small dot: it is waiting for you.

Tab actions:

| Action | Effect |
|---|---|
| Drag a tab | Reorders (mouse: immediately; touch: after a hold). Order is shared (`tabs`) |
| Right-click (PC) or hold without moving (touch) | Opens the tab menu: Rename, Move host (agent chats), Arrange (touch), Close |
| Click a host name | Folds that host's tabs away, showing a count (`hostshut`) |

### Tab folders

| Action | Effect |
|---|---|
| Drop a tab on the middle of another | Makes a folder of the two |
| Drop a tab on a folder header, or just under an open folder's header or tabs | Adds it |
| Drag a tab out (above the folder, or between other tabs) | Removes it |
| Click a header | Opens or shuts the folder |
| Right-click (PC) or long-press a header | Rename |

A shut folder lights up when a tab inside is open or needs you. Folders are shared (`tabfolders`).

### Scripts

| Action | Effect |
|---|---|
| Tap a script key | Runs it; output shows live in a window (Stop, Open in terminal, Close) |
| Tap an agent key | Opens its session, or starts one; a key with no saved prompt asks first (see [Button types](#button-types)) |
| Hold, release | Edit (Delete is in the editor) |
| Hold, drag | Move. Order is saved as `pad`; new keys land after their default neighbour |
| Right-click (PC) | Run / Edit / Delete (Delete asks for a second click) |

A shell key whose command uses `$1`, `${1}` or `$@` (or `$2`...) asks for an argument on tap. Its editor's **Fields** (comma-separated, e.g. `Link, Size in MB`) gives it one box per field, passed as `$1`, `$2`...; a blank box stays in its place, as an empty argument. The editor's **Run on** picks the host a key runs on. Keys are stored in `DATA/buttons.json` and sync to every host.

An agent key can also carry optional harness flags in `buttons.json`: `clean: true` runs the agent as a plain chat pipe without Deck's context prompt, timestamps, environment variables, plugins, or saved default model/effort; `wsl: true` runs the bridge inside WSL (Windows Subsystem for Linux) on Windows; `bin` or per-agent `bins` (`{"opencode": "...", "claude": "..."}`) selects a wrapper binary; and `pick_agent: true` (with an optional `agents` list) shows the agent picker in the launch dialog so each run can pick which agent to launch.

A script hands files to the device that pressed its key through the folder in `$DECK_OUT` (`DATA/runs/<session>.files`). While its window is open, Deck starts a browser download or saves the file to Documents/Deck in the phone app. **Save on this device** lets you save it again and choose a location in browsers that offer a save dialog. Deck leaves `.<file>.saved` beside the file after handing it off to the browser or writing it in the app, so the script can wait for that and use a fallback if no window picks it up. Write a file as a dotfile (`.<file>.part`) and rename it when done: dotfiles aren't offered. Routes: `GET /api/sessions/{name}/text` lists them (`files`), `GET .../files/{file}` and `POST .../files/{file}/saved`. The folder goes when the session closes.

### Terminal input

**Key row** (phone, or PC with the message box off): Harness, Esc, Tab, ⇧Tab, ^C, ↑ ↓ ← →, ⏎. Settings → Appearance → Quick keys picks which show (`hidekeys`).

**Message box**: type and Send (adds Enter). One tap on Send submits on finger lift and closes the keyboard. Text is kept if the terminal is disconnected. With a keyboard, Enter sends, Shift+Enter inserts a newline, and Up/Down arrows cycle through previous messages sent in that session (preserving your current draft when stepping back down; works in both the main composer and PC Split Chat, while yielding to the `/` or `@` autocomplete menu when open and to multi-line cursor movement once you edit or move the caret inside a message). In a chat, Ctrl+Enter (Cmd+Enter on a Mac) sends the waiting messages now, as their Send now does, with the box's text if any. On a PC the box is a compact bar with Harness and Resume on the left, and Model, Effort, Mode (all chats except Pi), `+` (attach files, chats), mic and Send on the right. On a phone `+` sits left of the box. Settings → Appearance → Message box off hides it; phones then type straight into the terminal.

**Harness** pop-up:

| Item | Where | Effect |
|---|---|---|
| Compact, Resume | All agents | Types `/compact` or `/resume` + Enter (chats: the bridge's own call) |
| New, Model, Effort, Mode | Chats | `/new`, `/model`, `/effort`, `/mode` (Mode on all agents except Pi) |
| Sampling | OpenCode | See [OpenCode](#opencode) |
| Project | All | Sets the session's project (see [Projects](#projects)) |
| Restart | Agents | Relaunches the agent in its folder with the same YOLO (skip permissions) setting, continuing its conversation (see [Restart](#restart)) |
| Copy text | All | Last 2000 lines as plain text in a dialog: long-press to select; Copy all / Copy selection |
| Move host | Agent chats | See [Move host](#move-host) |

**Scrolling**: swipe the terminal to browse history; it follows the finger and keeps going after a flick. Shells scroll tmux scrollback; full-screen apps such as Claude Code receive mouse-wheel events. Tapping the terminal does not open the keyboard (tap the message box). On touch screens taps and swipes never reach the program as mouse clicks. Scrolling to the bottom or typing resumes live output.

**Mic** (PC only; phones use the keyboard's dictation): dictates into the message box with the browser's speech recognition (Chrome sends audio to Google; needs mic permission). With `DECK_TRANSCRIBE_URL` set in `DATA/env`, the browser records until tapped again and the host transcribes instead; Google is not used. The endpoint takes a POSTed audio file and returns `{"text"}` (for example WhisperWriter's `/transcribe`) and optionally accepts live 16 kHz PCM over WebSocket at `/ws`. Set `DECK_TRANSCRIBE_CMD` in `DATA/env` to let Deck start or restart a stopped local speech-to-text server on demand when it is unreachable. In the phone app, where the mic button shows, the app's Dictation plugin is used (see [Phone app](#phone-app)).

### PC layout

The tab column, the terminal and, in chats, the shelf sit side by side and fill the window, the tab column at its left edge and the shelf at its right, with no margins. Column flags are shared (`layout`); saved layouts are `layouts`.

### Code view (PC)

Puts the chat on the left, a code editor in the middle and, in the shelf's place, a file tree of the folder the open session works in: the folder its agent last reported (`PUT /api/sessions/<name>/project {folder}`, which Deck's agent note asks agents to call when they move to a repo), else the one it started in. The tree is on that session's host, through `/peer/<host>` for another host's. The path box at its top shows the folder (a long path shows its end); type another folder and press Enter to show it instead (it stays until ⌂ goes back to the session's folder), ↑ goes up one folder, ↻ reads it again. Build and cache folders (`.git`, `node_modules`, `.venv`, `__pycache__` and the like) are listed dimmed and start shut.

If an agent outputs a `file://` Markdown link (or bare `file://` URL), Deck decodes it into a clickable file button showing the clean label (with the decoded path on hover) and opens a confirmation dialog (`#filedlg`, backed by `GET /api/file/info` and `GET /api/file` on the session's host) before any download — offering **Copy path**, **Open in Code** (for text files on PC, jumping to `#L<line>` if present), **Open in tab** (for PDFs, images, and plain text), and **Download**.

A file opens as a tab in the editor (CodeMirror 6, loaded from jsDelivr the first time, every module pinned by hash): syntax colours for about 40 languages, line numbers, folding, search (Ctrl+F), multiple cursors and bracket matching. **Ctrl+S** or **Save** writes the file on its host, keeping its line ends (CRLF stays CRLF) and byte-order mark; a tab with unsaved edits shows ● and asks for a second × before it closes, and Deck's reload after an update waits for it. Each save names the version it started from: when an agent changed the file meanwhile, the host refuses the save and a bar offers **Reload theirs** or **Overwrite with mine**. The open file is checked every 2 s: an agent's edit shows by itself when the tab has no unsaved edits, and the bar appears when it has. Files over 2 MB and binary files open as a note, not in the editor. Selecting code puts it with your next message as a quote naming the file and lines; **Tell agent** (`readernote`, shared with Review) names the open files, by full path, in your next message. **Wrap** wraps long lines (per browser).

The right-hand Code sidebar also has a **Git** tab (`deck/git.py`, `deck/api/git.py`) showing the current branch, ahead/behind counts, worktree/visibility badges, staged and unstaged changes, and a commit/pull/push/pull-request toolbar:

- **Editable inline diff**: clicking a file from the Git tab (or toggling **Diff** in the editor bar, with **↑** / **↓** to jump between hunks) opens CodeMirror 6's `@codemirror/merge` unified merge view against `HEAD` (or the staged index when unstaged edits differ from it). You can edit the working-tree lines directly in the diff view, revert individual hunks, and save through `PUT /api/code/file` with the same SHA-256 conflict check so concurrent agent edits are never silently overwritten; deleted files open as read-only diffs, and files inside nested repositories under a non-repo workspace folder also enable **Diff**.
- **Stage, unstage, discard, commit, pull, push, PR**: stage or unstage individual files or all changes; **Discard** asks for a second click before reverting a working-tree file; **Commit** commits staged changes with your message (no AI attribution added); **Pull** runs `git pull --ff-only`; **Push** checks repository visibility and asks for confirmation before pushing to a public repository; **PR** creates a GitHub pull request via `gh pr create`.
- **Opt-in Git worktrees**: the New session and Ask dialogs include a **Start in a new Git worktree** checkbox (off by default, so sessions work in the main repository tree unless opted in) that creates a linked worktree and branch beside the repository.
- **Turn checkpoints**: turn on Settings → General → Advanced → Git turn checkpoints (`git_checkpoints`, off by default) to snapshot the working tree into hidden Git refs (`refs/deck/checkpoints/<session>/<turn>`) after each agent turn without touching the Git index. You can also take manual snapshots and roll back files (after an automatic pre-restore safety snapshot) from **Checkpoints** in the Git tab.

### Web view (PC)

Shows a compact tabbed web viewer beside the chat inside mounted iframes (or in the Deck app window `deck-app.exe`, a browser laid over the pane with the window's own logins). Opening Web view with no tabs open (or clicking **+**) opens embedded Google (`webhp?igu=1` in regular browsers so it loads directly without proxying, or `google.com` in `deck-app.exe`); the address bar doubles as a Google search omnibox, **G** jumps to Google, **⤢** expands the viewer across the workspace (hiding the chat pane while toggled), and middle-click or **×** closes tabs. While Web view is open, links clicked anywhere in Deck open in a Web tab (Ctrl, Cmd or Shift-click still opens a browser tab).

In a regular browser, external sites that block cross-origin framing (`X-Frame-Options` or CSP `frame-ancestors`) are detected via `/api/web/probe` and rendered through Deck's authenticated `/api/web/proxy` inside an opaque `sandbox` iframe (with link clicks and `GET` forms navigating back through the active Web tab, a dismissible slim notice bar, and **Open tab ↗** available when a site needs your browser's own cookies or logins). Local, private, tailnet, and embeddable Google (`igu=1`) addresses load directly without proxying.

## Sessions

### Names

| Kind | Session name |
|---|---|
| Key run or agent chat | `deck-<label>-<HHMMSS>` (suffix `-2`, `-3`… on collision) |
| Terminals | `deck-shell`, `deck-shell-2`, … |

Finished runs and chats stay until killed (tmux's `remain-on-exit`; a chat's registry entry). Script output is also logged to `DATA/runs/<session>.log`.

### Closing a session

Right-click the tab (on a PC (personal computer)) or hold it without moving (on a touch screen) → **Close**; when closing the open tab, the tab below opens.

A closed agent chat goes to the column's **Archive** for 30 days (`DATA/session-trash-local.json` on the host it ran on, `deck/session_trash.py`). Restore starts it again on its conversation as a new tab, with its own model and effort choices. Terminals, and agents outside chat view, are not kept.

### Chat view

Every new agent session (Claude, Codex, OpenCode, Pi, agy) starts as a chat. Agents in a terminal are deprecated: the `chat` setting is hidden and ignored (on Windows a tmux pane gives native programs pipes, not a terminal, so agents' own screens cannot take keys). An agent tab started in a terminal earlier keeps it on Restart until closed.

A chat shows:

- Message bubbles and streamed replies (Claude's replies arrive a block at a time). Messages typed while a new or swapped chat is still connecting buffer locally and flush as soon as the socket opens.
- Tool calls that wrap; tap one for arguments and output. Settings → Appearance → Tool calls in chats off shows only messages (`chattools`).
- Thinking, folded unless Settings → Appearance → Thinking expanded (`thinkopen`). Edits to the machine notes repository are shown opened when Settings → Appearance → Infra changes expanded is on (`notesopen`).
- A status bar with model, effort and mode.
- An agent's step checklist (Claude's TodoWrite, agy's update_steps): a card in the reply with the full list, and a one-line bar above the message box while it works (count, current step, progress); click the bar to open its list. Only the chat's newest checklist card stays open, until its steps are done; the others fold to one line that opens on a click.
- Under each reply: **Hide reply**, **Save turn**, **Save messages** and its time. On a PC the newest reply shows them and an older reply's show while the pointer is on that reply; on a phone they are dimmed, and **Save turn** and **Save messages** ask for a second tap.
- A chat at its last message stays there when its pane changes size (a view opened beside it, the message box growing, a phone's keyboard).
- A thin scroll bar at the chat's right edge.
- A Stop button while the agent works; Esc and ^C also stop it. On a PC, **Working…** shows in the row under the message box (left, after `+`, the microphone and `⋯`) and Stop is inside the message box; on a phone both are in the header.
- A round **↓** button over the end of the chat once you scroll more than a few lines up: it goes back to the newest message.
- Permission prompts and agent questions as cards, one at a time: options as buttons (long options one per row; multi-select: check boxes, then Submit), a Type something box (the message box answers too) and Skip (declines). Question sources: Claude's AskUserQuestion, Codex's request_user_input in Plan mode, OpenCode's question tool, Pi extensions' select, confirm and input, agy's ACP elicitation.
- Error cards for failed agent requests, with details and **Try again** (asks the agent to continue; you can also change the model). Claude's automatic retries show here too; Stop cancels a retry and clears the working indicator even when Claude sends no completion event.
- Messages typed while the agent works, marked as waiting until it takes them in. **Edit** takes them back into the message box (Claude, and Pi through its `clear_queue`); **Send now** makes Claude take them in at once. Codex, OpenCode and agy take them in on their own, so these show *Sending…*.
- Tap one of your messages for **↩ Back to this**: "Let's go back to this" and the message go into the message box to edit and send. The same tap offers **Collapse** on a message longer than two lines (or with attached shelf items): it folds to its first two lines, and a tap on it shows it all again. Edit and Back to this open the phone's keyboard.
- Files attached with `+`, dropped on the chat, or pasted into it (Ctrl+V: a screenshot, named `pasted-<time>.png`, or files copied from the file manager; pasted text stays text): uploaded to `DATA/chat/<session>.uploads/` on the session's host (`POST /api/sessions/{name}/upload`); the message names the path.
- **Two-chat view (PC):** when no other right-hand pane is open in Chat view, a thin right-edge column (**Split chat**) expands into a second live chat beside the main chat (resizable via the shared divider, with **⇄** swap, live stream, status line, working/Stop controls, and a full reply composer with `/` slash commands & skills, `@` session mentions, `+` file/shelf attachments, paste/drop upload, voice dictation, **⋯** session actions, Model/Effort/Mode/Planner/Executor pickers, and context ring). Sidebar tab clicks always open in the main (left) pane (with **L** / **R** sidebar badges showing which tabs are open on each side); to open, switch, or start a chat on the right, use **+ New chat** in an empty right pane or its title menu, right-click a tab → **Open in right pane**, Shift+click a tab, or drag any chat tab onto either pane or the right edge. Click **›** to collapse it back to the thin edge column.
- **`@` session mentions:** typing `@` in a chat message box (main or side chat) opens an autocomplete menu of your other live sessions across hosts (searchable by name, title, agent, host, or folder). Picking one inserts `@<session>` (or `@<host>/<session>` for remote hosts), and sending attaches a hidden `[Deck: mentioned sessions: ...]` context note with each mentioned session's title, state, host, folder, and `/api/agent/sessions/...` (or `/peer/<host>/...`) read/send routes without cluttering your chat bubble.
- **Skill shelf (PC):** a collapsible right-edge **Skills** column in Chat view (available beside single chat, two-chat split view, and Skill Review mode) lists and filters your skills (`DECK_SKILLS`). Drag a skill onto either chat to insert `/<skill>` into that chat's message box, double-click a skill (or one of its files) to open it in the second pane (`#docpane`) where you can view Markdown/source and **Edit** / **Save** (`Ctrl+S`, `PUT /api/skills/file`) in place, or right-click a skill for **Insert**, **Open & edit**, and **Disable** / **Enable** (`disabled_skills`: hides disabled skills from `/` autocomplete and unlinks them from agent skill folders).

Settings that affect chats: Jump to newest replies (`chatjump`: returning to a chat you left at its bottom jumps to the newest reply), Messages while busy (`sendmode`: `queue` waits for the turn, `now` sends immediately when supported, and `Ctrl+Enter` swaps), Debug view (`debug`: also shows what Deck adds and hides: its instructions to the agent, stamps, reminders, hook output). Text size follows Settings → Appearance → Text size.

Naming: a chat is named by the agent (Claude, OpenCode, Pi) or, until then, by its first message (Codex never names one). Renaming the tab renames the conversation in the agent's own lists.

Slash commands: the bridge turns `/btw`, `/compact`, `/resume`, `/new`, `/model`, `/effort` and `/mode` into each agent's own call and passes other slash commands to the agent. `/btw <question>` runs an ephemeral, tool-less side question against a forked snapshot of the current conversation (Claude `--fork-session --no-session-persistence --tools ""`, Codex `thread/fork` with `ephemeral: true`, OpenCode `/session/{id}/fork` + delete, Pi `--fork --no-session --no-tools`, and agy / ACP `session/fork` + `session/close`) without interrupting an active turn or adding to main chat history; its answer streams into a dismissible overlay above the message box (Esc or `×` to dismiss, `/btw` alone to reopen the last answer). Resume lists this folder's past conversations; the picked one continues in the same chat. A session's Model, Effort and Mode choices persist across Restart, Resume and New (all permission-capable agents: Claude, Codex, OpenCode, agy and ACP; Pi has no permission modes).

Claude chats: the bridge types into Claude's terminal only once its input box has shown (up to 90 s at start), and after a `/model` or `/effort` waits for its reply (up to 20 s) before typing the next line. Lines sent while Claude is still starting wait their turn; Stop ends the wait. Typed earlier, Claude took them all as one input.

For Codex signed in with ChatGPT, Model and Effort refresh the account's model list when opened. If the refresh is unavailable, Deck uses Codex's own list.

Not available in chats yet: Durable Pi, Save (Saves can load into a chat).

#### How chats run

A chat is not a tmux session. Its bridge, `deck/chat_bridge.py` (the package `deck/bridge/`), runs as a process of its own, detached from the server (`deck/bridges.py`), so it survives Deck restarts and updates. It starts the agent in its machine-readable mode:

| Agent | Mode |
|---|---|
| Pi | `pi --mode rpc` |
| Codex | `codex app-server` |
| OpenCode | `opencode serve` |
| agy | `agy acp --stdio` |
| Claude | Interactive, in the bridge's own pseudo-terminal (ConPTY via pywinpty on Windows) |

Claude runs as a person runs it, with every tool (`-p` lacks some, for example Artifact). The bridge follows its transcript (`~/.claude/projects/<folder>/<session id>.jsonl`), learns turns and questions from hooks passed with `--settings` (`<session>.hooks.jsonl`), and types the page's messages in.

The bridge writes the chat as events to `DATA/chat/<session>.jsonl` (the page's chat socket replays and follows it) and reads the page's messages from `DATA/chat/<session>.in.jsonl`. Each agent has an adapter in the bridge.

Each chat has a registry entry in `DATA/bridges/` (not in `chat/`, which other nodes copy): `<session>.json` (agent, folder, label, YOLO, the tab's title and project, the bridge's pid), `<session>.lock` (held by the bridge while it runs; the tab shows it running while the lock is held), `<session>.exit` (its exit code) and `<session>.log` (its own output, where a crash on start shows). Kill and Restart queue `{"t": "quit"}` for the bridge, which closes its agent and exits; after 5 s Deck ends its process tree. `deck stop` ends every bridge too. Chats started before this change stay in their tmux panes until closed or restarted; Restart moves one out of tmux on the same conversation. After a reboot a chat's tab stays, as failed, and Restart continues its conversation.

### Restart

Harness → Restart relaunches the session's agent in its folder with the same YOLO setting. A chat resumes its own conversation. A legacy terminal tab continues the folder's latest conversation, or starts fresh if there is none:

| Agent | Terminal restart command |
|---|---|
| Claude | `claude --continue` |
| Codex | `codex resume --last` |
| OpenCode | `opencode --continue` |
| Pi | `pi --continue` |
| agy | `agy --continue` |

### Default model and effort

Settings → General → New sessions. Applied to new sessions and restarts, synced to every host. A chat's own Model or Effort pick (or `/model`, `/effort`) overrides it for that session only. "Agent default" leaves the agent's own.

| Agent | Model (`model`) | Effort (`effort`) levels | Effort flag |
|---|---|---|---|
| Claude | `fable`, `opus`, `sonnet`, `haiku` (`--model`) | `low` `medium` `high` `xhigh` `max` | `--effort` |
| Codex | Model ID (`--model`) | `minimal` `low` `medium` `high` `xhigh` | `-c model_reasoning_effort=` |
| Pi | Model ID (`--model`) | `off` `minimal` `low` `medium` `high` `xhigh` `max` | `--thinking` |
| agy | Model ID (`--model`) | `low` `medium` `high` `xhigh` `max` | `--effort` / ACP `thought_level` |
| OpenCode | `provider/model` | None (levels differ per model; `/effort` in a chat picks one) | — |
| Computer | Claude's models (`--model`); blank: Claude's default model | Claude's | `--effort` |

Pick a model in Settings → General → New sessions → Default model for each agent: each menu lists what that agent offers, the same list on every host: the longest any host has; Agent default uses its own default. **Computer** is the model a Claude [Computer session](#computer-sessions) starts on (Claude's list; blank, it uses Claude's row); other agents in Computer mode use their own Default model row. A chat's Model pick overrides its default and survives Restart. Model IDs must be available to that agent on the host running it. On `agy` Orchestrator presets, the chat bar shows **Planner** and **Executor** pickers (`/planner`, `/executor`) to override each role's model and reasoning effort independently per session.

Under Settings → General → New sessions → Model levels (`model_levels`), you can map three reusable tiers (**Default weak**, **Default medium**, **Default big**, stored as `weak`, `medium`, `big`) to an agent, optional model, and optional effort. Agent script keys and API launches (`POST /api/agent`, `POST /api/run/{id}`, `POST /api/run`) accept `model_level` (and optional `model`) to pick that tier automatically; explicit `agent` or `model` overrides win.

Claude Code saves a `/model` or `/effort` pick as its own default in `~/.claude/settings.json` (`model`, and `effortLevel` or per model under `modelSettings`); the bridge restores the host's previous values once Claude confirms the pick, and the running chat keeps it.

### Skip permissions (YOLO, "you only live once")

Off by default. Settings → General → New sessions → Skip permissions (YOLO) by default turns it on for new agent sessions and keys (`yolo`); the ask sheet and each agent key have their own toggle (not Pi). The agent then runs commands and edits files without asking.

| Agent | Flag or equivalent |
|---|---|
| Claude | `--dangerously-skip-permissions` (asks once to accept bypass mode on first use) |
| Codex | `--dangerously-bypass-approvals-and-sandbox`; in a chat, never-ask plus full access |
| OpenCode | `--auto`; in a chat, auto-allow |
| agy | `--dangerously-skip-permissions` |
| Pi | None: Pi never asks |

### Move host

Harness or a tab's menu (right-click on a PC, hold on touch) → Move host, in an agent chat (`deck/session_move.py`, `POST /api/sessions/{name}/move`). The chat continues on the chosen host on the same conversation, and the agent is told it moved. Supported: Claude, Codex, Pi, OpenCode.

Deck carries the agent's conversation file (Claude's transcript, Codex's rollout, Pi's session file) or, for OpenCode, the export its bridge writes after each turn (`<session>.opencode.json`), which the other host's `opencode import` takes in. The tab here closes (not into **Archive**), so the conversation runs in one place only; moving it back undoes the move. The receiving host takes at most 32 MB (megabytes).

### One site on every node

Deck is one site. Its nodes (the hosts) stand in an order, Settings → Hosts → Site order (`order`, else the inventory's order); the first node in it that is up serves the site and is the **writer**: the only node that changes the site's state (settings, scripts, shelf, board, devices). Every other node is a **follower** holding a byte-for-byte copy replicated via monotonic revision checks (`DATA/site-rev.json`) and gzipped snapshots (`deck/site.py`, `/api/site/snapshot`). A follower's page works: it reads from the copy, and its writes (`/api/settings`, `/api/buttons`, `/api/shelf`, `/api/shelf-arrange`, `/api/board`, `/api/devices`) go to the writer through it. Sessions stay on the node that runs them, and so do their chats and each node's session trash; every node runs its own, and the tab column shows them all.

The tab column is pushed, not polled (`deck/api/sessions.py`): each host lists its sessions once a second, and at once after a call that starts, closes, renames or restarts one; a change goes to the other hosts at once (`POST /api/sessions/peer`), and each open page holds one socket (`/api/sessions/stream`) that gets the whole column when any of it changes. The page falls back to asking every 2 s when it has no socket (an older host), else every 30 s; hosts still ask each other every 5 s, as a fallback for an older host or one that came back.

Every node polls the nodes above it in the order every 2 s. When all of them have missed 5 polls (10 s) it becomes the writer; it hands back as soon as a higher node answers as the writer again, after replaying changed shared files (`POST /api/site/replay`). A follower whose revision differs pulls the writer's snapshot (`GET /api/site/snapshot`). A follower's header says which node serves, with a link to it.

Chats are not part of the site's state: they stay on the node that runs them, and a page reads one from its node (through `/peer/<host>/` for another node's). Nothing here needs Tailscale: the nodes talk over whatever address `inventory.toml` gives them (a tailnet name or a local iroh forwarder).

### Offline nodes' chats

When a node is offline its tabs stay in the column, marked offline, with the last list this node had. Its chats stay on it until it is back: tapping one says so. Move host carries a chat to another node while both are up.

### Agents can see sessions

Settings → General → Advanced → Agents can see sessions (`sessionagents`, off by default). Lets agents list, read and message other sessions on every host. Every agent's Deck note describes the routes:

| Route | Effect |
|---|---|
| `GET /api/agent/sessions` | Lists every host's agent sessions, with descriptions, as Markdown. `?here=1`: this host only |
| `GET /api/agent/sessions/{name}` | End of one session's output. `?chars=` (default 6000, range 200–50000) |
| `POST /api/agent/sessions/{name}/send` | Body `{"text", "from"}`. Types the message in, marked as from that agent, not the user. Agent sessions only |

Errors: `400` for text starting with `/`, an empty text, a message to oneself, or a non-agent target; `409` when the target is waiting on your answer to a question; `403` while the setting is off on the answering host. Another host's sessions: the same paths under `/peer/{host}`; each host answers by its own setting.

In a chat, a message between sessions is outlined in both: "To" and the target in the sender's chat (read from its send command), "From" in the receiver's. Tap the session name to open it. Copy text and the read route mark it `[from agent in HOST/NAME, not the user]`. The sender is whoever the agent claims to be; Deck does not check. The setting syncs to your other hosts. It is not a security boundary: see [security.md](security.md#good-to-know).

### Projects

A session's project is its git repository (or a folder under home). Agents report a change with `PUT /api/sessions/{name}/project`; Harness → Project sets it by hand. A shelf link can be made its project's main page; the newest one is shown in a bar atop every chat in that project. Settings → General → Projects lists each project's main page, with `×` to unset it.

## Agents

The `+` picker, the key editor and the key builder offer only the agents set up on the host: Claude Code, Codex, OpenCode, Pi and agy where installed.

### Claude Code

- Runs in its own terminal; the chat reads its transcript and hooks. A tool approval is an Allow / Deny card.
- Other dialogs it stops on (Claude Code 2.1.317's "Session paused": a refused message, or a model that needs usage credits) show as a card with the dialog's own text and options, read off its screen; a pick presses the arrow keys to that option and Enter. A dialog Deck cannot read is a note to answer it in the terminal. Answered in the terminal, the card closes.
- Claude's "You should know" plugin card shows in the chat as a question. Its buttons press the card's hotkeys only while the card is on Claude's screen (otherwise a note says nothing was pressed); pressed mid-turn, they wait for the turn to end. **Turn off suggestions** sets `cc-plugin-you-should-know@builtin` to false in `~/.claude/settings.json` (`enabledPlugins`) and types nothing; the chat shows no more of its cards, and new sessions start without it.

### OpenCode

- Install: `curl -fsSL https://opencode.ai/install | bash -s -- --no-modify-path && ln -sf ~/.opencode/bin/opencode ~/.local/bin/opencode`.
- Works without login on OpenCode Zen's free model; `opencode auth login` adds providers.
- First message goes in `--prompt`.
- **Sampling** (Harness → Sampling): temperature (0–2), top_p (0–1) and top_k (0–1000) for OpenCode's `plan` and `build` agents, saved in Settings (`sampling`, synced to every host) and applied by the plugin `deploy/agents/opencode-sampling.js` from the next message. Blank uses the model's default; models that take no temperature are skipped, as are models listed in `DATA/opencode-sampling-skip.json` (the bridge adds a model there when it rejects sampling).

### Pi

- [pi](https://github.com/earendil-works/pi) coding agent. Deck's setup installs it: Linux `install.sh` (pi.dev installer, linked into `~/.local/bin`), Windows `windows-setup.py` (`install.ps1`).
- Never asks permission, so no YOLO setting.
- Deck's note goes in `--append-system-prompt`; Restart uses `--continue`.
- Model: pick in Pi (`/model`, or `defaultProvider`/`defaultModel` in `~/.pi/agent/settings.json`).
- Update pi with `pi update --all` so its extensions keep up with it: `pi update` alone leaves them behind, and an old extension can break on a new pi (pi 1.10.0 with pi-claude-bridge before 0.13 shows a `prompt-capture` error note and no reply).

### agy

Google's Antigravity CLI `agy`; install and sign in with Google's installer (or `agy acp --login` over SSH). Shown where `agy` is on the `PATH` or in Google's default install location.

- Runs as a chat over its Agent Client Protocol (`agy acp --stdio`, JSON-RPC over stdio): streamed replies and thinking blocks, tool calls with diffs and cleaned output, live context window usage, plan-limit chips from `/usage`, and live conversation titles.
- YOLO is `--dangerously-skip-permissions`; otherwise Ask before tools sets ACP mode to `default` (respecting agy's own `toolPermission` setting) and shows native permission cards (Allow, Deny, Allow all for session) inline without restarting.
- Native `ask_question` prompts (single-select, multi-select, multi-question, free-text Other, and Skip) arrive over ACP elicitation and render as Deck question cards.
- Mode (message box): `ask`, `accept-edits`, `auto`, `plan`, switched in place over ACP (switching off `--dangerously-skip-permissions` restarts without the flag).
- `/model` and `/effort` (`low`, `medium`, `high`, `xhigh`, `max`, per model) switch in place via ACP `session/set_config_option`; Stop cancels the active turn via `session/cancel`; `/compact` compacts in place; typing while working steers the turn.
- Restart and `/resume` (from ACP `session/list` with `conversation_summaries.db` fallback) reopen conversations via `session/load` and replay their full history. Info slash commands (`/help`, `/usage`, `/quota`, `/skills`, `/agents`, `/credits`, `/config`, `/permissions`, `/hooks`, `/plugin`, `/changelog`) run through `agy -p`.
- Context: Deck's note is appended via ACP `_meta.antigravity.systemPrompt.append` (`--deck-context`), avoiding agy's rule file limit.

### ACP (generic Agent Client Protocol)

For third-party or new agents that speak the Agent Client Protocol (JSON-RPC 2.0 over stdio), set Settings → General → Advanced → ACP agent command (`acp_command`, or `DECK_ACP_CMD` in `DATA/env`) to the agent's stdio command line (for example `goose acp`). The existing five native bridges (`claude`, `codex`, `opencode`, `pi`, `agy`) are unchanged, and `ACP` stays hidden from session pickers until a command is configured.

- Supports `initialize`, `session/new`, `session/load` on Restart, `session/prompt`, `session/cancel` on Stop, streamed text/thinking/plan/tool-call updates, permission cards (`session/request_permission`), workspace-scoped `fs/read_text_file` and `fs/write_text_file`, and `/model` and `/mode` when advertised by the agent.

### Codex chat

- Plans update in place as steps progress; shell output arrives while commands run.
- The status bar shows context use and the available account usage windows.
- Agent calls, image-viewer calls, web searches, warnings, and resolved approval or question cards appear in the chat.
- These come from Codex's reported events; unavailable usage values are omitted.

## Button types

A key's type sets what it runs, in its Folder.

| Type | Runs | Legacy terminal command |
|---|---|---|
| Shell script | `bash -lc <command>` (default folder `~`) | — |
| Claude prompt | A chat; the prompt is its first message | `claude "<prompt>"` |
| Codex prompt | A chat; the prompt is its first message | `codex "<prompt>"` |
| OpenCode prompt | A chat; the prompt is its first message | `opencode --prompt "<prompt>"` |
| Pi prompt | A chat; the prompt is its first message | `pi "<prompt>"` |
| agy prompt | A chat; the prompt is its first message | `agy -i "<prompt>"` |

Agent keys default to Settings → General → New sessions → Default folder (`folder`, per host), else `$DECK_WORK` (`~/work`).

An agent key with no saved prompt opens an ask sheet on tap: one-off prompt (blank starts an empty session), YOLO, and folder chips (default, recent, projects under `~/work`). Recent folders are kept in `DATA/recent.json`.

## Key builder

New script → **Or have an agent build it**. Starts the chosen agent (Claude, Codex, OpenCode, Pi or agy) in `~/work/deck-keys` with the request. With more than one host, **Build on** chips pick the host: another host builds through this host's `/peer` proxy, so the agent, script and key all live on that host and its tab opens here.

- Rules: `deploy/agents/deck-keys/AGENTS.md` (imported by `CLAUDE.md`), copied into the folder on deploy.
- The agent writes scripts to that folder (a git repository), tests them, and registers keys with `deck-key` (`deck/cli.py`; wrapper in `~/.local/bin`).

```
deck-key list
deck-key add --label L --type <type> --text T [--cwd DIR] [--id ID]
deck-key remove ID
```

`--type` accepts `shell`, `claude`, `codex`, `opencode`, `pi`, `agy`. `add` with a matching `--id` updates that key.

## Agent context

Agent sessions started from Deck get a short note (`DECK_CONTEXT` in `deck/agents.py`). It covers:

- The host name.
- Message stamps: each chat message starts with `[when · device, how]`, where how is phone app, phone browser or PC browser (judged from the page's touch screen and width). On a phone, or with no stamp (the terminal view adds none), replies stay phone-sized: short, one question at a time, tap-button answers, plain URLs, no QR (Quick Response) codes.
- Stop and ask when stuck.
- Questions through the agent's question tool, options as buttons, Yes and No for yes/no, context inside the question.
- How to read the shelf, pin a page to it, link a file to it, and set the session's project.
- How to list, read and message other sessions.
- When the machine notes have an `AGENTS.md`: where they are, plus `PREFERENCES.md` and `PROFILE.md` in full.

Deck's agent routes answer only while the user allows it (the shelf's Agents box, Settings → General → Advanced → Agents can see sessions).

| Agent | Delivery |
|---|---|
| Claude | `--append-system-prompt-file DATA/agent-context.md` |
| Pi | `--append-system-prompt DATA/agent-context.md` |
| Codex | Terminal: `-c developer_instructions=...`; chat: `--deck-context DATA/codex-context.md` to the bridge |
| OpenCode | `OPENCODE_CONFIG_CONTENT` with `instructions` pointing at `DATA/opencode-context.md` (rewritten at each start) |
| agy | ACP `_meta.antigravity.systemPrompt.append` via `--deck-context DATA/agy-context.md` |

Panes also get `DECK_SESSION=1` and `DECK_SESSION_NAME` (the session's name, used as the `from` of its messages). If a machine notes repo contains `bin/fleet-sync.py`, `deploy/deck-notes sync` invokes it to sync notes and agent tooling; otherwise it runs `git pull --ff-only`.

## Board

Deck's first view on a browser's first visit; after that Deck opens on the last view used (top bar → **Board**, the last tab). On a PC, **Board** opens in the side split pane beside **Chat** (sharing the horizontal resize divider with Review, Code, Web, and Screen); on a phone it opens full-screen. One board for every session and host (`deck/board.py`, `DATA/board.json`, synced to every node). Cards are arranged in a responsive grid sorted by priority (Alerts, then Status, then Notes/Lists/Links, newest first within each group), with header filter tabs (**All**, **Alerts**, **Status**, **Notes**), **+ Card**, and **Trash** (restorable for 30 days; there is no Clear all).

| Action | Effect |
|---|---|
| Header filters | Switch between **All**, **Alerts**, **Status**, and **Notes** (notes, lists, links) |
| **+ Card** | Adds your own card: pick Note, Link or List; each asks only for what it needs |
| A card's **×** (top right; on a PC it shows on hover) | Moves it to **Trash** (kept 30 days; tap **Trash** in the header to restore) |
| Tap a note's text | Opens the full Markdown text in a dialog; a card whose text is cut fades at its end |
| Tap a list item's box | Ticks it (`{tick: line}`) |
| A card's session line (the session's title; its id once ended) | Opens that session in Chat beside the Board on a PC (or switches to Chat on a phone; dimmed once ended) |

The header tab shows a count of cards posted since you last looked.

Card types (`kind`): `note` (Markdown text, title optional), `link` (`url`, title optional), `list` (one item per line of `text`, `[x] ` before a done one), `status` (a run's progress; blue edge), `alert` (needs you; red edge). Agents post with `POST /api/board {kind, title, text, url, key, session}`; the same `session` and `key` again update that card in place (it keeps its spot and size), so a run keeps one status card current. `GET /api/board` lists every card, newest first, trashed ones with `deleted`; `DELETE /api/board/{id}` trashes one (`?forever=1`: gone), `POST /api/board/{id}/restore` brings it back.

## Shelf

A column right of the chat (`deck/shelf.py`, `DATA/shelf.json`, synced to every host). On a phone, shut, it is a strip as wide as the tab strip on the left; open, it lies over the chat's right side as wide as the open tab column, so the chat shows beside it. Settings → Appearance → Shelf: new items go at the bottom or top (`shelfnew`).

| Source | Item |
|---|---|
| **Save turn** on a reply | Your message, the reply, tool calls and their output |
| **Save messages** on a reply | The agent's words only |
| **+ Note** | A new empty Markdown note (`Note YYYY-MM-DD HH.MM.md`), opened to write in (see [Documents and Review](#documents-and-review)) |
| **+ File** | A document (see [Documents and Review](#documents-and-review)) |
| Agent: `POST /api/shelf/pin` | A web page link; one item per address, so pinning again updates it. Can be made its project's main page |
| Agent: `POST /api/shelf/link {path, title}` | A linked document (see below) |

| Action | Effect |
|---|---|
| Drag an item | Reorder |
| Drop on another item | Makes a folder (no nested folders); Autoname names it from its contents |
| Drop on the chat | Attaches it to the next message |
| Delete | Moves it to the shelf's trash for 30 days (a folder takes its contents) |

**Deck files** sits at the shelf's top: an accent-edged, dashed tray with a monospace file tree, so it never looks like a saved item. It is read from disk each time it opens, never stored on the shelf, and does not sync. **AGENTS** lists `AGENTS.md` and `hosts/*.md` from the machine notes folder (`DECK_NOTES`), and **Skills** lists each skill in the skills folder ([Skills](#skills)) with its description and up to 60 text files (hidden folders skipped). A file opens in Review as a tab (on a phone, over the screen); edit it in Code view or on disk. ↻ reads the folders again.

**Agents** (the shelf's own checkbox, `shelfagents`, off by default) lets agents on the host read the shelf (`GET /api/shelf/agent`; `?id=ID` one item, `?all=1` everything).

## Documents and Review

**+ File** on the shelf adds PDF (Portable Document Format) files, Word files (`.docx`) and text files, 30 MB at most. The file stays on the host it was added on (`DATA/shelf-files/<id>`, with any text beside it as `<id>.txt`); other hosts open it through that host.

**+ Note** on the shelf makes an empty Markdown document there (`POST /api/shelf` with `kind: "doc"`, empty `text` and a title) and opens it with the editor open: the reader's on a PC, a full-screen editor on a phone (whose **Open** also has **Edit** for text documents). **Save** or Ctrl+S keeps it (`PUT /api/shelf/{id}/text`).

**Review** (PC view tab) puts the chat on the left and a reader on the right, with a tab per open item. Drag a document or saved turn in from the shelf, or drop a file from the computer (it goes on the shelf too). Drag the divider to share the width; double-click it for half and half. **Notes** opens a machine notes file. **↻** shows the open document as saved now. The reader also redraws by itself within 2 s when an agent or another device changes a text document. **Download** saves the open document's file (a PDF as the PDF, from whichever host has it); a document's shelf card has **Download** too, on a PC and a phone. **Tell agent** (`readernote`, shared with Code view) names the open documents in your next message.

| Format | Display | Editing |
|---|---|---|
| PDF, Word | Link to open in a browser tab + Download | — (read-only) |
| Markdown | Formatted; **Source** in the bar shows the raw text, **Rendered** formats it again (remembered per browser; saved turns too) | **Edit** in the bar for notes and text documents (saved turns: no); **Save** or Ctrl+S |
| Other text | As is | **Edit** in the bar; **Save** or Ctrl+S |

`+` and `−` zoom text and Markdown documents.

A **linked document** is a file on its host shown as itself, not a copy. Any node can link a file on its own disk: a follower reads the file and sends it to the writer with the request, so the item records the follower as the file's host. The reader redraws within 2 s when the file changes on disk (an agent's edit, git, a build rewriting a file).

Text selected in the reader goes with the next message as a quote; `×` above the message box drops it. Dragging a document onto the chat attaches its file's path when the chat runs on that host (agents read the file), else its text.

## Settings

Tap the Deck name. One page; every control saves the moment it changes (`PUT /api/settings` with just that field) and applies live. There is no Save or Cancel; Done closes it. An invalid value (for example a missing folder) shows its error and is not saved.

### Plugins

Deck discovers Antigravity-compatible plugins (subdirectories with `plugin.json`) in `DECK_PLUGINS` (path-separated) or, by default, `DATA/plugins` and `~/.gemini/config/plugins`. Enable or disable plugins in **Settings → Plugins**. Choices are stored in `settings.plugins.<id>.enabled` (overriding `plugin.json`'s `disabled`).

The built-in **Review** plugin combines the Review document reader and the Shelf sidebar into one native plugin with its own view tab in the top bar (opening both Review and Shelf beside Chat on PC, or Shelf full-screen on phones). Enabled external plugins with a user interface — such as Antigravity MCP (Model Context Protocol) Apps — appear in the **Plugins ▾** dropdown menu in the top bar and open in the right-hand split pane beside Chat on PC (full-screen on phones). Plugins that declare an MCP server in `mcp_config.json` with a `ui://` MCP App resource start on demand over stdio, stream JSON-RPC tool calls and resource reads through `/api/plugins/{id}/rpc`, follow Deck's light/dark theme, and stop automatically after 10 minutes idle or when disabled.

`GET /api/settings` returns all settings with defaults filled in, plus read-only fields (`fresh`, `agents` (agent types set up on this host), `agent_specs`, `notesname`, `transcribe`). `PUT` updates only the fields sent. Defaults are not stored: `DATA/settings.json` holds only changed values. Settings sync to every host, field by field, except the per-host keys marked below.

### Settings page

Three tabs: **Appearance** (Accent colour, Theme, Text size, UI size, UI text, chat display toggles, status line customization, shelf order, Quick keys; the first, and where Settings opens until another is picked), **General** and **Hosts**, what only matters with more than one host (names and colours, Site order, Open another host when this one is down). The last tab picked opens next time, per browser. With one host the Hosts tab is greyed out and can't be opened: nothing in it applies yet. Nothing a one-host Deck uses is only there: this PC's colour is Settings → Appearance → Accent colour, and Devices, Host sessions on this PC and Agents can see sessions are in General.

Every control is the same kind of row: its name, a short hint under it, and the control on the right (a switch, a menu, a short field), or under the name for a wide one (Name, Default folder, Text size, Theme, Status line items, Status line format, Quick keys, Shelf). Rows that open something (More's Devices, Guide, App) end in ›. Default model and Default effort are small headings over one row per agent. Deck's messages and docs name a setting by its whole path, tab, then section, then row (Settings → General → Advanced → Scripts); a tab with one section (Appearance, Hosts) skips the section (Settings → Appearance → Theme).

Sections not marked (tab) are in General, in this order on a PC; on a phone General shows More, Chat and New sessions first.

| Section | Control | Key |
|---|---|---|
| Deck | Name (the whole Deck's, on every host; at most 24 characters) | `alias` |
| Hosts (tab) | Names and colours: a name and colour per host, set from any host | `hostnames` |
| Hosts (tab) | Site order | `order` |
| Hosts (tab) | Open another host when this one is down (phone app only; stored in the app) | — |
| Logins | Shared agent and tool sign-ins (Claude Code, Codex, OpenCode, GitHub, Gemini (agy), Hugging Face): **Log in**, or **Switch account** once signed in (see [Logins](#logins)) | — |
| New sessions | Choose agent each time; Default agent (shown when it is off; **Last used** first, then every agent, those not set up on this host marked) | `agentpick`, `agent`, `agentlast` |
| New sessions | Skip permissions (YOLO) by default | `yolo` |
| New sessions | Default folder (replaces `~/work` for agent sessions) | `folder` |
| New sessions | Default model (every agent, and Computer sessions) | `model` |
| New sessions | Model levels (`weak`, `medium`, `big` tiers for scripts and workflows) | `model_levels` |
| New sessions | Default effort (Claude, Codex, Pi, agy) | `effort` |
| Chat | Jump to newest replies | `chatjump` |
| Appearance (tab) | Accent colour: this PC's colour (the same as its row in Hosts) | `led`, `hostnames` |
| Appearance (tab) | Theme: System / Light / Dark | `theme` |
| Appearance (tab) | Text size (10–36 px), kept apart for phones and PCs; also in the Layouts menu | `font`, `pcfont` |
| Appearance (tab) | UI size: the whole page zoomed, 75–150%, kept apart for phones and PCs; also in the Layouts menu | `ui`, `pcui` |
| Appearance (tab) | UI text: the page's own text (tabs, buttons, menus, settings, shelf, board) without zooming the rest, 75–150%; also in the Layouts menu | `uitext`, `pcuitext` |
| Appearance (tab) | Tool calls in chats, Thinking expanded, Infra changes expanded, Message box | `chattools`, `thinkopen`, `notesopen`, `composer` |
| Appearance (tab) | Status line: Show status line, Status line items (`model`, `context`, `limits`, `cost`, `mode`, `folder`, `host`, `other`), optional Status line format template | `statusbar`, `statusitems`, `statusfmt` |
| Appearance (tab) | Shelf: new items go Bottom / Top; Quick keys | `shelfnew`, `hidekeys` |
| Projects | Each project's main page | (shelf items) |
| More | Devices (paired phones and PCs), Guide (illustrated how-to), App (Android download, Android browsers only) | — |
| Advanced | Host sessions on this PC | `hosting` |
| Advanced | Agents can see sessions | `sessionagents` |
| Advanced | Scripts (show the Scripts bar) | `scripts` |
| Advanced | Debug view | `debug` |
| Advanced | Git turn checkpoints | `git_checkpoints` |
| Advanced | ACP agent command | `acp_command` |

Advanced is folded on phones and open on a PC.

### Logins

Settings → General → Logins lists the shared sign-in state across Deck's hosts (`deck/logins.py`), and the second step of a new install's setup (after **Host sessions**) checks that host alone (`?here=1`). Each host checks its installed CLIs with their read-only status commands (`claude auth status`, `codex login status`, `opencode auth list`, `gh auth status`, `agy models`, `hf auth whoami`), in parallel; each host reuses its own result for 20 s. **Log in** opens a terminal tab on the host that still needs sign-in running the tool's own login (`claude auth login`, `codex login --device-auth`, `opencode auth login`, `gh auth login --web`, `hf auth login`); its sign-in link is clickable, and the tab says when the tool is signed in. **Switch account** beside a signed-in tool (`POST /api/logins/{tool}?switch=1`) opens the same kind of tab on that host, which signs the tool out and runs its login again so another account can sign in (`claude auth logout; claude auth login`, `codex logout; codex login --device-auth`, `opencode auth logout; opencode auth login`, `gh auth login --web` (the new account becomes the active one), `agy logout; agy`, `hf auth logout; hf auth login`). When the machine notes (`DECK_NOTES`) have `bin/switch-login.py`, the tools it lists (`switch-login.py --tools`) switch through it instead: a notes repo whose shims hand a stored token to a tool must store the new account's token there too, or the shim keeps using the old one. Deck never sees or keeps the login: each tool stores its own.

**Log in** is refused for a tool that is already signed in: some logins drop the saved one as they start (Codex deletes `~/.codex/auth.json`). Gemini (`agy`) has no login command: its **Log in** tab opens `agy`, which asks to sign in. Pi signs in inside its own app (`/login`), so it is not listed. Hosts that don't answer, or run an older Deck, are left out.

| Method | Route | Purpose |
|---|---|---|
| GET | `/api/logins` | Shared sign-in state across hosts: `[{tool, name, what, optional, signedin, hosts, missing}]`; `?here=1` queries only this host, `?fresh=1` skips the 20 s cache |
| POST | `/api/logins/{tool}` | Start a login tab: `{session}`; 400 when the tool is unknown, missing or already signed in; `?switch=1` signs it out and in again (Switch account) |

### Settings keys

| Key | Type / values | Default | Scope |
|---|---|---|---|
| `alias` | String, ≤ 24 chars | `""` (host name shown) | Shared |
| `hostnames` | `{host: {alias, led}}`, `led` as `#rrggbb`; merged | `{}` | Shared |
| `led` | `#rrggbb`; this host's colour (API only; overridden by `hostnames`) | `""` | Per host |
| `pad` | List of key IDs (script key order) | `[]` | Shared |
| `folder` | Existing folder | `""` (`$DECK_WORK`) | Per host |
| `yolo` | Boolean | `false` | Shared |
| `model` | `{agent: alias}`; merged; `""` clears | — | Shared |
| `model_levels` | `{weak\|medium\|big: {agent, model?, effort?}}`; merged; `null`, `{}` or blank fields clear | `{}` | Shared |
| `effort` | `{agent: level}`; merged; `""` clears | — | Shared |
| `chattools` | Boolean | `true` | Shared |
| `thinkopen` | Boolean | `false` | Shared |
| `notesopen` | Boolean | `false` | Shared |
| `chatjump` | Boolean | `true` | Shared |
| `readernote` | Boolean (Review's and Code's Tell agent) | `true` | Shared |
| `debug` | Boolean | `false` | Shared |
| `git_checkpoints` | Boolean (snapshot working tree to hidden Git refs after each agent turn) | `false` | Shared |
| `acp_command` | String (stdio command line for the generic ACP adapter) | `""` | Shared |
| `disabled_skills` | List of skill names hidden from `/` autocomplete and unlinked from agent skill folders | `[]` | Shared |
| `sessionagents` | Boolean | `false` | Shared |
| `shelfagents` | Boolean (the shelf's Agents box) | `false` | Shared |
| `shelfnew` | `bottom`, `top` | `bottom` | Shared |
| `hosting` | Boolean; off makes a client-only PC | `true` | Per host |
| `order` | List of host names, highest first: the first one up serves the site | `[]` (inventory order; a node with none takes the serving node's) | Shared |
| `composer` | Boolean | `true` | Shared |
| `scripts` | Boolean | `false` | Shared |
| `theme` | `system`, `light`, `dark` | `system` | Shared |
| `font`, `pcfont` | Integer, clamped to 10–36 | `13` | Shared |
| `hidekeys` | Subset of `harness`, `esc`, `tab`, `stab`, `ctrlc`, `up`, `down`, `left`, `right`, `enter` | `[]` | Shared |
| `sampling` | `{plan\|build: {temperature, top_p, top_k}}`; merged; `""` or `null` clears a value | — | Shared |
| `agentpick` | Boolean: `+` asks which agent; off starts `agent` | `true` | Shared |
| `agent` | Default agent: `+` with `agentpick` off, and the key builder | `claude` | Shared |
| `agentlast` | Default agent is **Last used**: each agent session started becomes `agent` | `false` | Shared |
| `start` | `term`, `deck`, `agents`. Legacy: Deck always opens on Terminal | `term` | Shared |

Page state, written by the page so every browser and the phone app open where the last one left off:

| Key | Holds |
|---|---|
| `session` | Open session on phones |
| `pcsession` | Open session on PCs. Kept apart from `session` because one session shown on a phone and a PC at once would keep resizing between their sizes |
| `tabs` | Tab order |
| `tabfolders` | Tab folders: `[{id, title, open, tabs}]` |
| `hostshut` | Folded hosts |
| `scriptshut` | Scripts folded away |
| `layout` | PC columns: widths (`padw`, `feedw`) and flags (`nopad`, `nofeed`, `nobottom`, `msgshut`) |
| `layouts` | Saved layouts: `[{id, name, layout, sizes}]`, at most 12; `sizes` holds `ui`/`uitext`/`font` (or their `pc` forms) |

## Hosts

One page serves every host. Their sessions share the tab column through this host's `/peer/{host}` proxy, so Deck never sends you to another host's own site. The header shows the Deck's name, the same on every host; the tab column names each host.

Host list (`GET /api/hosts`):

- Every `[hosts.*]` entry with a `deck_url` in the machine notes' `inventory.toml` (`DECK_INVENTORY`, default `$DECK_NOTES/inventory.toml`; TOML is Tom's Obvious Minimal Language).
- The current host is `DECK_HOST_NAME` (default: the system host name).

**iroh between inventory hosts.** An entry may also carry `iroh = "<64-hex key>"`, the host's iroh key (its `~/.config/deck/iroh.id`). Each other host with a key then gets a local `deck-iroh connect` forwarder, checked every 1.5 s with `GET /api/site/role` and the host key:

- After 3 answers in a row, this host's server reaches it through the forwarder: session lists, `/peer/{host}`, site sync, and session moves.
- At the first miss it goes back to the `deck_url` (Tailscale), so a dead route is off within about 3 s. A follower takes over the site only after 10 s without the writer, so the switch back always comes first.
- Browsers and the phone app still get the `deck_url`. `GET /api/hosts` gives each other host `url` (the server's route now), `web` (its `deck_url`), `via` (`iroh`, `tailscale` or `address`) and `iroh` (its key). Settings → Hosts → Names and colours shows `via` under each name.
- `deploy/update-all` and `deck-notes` run outside the server and always use the `deck_url`.
- Removing the `iroh` lines puts every host back on its `deck_url` within seconds, without a restart.
- A forwarder ends with its server, even one killed with no cleanup: on Windows it joins a job that closes with the server, on Linux it gets `SIGTERM` when the server dies.

Every host shows the whole network. One of them serves the site at a time, the first in the site order that is up (see [One site on every node](#one-site-on-every-node)); the others hold its state.

**Colour**: Settings → Hosts → Names and colours sets any host's name and colour (`hostnames`), else the inventory's `led`, else the next unused palette colour.

**Phone app host list** (Settings → General → More → Hosts in the app; the app opens the Deck straight away):

- The Deck appears as one entry, named after it, with its nodes listed under it in the site order. Every host opened tells the app the Deck's name, hosts and order, with each host's iroh key where it has one (`deck.json` in the app's files).
- The entry opens the Deck's nodes in the site order (the first one up serves the site); a node that does not answer within 2 s hands over to the next, and the app says which were down. Tapping a node under the entry opens that one. Settings → Hosts → Open another host when this one is down (in the app only) turns the hand-over off.
- A host with both a Tailscale address and an iroh key tries the Tailscale address first, then iroh.
- A host first saved from a pairing code (by its iroh key) joins the entry once opened; a host outside the Deck keeps its own row.
- A pairing link never fails over (its code belongs to one host). Paired devices sync, so pairing once lets the phone into every host.
- Back on a host's page closes an open dialog, else leaves the app.

### Client only

Settings → General → Advanced → Host sessions on this PC, off (`hosting`). Such a PC starts no sessions of its own:

- Its page starts new sessions on the first host in `inventory.toml` that hosts (`/peer/{host}/api/...`).
- The server refuses session starts (`POST /api/agent`, `/api/shell`, `/api/build`, `/api/run/{id}`) with `409`.
- Its iroh tunnel port answers `403` to everything.

The setting is per PC and does not sync.

## Skills

One folder of skills for every agent (`DECK_SKILLS`, default `~/.config/deck/skills`; if a repo contains `bin/fleet-sync.py`, Deck invokes it, otherwise plain `git`).

- When the PC app starts the server (`DECK_SUPERVISED`), Deck pulls that repo in the background via `bin/fleet-sync.py --no-auth --json` when present (falling back to git fetch/merge when absent). If git cannot merge, Deck undoes the merge and opens one Claude session in the repo to pull, resolve, commit and push.
- The shelf's Deck files → Skills shows them ([Shelf](#shelf)).

## Machine notes

An optional git repository (`DECK_NOTES`, default `~/deck-notes`) synced via `deploy/deck-notes` (`sync`, `pull`, `push`, `status`), which runs `bin/fleet-sync.py` when present or `git pull --ff-only` otherwise. Its `inventory.toml` lists multi-host Deck entries.

## Phone app

The Android app (`app/`, Capacitor; `app/push.sh` installs it over adb, the Android Debug Bridge) gives host pages its native plugins. `app/native/MainActivity.java` adds Capacitor's bridge for the `allowNavigation` hosts.

**Dictation**: where the mic button shows, the app uses its Dictation plugin (`app/native/DictationPlugin.java`; the WebView has no Speech API). On Android 13+ it uses Google's on-device recognizer, with formatting (punctuation, capitals) and one session that keeps listening through pauses. Without an on-device model for the language it starts the model download and uses the regular recognizer meanwhile.

## Phone alerts

1. Set `DECK_NTFY=https://ntfy.sh/<random topic>` in `DATA/env` and restart Deck.
2. Subscribe to that topic in the [ntfy](https://ntfy.sh) app.

When an agent tab stops after 20 s or more of work (done, or waiting on a question), the phone gets a notification; a question gets the same notification as any other stop (`deck/alerts.py`): tab name, state and host only, never terminal text. Tapping it opens Deck. The topic name is the only protection on ntfy.sh, so make it long and random, or use your own ntfy server.

## Screen tab

Optional, per host. When `DATA/vnc.json` (`DECK_VNC_FILE`) exists, a Screen tab streams the host desktop with noVNC 1.7 (from the CDN). VNC is Virtual Network Computing.

| `vnc.json` field | Meaning |
|---|---|
| `password` | VNC password |
| `path` | Where the websockify bridge is served on Deck's origin (default `/vnc/websockify`; for example `tailscale serve --set-path /vnc`) |
| `bridge` | websockify's local address (for example `127.0.0.1:6080`). Deck then serves it at `/vnc/` itself, so the tab also works over iroh; without it the tab is hidden over iroh |
| `vnc_on`, `vnc_off` | Commands (argument lists, run without a shell) that start the VNC server when a stream opens and stop it a minute after the last one closes; without them, the Windows **Deck VNC on/off** tasks |

- On a PC, the desktop sits in a side-by-side right pane beside the open tab's chat (sharing the vertical divider with
  Review, Code, and Web; drag to resize, double-click for half and half), with a docked top bar (status indicator, host
  picker, Stream, Zoom, Control, and Chat). On a phone, it sits above the chat with a horizontal divider between them.
  The shelf folds to its strip while the Screen view is open (its remembered state is kept).
- **Chat** (in the bar) toggles the chat pane beside the screen on a PC (expanding the desktop to full width when off),
  or hides the chat history under the screen on a phone while keeping the message box. Remembered per browser
  (`deck.screensolo`).
- Connects only while the tab is open and Stream is on. View-only unless Control is ticked.
- Host picker (beside Control, shown when more than one host has a screen): every Deck host with a Screen tab set up, this
  one first; another host's desktop comes through `/peer/<host>/`. Switching stops the stream and streams the chosen
  host's if one was playing. Remembered per browser (`deck.screenhost`); with nothing remembered it is this host's, else
  the first host that has one.
- The VNC server must be loopback-only, bridged by websockify.

Setup: [screen.md](screen.md).

### Phone screen (WSL hosts)

With the [Virtual Display Driver](https://github.com/VirtualDrivers/Virtual-Display-Driver) installed on Windows ([setup](screen.md#phone-screen-windows-and-wsl-hosts); its `C:\VirtualDisplayDriver\vdd_settings.xml` lists portrait modes, for example 1080×1620…2400), the Screen bar shows **Phone**:

- On: attaches that monitor to the right of the others at the mode closest to the frame's shape, and zooms the stream to it at 250% scaling (phone-sized text). Off detaches it.
- While on, **Windows** lists the desktop's app windows: tap one to move it onto the phone screen maximized, again to send it back. Elevated windows such as Task Manager cannot be moved.
- Implementation: `deck/win/phonescreen.ps1` (SetDisplayConfig + ChangeDisplaySettingsEx, no admin) via `/api/screen/phone` and `/api/screen/windows`.

## Computer sessions

A Computer session runs any installed agent with a host's desktop as MCP (Model Context Protocol) tools, started on that host (user 2026-11-02: "it should be a session on the machine"). **+** (or a host header's +) offers **Computer** where the host has `DATA/computer.json` (`DECK_COMPUTER_FILE`), letting you pick which installed agent drives the desktop when more than one is set up. Opening its tab shows that host's screen beside the chat on a PC (above the chat on a phone), streaming (the Screen tab's picker follows it); the tab bar's Terminal hides it for that tab, Screen brings it back.

- Model: Claude Computer sessions use Settings → General → New sessions → Default model, its Computer row (`model.computer`; blank, Claude's). Other agents use their own Default model row. A chat's own Model pick overrides it; Restart keeps it.
- Passing the desktop MCP server (`deck/computer_mcp.py`, stdio): Claude uses `--mcp-config` and `--allowedTools=mcp__computer`; Codex uses `-c mcp_servers.computer.*`; OpenCode adds `mcp.computer` to `OPENCODE_CONFIG_CONTENT`; Pi loads `deploy/agents/pi-computer.ts` with `DECK_COMPUTER_MCP`; `agy` passes `mcpServers` and `_meta.antigravity.eagerMcpServers` in ACP `session/new` and `session/load`.
- The tools (`deck/computer_mcp.py`):
  `screenshot`, `click`, `double_click`, `right_click`, `move`, `drag`, `type_text`, `key` (chords like `ctrl+c`),
  `scroll`, and `wait`. Each action returns a screenshot after it. Screens larger than 1568 px are sent scaled
  down; coordinates are the screenshot's pixels.
- Stop: the mouse in the top-left corner of the driven screen (or monitor's origin on multi-monitor setups) makes every action fail with a message telling the agent to
  stop and ask. Stop in the chat ends the turn, as in any chat.

| `computer.json` field | Meaning |
|---|---|
| `python` | The Python that runs the server: Pillow, plus pyautogui (X11) or `typesafe_computer_use` (Windows) |
| `backend` | `windows` (a monitor, through SendInput) or `x11` (an X display, through pyautogui) |
| `monitor` | Windows: a piece of the monitor's device name or ID (`BNQ`); unset, the primary |
| `display`, `start` | X11: the display (`:5`), and a command that starts it when its socket is missing |
| `hold`, `on_exit` | X11: a lock file held while the session runs (the desktop's stop script leaves it up), and a command run when it ends |
| `about` | One line telling Claude which desktop it drives |
## Agent browser

Headless Chrome for agents through Playwright MCP (Model Context Protocol), provisioned outside Deck. When `~/.config/playwright-mcp.json` exists, OpenCode sessions attach its `url` (default `http://127.0.0.1:8931/mcp`).

## Reference

Ports, server environment variables and installed files: [install.md](install.md#reference).

### Session environment variables

| Variable | Set on | Value |
|---|---|---|
| `DECK_SESSION` | Every Deck pane and chat | `1` |
| `DECK_SESSION_NAME` | Every Deck pane and chat | The session name |
| `OPENCODE_CONFIG_CONTENT` | OpenCode panes | Deck's OpenCode config: `instructions`, the agent browser MCP (where installed), the sampling plugin |
| `DECK_SAMPLING` | OpenCode panes | Path to `settings.json`, read by the sampling plugin |
| `DECK_SAMPLING_SKIP` | OpenCode panes | Path to `opencode-sampling-skip.json` |

### Data files

All in `DATA` (`~/.config/deck`). "Synced" files are the site's state: the writer changes them and followers sync via snapshots (`deck/site.py`); settings keep their per-node fields (`led`, `folder`, `hosting`) on each node.

| File | Contents | Synced |
|---|---|---|
| `env` | Per-host environment (`KEY=VALUE`) | No |
| `settings.json` | Changed settings and page state | Yes, except per-host keys |
| `buttons.json` | Script and agent keys | Yes |
| `shelf.json` | Shelf items and its trash | Yes |
| `shelf-files/<id>`, `<id>.txt` | Shelf documents and their text | Yes |
| `board.json` | Board cards and trash | Yes |
| `devices.json` | Paired devices (approved ones sync) | Yes |
| `host-key` | Shared host key | No |
| `site-rev.json` | Monotonic site replication revision | No |
| `chat/<session>.jsonl`, `.in.jsonl`, `.hooks.jsonl`, `.state`, `.uploads/` | Chat events, input queue, Claude hooks, saved state, uploads | No |
| `chat/agy/<conversation>.jsonl` | agy chat copies | No |
| `bridges/<session>.json`, `.lock`, `.exit`, `.log` | Each chat's bridge: registry entry, run lock, exit code, output | No |
| `session-trash-local.json` | Closed agent chats (30 days), this host's | No |
| `recent.json` | Recent folders (8) | Yes |
| `runs/<session>.log` | Script output | No |
| `agent-context.md`, `codex-context.md`, `opencode-context.md`, `agy-context/` | Agent notes, rewritten at each start | No |
| `opencode-sampling-skip.json` | Models that reject sampling | No |
| `vnc.json` | Screen tab config | No |
| `iroh.key`, `iroh.id` | Tunnel secret and public key | No |

### HTTP routes

All routes require a paired device, the host's own browser, or the host key, except the open routes: `/`, `/sw.js`, `/static/*` (not `/static/deck.apk`, unless it carries a fresh app link's token), `/api/me`, `/api/pair/claim`. "Host key" marks routes that accept only another host's host key.

**Page and assets**

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | The page |
| GET | `/static/app/*.js` | Page script ES modules (entry: `/static/app/14-start.js`) |
| GET | `/static/*` | Static files |
| GET | `/sw.js` | Service worker |
| GET | `/ws/{name}` | Terminal or chat WebSocket |

**Keys and runs**

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/buttons` | List keys |
| POST | `/api/buttons` | Create or update a key |
| DELETE | `/api/buttons/{id}` | Delete a key |
| POST | `/api/run/{id}` | Run a saved key (optional `model_level`, `model`, `agent`, `text`, `cwd`, `yolo` overrides) |
| POST | `/api/run` | Run a key sent whole (another host's "Run on") |
| POST | `/api/agent` | Start an agent session `{agent, text, cwd, yolo, model, effort, model_level}` |
| POST | `/api/shell` | Open a terminal (`{new: true}` for another) |
| POST | `/api/build` | Start the key builder `{request, agent}` |
| POST | `/api/bug` | Start the bug fixer `{report, agent}`: runs the Default agent (with its default model/effort) in Deck's checkout |
| GET | `/api/folders` | Folder chips: default, recent, projects |

**Sessions**

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/sessions` | This host's sessions |
| GET | `/api/sessions/all` | Every host's sessions (others from a cache) |
| GET (WebSocket) | `/api/sessions/stream` | The same, sent again each time any of it changes (the page's tab column) |
| POST | `/api/sessions/peer` | Another host's session list, pushed when it changes (host key) |
| DELETE | `/api/sessions/{name}` | Close a session (agent chats go to Archive) |
| POST | `/api/sessions/{name}/restart` | Restart its agent |
| POST | `/api/sessions/{name}/move` | Move host |
| POST | `/api/sessions/{name}/rename` | Rename the tab (empty: back to the program's title) |
| PUT | `/api/sessions/{name}/project` | Set its project `{folder}` or `{project}` |
| GET | `/api/sessions/{name}/text` | Plain-text output (Copy text) |
| GET | `/api/sessions/{name}/media/{file}` | A chat's media file |
| POST | `/api/sessions/{name}/upload` | Upload a file to a chat (`?name=`) |
| GET | `/api/session-trash` | Closed agent chats |
| POST | `/api/session-trash/{id}/restore` | Restore one |
| DELETE | `/api/session-trash/{id}` | Forget one |
| POST | `/api/move-in` | Receive a moved chat (host key) |
| POST | `/api/transcribe` | Forward audio to `DECK_TRANSCRIBE_URL` |

**Agent routes** (see [Agents can see sessions](#agents-can-see-sessions), [Shelf](#shelf))

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/agent/sessions` | List sessions |
| GET | `/api/agent/sessions/{name}` | Read one |
| POST | `/api/agent/sessions/{name}/send` | Message one |
| GET | `/api/shelf/agent` | Read the shelf |
| GET | `/api/deck-context` | The note Deck gives agents (Debug view) |

**Shelf**

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/shelf` | List items (each long text cut to 3000 characters, `cut` its full length) |
| POST | `/api/shelf` | Add an item |
| GET | `/api/shelf/{id}` | One item, in full |
| DELETE | `/api/shelf/{id}` | To the trash, or gone |
| POST | `/api/shelf/pin` | Pin a web page `{url, title, note, session}` (`main`, `folder` make it a main page) |
| POST | `/api/shelf/link` | Link a file `{path, title, session}` |
| PUT, GET | `/api/shelf/{id}/file` | Upload or download a document's file |
| GET | `/api/shelf/{id}/mtime` | A linked document's modification time and size |
| PUT | `/api/shelf/{id}/text` | Save a document's text |
| POST | `/api/shelf/{id}/restore` | Restore from trash |
| POST | `/api/shelf/{id}/rename` | Rename |
| POST | `/api/shelf/{id}/main` | Make (or unset, `project: ""`) a project's main page |
| POST | `/api/shelf/{id}/autoname` | Name a folder from its contents |
| POST | `/api/shelf-arrange` | Apply a drag `{order, folders}` |
| GET | `/api/skills` | The skills folder (each skill's name, description and text files) and `notes` (`AGENTS.md` and `hosts/*.md` from `DECK_NOTES`) |
| GET, PUT | `/api/skills/file` | Read (`?path=skill/file` or `?path=@notes/AGENTS.md`) or save (`{path, text}`) a skill or notes file |
| GET | `/api/skills/stat` | Stat (`?path=skill/file` or `?path=@notes/AGENTS.md`) returning `{mtime, size}` |
| GET | `/api/code/list` | Code view: one folder's entries (`?root=FOLDER&path=REL`), folders first, build and cache folders marked `heavy` |
| GET | `/api/code/file` | Code view: a text file as JSON (`text`, `version`, `eol`, `bom`); `binary` or `big` (over 2 MB) without text. Never served as raw bytes |
| GET | `/api/code/stat` | Code view: a file's `mtime` and `size` (the open tab's 2 s check) |
| PUT | `/api/code/file` | Code view: save `{root, path, text, base, eol, bom, create}`; 409 with the file as it is now when it changed since `base` (null overwrites); `create` makes a new file and never overwrites |
| GET | `/api/git/status` | Git panel: branch, ahead/behind, worktree/visibility info, and changed files (`?root=FOLDER`) |
| GET | `/api/git/diff` | Git panel: base (`HEAD` or index) and current working-tree text for editable merge diff (`?root=FOLDER&path=REL&staged=0\|1`) |
| POST | `/api/git/stage`, `/api/git/unstage`, `/api/git/discard` | Git panel: stage, unstage, or discard working-tree changes (`{root, paths, all}`) |
| POST | `/api/git/commit`, `/api/git/pull`, `/api/git/push`, `/api/git/pr` | Git panel: commit staged changes, fast-forward pull, push (with `confirm_public` guard on public repos), or create a GitHub PR via `gh` |
| GET, POST | `/api/git/checkpoints` | List or create a hidden-ref checkpoint (`refs/deck/checkpoints/...`) for a repository |
| POST | `/api/git/checkpoints/restore` | Restore working-tree files from a checkpoint ref (creates a `pre-restore` safety snapshot first) |

**Settings, hosts and devices**

| Method | Path | Purpose |
|---|---|---|
| GET, PUT | `/api/settings` | Read or update settings |
| GET | `/api/hosts` | Hosts, colours, palette, key order |
| GET | `/api/logins` | Shared agent and tool sign-in state across hosts (`?here=1` for this host only; see [Logins](#logins)) |
| POST | `/api/logins/{tool}` | Open a tab running that tool's login; refused when it is signed in unless `?switch=1` (Switch account) |
| GET | `/api/me` | This device's pairing state |
| POST | `/api/app/link` | A link to `/static/deck.apk` that an unpaired browser may open for 10 minutes (the phone app can't save downloads) |
| POST | `/api/pair/start` | Make a pairing code |
| POST | `/api/pair/claim` | Claim a code |
| GET | `/api/pair/pending` | Devices waiting for approval |
| POST | `/api/pair/decide` | Approve or deny |
| GET | `/api/pair/qr.svg` | Pairing QR code |
| GET | `/api/devices` | Paired devices |
| DELETE | `/api/devices/{id}` | Remove a device |
| POST | `/api/update` | Pull the latest code and restart if it changed |

**Sync between hosts**

| Method | Path | Purpose |
|---|---|---|
| ANY | `/peer/{host}/{tail}` | Proxy to another host |
| GET | `/api/site` | Who serves the site, this node's role, the order |
| GET | `/api/site/role` | This node's role and revision (host key) |
| GET, POST | `/api/site/snapshot` | Export or restore every shared file as a gzipped tar (host key) |
| POST | `/api/site/replay` | Shared files a lower node wrote while this writer was away (host key) |

**Screen**

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/screen` | Screen tab config |
| GET | `/vnc/{tail}` | websockify bridge (when `bridge` is set) |
| GET, POST | `/api/screen/phone` | Phone screen status, on, off |
| GET, POST | `/api/screen/windows` | List or move desktop windows |
