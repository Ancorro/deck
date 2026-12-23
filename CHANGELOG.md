# Changelog

Notable changes. Deck updates from `main`; releases are tags with prebuilt binaries
([Releases](https://github.com/Ancorro/deck/releases)).

## Unreleased

### Changes
- Required a second tap (`confirmTwice`) for **Save turn** and **Save messages** under chat replies on mobile (`!wide.matches`) to prevent accidental saves while scrolling (`deck/static/app/10-shelf.js`).
- Added **Model levels** (`weak`, `medium`, `big` — shown as **Default weak**, **Default medium**, **Default big** in Settings → General → New sessions → Model levels, `model_levels`): map each tier to an agent and model (plus optional API `effort`), pick a tier per agent script key (`model_level`, preserving explicit `model` overrides), and pass `model_level` on `POST /api/agent`, `POST /api/run/{id}`, and `POST /api/run`.
- Improved new-user bootstrap, reliability, and documentation accuracy: fixed CI failures in `reveal_label()` (now computed dynamically per platform instead of frozen at import) and `transcribe_up()` (initialized `started` to `None` so systems with `< 60 s` uptime do not hit cooldown immediately); made `deploy/install.sh` validate `apt-get`/`systemctl`, skip `git pull` on dirty/detached checkouts, continue cleanly when optional agent installs fail, and poll server startup for 15 s; logged errors in `deploy/windows-setup.py` instead of swallowing them; added plain `git pull --ff-only` fallback to `deploy/deck-notes` when `bin/fleet-sync.py` is absent; made `deploy/update-all` update the local host when no `inventory.toml` hosts are set; URL-encoded `HOST_NAME` in `deck-pair`; added `encoding="utf-8"` to `DATA/env` reads; exposed `apk` in `/api/settings` so Android browsers hide the download link when no APK is present; improved empty-host login/first-run hints; updated `BUG_PROMPT` to commit locally without referencing an external script; and fixed stale `go-webview2`, `/api/link/*`, `Trash`→`Archive`, broken `agent-browser.sh` refs, and 5 broken Markdown links/anchors.
- Added per-launch agent selection (`pick_agent`, optional `agents` allow-list, and per-agent `bins` wrapper map) for agent script keys (`deck/buttons.py`, `deck/api/sessions.py`, `deck/sessions.py`, `deck/static/app/04-pad.js`) and extended `--clean` / `--bin` support across all chat bridge adapters (`opencode`, `claude`, `agy`, `codex`, `pi`) so clean no-harness pipes skip Deck's saved default model/effort and permission-mode overrides.
- Fixed Windows PowerShell syntax errors (`ParserError` / `curl` alias / quote stripping) in agent prompt instructions (`DECK_CONTEXT` in `deck/agents.py`): native Windows agents (except Claude Code, which uses Git Bash, and WSL sessions) now receive `irm` + `ConvertTo-Json -Compress` commands using `$env:DECK_SESSION_NAME` and `@'...'@` here-strings instead of POSIX bash `curl`, and JSON request parsing accepts UTF-8 BOM (`utf-8-sig`).
- Refined mobile UI across all phone screens (`deck/static/style.css`): tightened the top header segmented tab bar so it hugs its tabs with larger tap targets, eliminated the 5px horizontal jump when opening the 14px tab or shelf edge strips, added breathing room and taller touch targets to the bottom key row and composer, gave Settings and dialogs wider usable space with a two-row Logins layout so tool descriptions never truncate, and structured the mobile Board header into a two-row layout with full-width filter tabs and visible card dismiss buttons.
- Fixed chat composer **Down** arrow (`ArrowDown`) failing to return to your saved draft after editing a recalled message or moving the cursor onto the last line of a multi-line or soft-wrapped recalled message (`deck/static/app/09-composer.js`).
- Pi docs: update pi with `pi update --all` so extensions such as pi-claude-bridge keep up (pi 1.10.0 needs pi-claude-bridge 0.13 or later). The live agent test now fails as soon as a turn ends with an error note instead of waiting out its timeout.
- Added **+ Note** to the shelf: a new empty Markdown note that opens in an editor (the reader on a PC, full screen on a phone). The reader's **Edit** works again for notes and text documents, not only skill files.
- Added **Last used** to Settings → General → New sessions → Default agent (`agentlast`): each agent session you start becomes the default, so `+` opens the agent you used last.
- Added **Switch account** beside each signed-in tool in Settings → General → Logins (`POST /api/logins/{tool}?switch=1`): a tab signs the tool out and runs its login again; machine notes with `bin/switch-login.py` handle the tools whose login comes from a stored token.
- Embedded a full Chrome browser window (`--new-window`) inside the Deck Chrome window's Web pane (`deck/chrome_pane.py`, `POST /api/chrome/pane`), reparented into the Deck window with Deck's duplicate tab/address bar hidden: Chrome tabs, bookmarks bar, address bar, extensions, passwords, sync, and Google sign-in all work natively inside the pane, and links clicked in chat open as real Chrome tabs. Removed the WebView2 desktop window so there is one PC app (Chrome app mode) and removed the popup Sign in workaround.
- Added a **Chrome** row to Settings → General → Logins on the PC: **Sign in** opens Chrome's sign-in page in the Deck Chrome window's own profile (`deck/chrome_window.py`, `GET /api/chrome`, `POST /api/chrome/signin`, this PC only), so its extensions, passwords and sync come in.
- Added `deck chrome`: Deck in a Chrome app-mode window, beside the WebView2 app window, with its own profile and a loopback DevTools port (`DECK_CHROME_CDP_PORT`, default 9224) for Playwright MCP.
- Fixed the Deck app window's Web pane showing a blank gray box: `desktop/window_windows.go` now tells the embedded WebView2 it is visible when the pane is shown (and hidden when it is hidden), instead of only showing its holder window.
- Fixed Claude Code choice-dialog scraping (`screen_dialog` in `deck/bridge/claude.py`) for Claude Code 2.1.341+ lower-case key hints (`enter to confirm · esc to cancel`) by matching the dialog footer and folder-trust prompt case-insensitively.
- Fixed Gemini (`agy` 1.5.26+) Computer sessions and lazy MCP tool cards in `deck/bridge/agy.py`: `_meta()` now emits `_meta.antigravity.eagerMcpServers` for Deck's `computer_mcp` servers on `session/new` and `session/load` even when `instructions` is empty, and `call_mcp_tool` updates (and permission prompts) unwrap the inner `ServerName`/`ToolName` and `Arguments` so chat shows the real MCP tool name and arguments.
- Added Up/Down arrow message history recall to both the main composer (`#msg`) and PC Split Chat (`#chat2msg`): pressing **Up** steps backward through the session's previous user messages (merging replayed chat history with locally sent commands such as `/btw` and terminal composer lines, stripping Deck context notes and excluding peer-agent messages), pressing **Down** steps forward back to your preserved draft, and multi-line or edited messages preserve normal cursor movement once you click, arrow horizontally, or type.
- Added compact browser tabs, direct embedded Google (`webhp?igu=1` / `search?igu=1`, omnibox search, **G** and **+** new-tab buttons), and a **⤢** expand-viewer toggle (`#app.review.webwide`) to PC **Web view** while keeping top chrome slim for maximum viewer area.
- Preserved PC **Two-chat view** (double-pane chat) across view switches: moving to Web, Code, Board, Stream, Plugins, or Skill Review now suspends `#chat2pane` instead of clearing `deck-chat2-open`, and switching back to Chat restores the second chat pane automatically.
- Added on-demand speech-to-text service auto-start/recovery (`DECK_TRANSCRIBE_CMD` in `DATA/env`, `transcribe_up()` in `deck/api/host.py`): when `/ws/transcribe`, `/api/transcribe`, or `/api/transcribe/models` cannot reach `DECK_TRANSCRIBE_URL`, Deck spawns the configured command detached with lock/cooldown protection, waits until the server responds, and retries the request transparently.
- Handled `file://` Markdown links and bare `file://` URLs in chat, Shelf, Review, and Board prose (`08-markdown.js`, `#filedlg`, `GET /api/file/info`, `GET /api/file`): percent-encoded paths and `#L` line anchors now render as clean clickable buttons that always open a modal confirmation dialog before downloading (offering **Copy path**, **Open in Code** for text files on PC, **Open in tab** for safe inline PDFs/images/text, and **Download** with sandboxed CSP/`nosniff` headers), and updated `DECK_CONTEXT` to instruct agents to write plain file paths instead of `file://` links.
- Fixed PC Split Chat (`#chat2pane`) jumping off a newly created session when sending its first message: `migrateDraftChat()` now replaces the draft with the real session atomically before running session sync (`dropDraft(..., false)` followed by `upsertSession()`), and `upsertSession()` keeps a short TTL-guarded `pendingUpserts` entry so a stale `/api/sessions/stream` snapshot cannot temporarily drop the new session and kick the right pane to another chat.
- Narrowed the expanded PC session column (`#padcol`) to `200px` (~80% of the previous `252px`, and `min(200px, 34vw)` on narrow PC windows) and updated single-pane chat centering (`--padw`) to match.
- Added framing-bypass fallback for **Web view** in PC browsers (`/api/web/probe` + `/api/web/proxy`): external sites that block framing (such as GitHub) now render inside an opaque sandboxed iframe (`X-Frame-Options: SAMEORIGIN`, no `allow-same-origin`, SSRF-hardened global-IP + redirect + pinned-DNS validation) with in-pane link/form navigation and an **Open tab ↗** link, while local/tailnet pages still load directly.
- Fixed hanging user messages and session-to-session messages: enabled `NATIVE_QUEUE = True` on Gemini (`agy`) so busy background-task sessions no longer hold messages in Deck's local hold queue waiting for **Send now**, and passed `"now": True` from `POST /api/agent/sessions/{name}/send` so inter-session messages dispatch immediately to busy agents.
- Fixed Split Chat, `/btw`, plugin, desktop WebView2, backend sync, and security bugs: fixed `#chat2say` wiping the message box on first submit and `⋯ → Resume` throwing `TypeError` on read-only `dataset`; enabled `/btw` `‹`/`›` paging buttons; fixed WebView2 `Embed()` message queue stalling, dialog/tabmenu overlap, and invalid-URL hiding in `desktop/window_windows.go` and `11-review.js`; fixed `@` mentions in `/skill ...` prompts, queued mention stripping, Split Chat reconnect timer clobbering, mic close state reset, boot session clobbering on saved Web URLs, and Skill Editor dirty guards; escaped/sandboxed `plugin_ui` errors and hardened `/static/deck.apk` case normalization, `git.discard`/checkpoint symlink safety, Windows skill junction toggling and follower sync, `/api/pair/start` and plugin toggle follower forwarding, WSL bridge `quit` + path forwarding, and adapter queue/state edge cases.
- Fixed agent plan-usage / quota reporting across Gemini (`agy`), Claude Code, and Codex: shared host-side usage caches and frontend per-pool syncing keep 5-hour and weekly limits consistent across active and idle sessions (and refresh during long `agy` turns and after Codex turns); `agy` now matches Orchestrator and third-party models against each quota group's description as well as name; Claude preserves its 5-hour chip when a later statusline payload omits it; and all limit chips explicitly display `% used` to avoid confusion with `% remaining`.
- Fixed Code view Git diff viewer edge cases: changing folders via the path box or **↑** now refreshes Git state so **Diff** is not hidden; staged files compare against `HEAD` (instead of showing an empty diff against the matching index); deleted files open as read-only inline diffs instead of 404 errors; files inside nested Git repositories under a non-repo workspace folder enable **Diff**; and inline changed lines are styled cleanly in both light and dark themes.
- Added a collapsible **Skill shelf** (`#skillshelf`) on the right edge of PC Chat view (available in single chat, Two-chat view, and Skill Review mode): filter skills, drag any skill onto either chat to insert `/<skill>` into that chat's message box, double-click a skill/file to open it in the second pane (`#docpane`) with Markdown/source view and inline **Edit** / **Save** (`PUT /api/skills/file`, `Ctrl+S`), or right-click a skill for **Insert**, **Open & edit**, and **Disable** / **Enable** (`disabled_skills`, which also unlinks/relinks agent skill symlinks and filters `/` autocomplete).
- Added full composer parity to the PC **Two-chat view** side chat (`#chat2say`): `/` slash commands & skills autocomplete (`#chat2slashmenu`), `+` file/Shelf attach + paste/drop upload, voice dictation (`#chat2mic`), **⋯** session actions (`#chat2harnessbtn`), Model/Effort/Mode/Planner/Executor pickers (`#chat2msgmenu`), and the context/usage ring (`#chat2statusring`).
- Added `@` session mentions in both the main chat and side chat composers: typing `@` searches live sessions across hosts and inserts `@<session>` (or `@<host>/<session>`), appending a clean `[Deck: mentioned sessions: ...]` context note on send (stripped from user bubbles) with each mentioned session's metadata and `/api/agent/sessions/...` routes.
- Fixed chat draft persistence across main chat and side chat (`#chat2msg`): drafts now save on input, blur, dictation, palette/skill insertion, swap, tab hide, and unload (`beforeunload`/`pagehide`/`visibilitychange`), and follow sessions when switching or swapping panes.
- Stopped the **Report a bug** dialog from switching the main view to the newly started bug-fixer session on submit (now closes the modal, shows a toast, and refreshes tabs in the background).
- Fixed small PC browser windows switching to the phone UI below 1100 px: PC vs phone layout now follows `html.pc` (`(min-width: 1100px), (pointer: fine)` plus the documented `?pc` / `?pc=0` override in `index.html` and `01-core.js`) instead of raw viewport width alone, keeping the PC composer, sidebar, view tabs, and sizing preferences on narrow desktop windows with responsive header/sidebar spacing while phones keep the compact mobile layout.
- Added `/btw <question>` ephemeral side questions across all Deck agent chats (Claude Code, Codex, OpenCode, Pi, Gemini `agy`, and fork-capable ACP agents): runs in parallel without interrupting an active turn or adding to the main conversation history, streams Markdown into a dismissible overlay above the composer (in both single-pane and PC Split Chat, with Copy, Stop, history paging, `Esc`/`×` dismiss, and `/btw` to reopen the last answer), and appears in the `/` slash command palette.
- Centered the PC single-pane chat column (messages, composer, project bar, step bar, status line, and scroll-to-latest button) in the window instead of offsetting it by the left session column (`#padcol`), while keeping symmetric per-pane gutters in split views and clamping smoothly at narrow widths.
- Fixed buggy Board card deletion and restoration across multi-host sites and rapid clicks: `board.delete()` and `board.restore()` now call `site.note_write("board.json")` (waking snapshot replication immediately), and the Board frontend adds a request sequence guard, optimistic settle hold, immediate badge/empty-state updates, rollback on failure, and skips redundant DOM rebuilds when the rendered cards have not changed.
- Added **+ New chat** in the PC **Two-chat view** empty right pane (`#chat2empty`) and right-pane title menu, with full local draft chat creation, switching, and first-message materialization in `#chat2pane`.
- Removed active-pane selection from PC **Two-chat view** (no focused-pane top accent line or focus-targeted sidebar clicks): clicking a sidebar tab now always opens in the left pane, while right-pane selection uses the right pane's title menu, right-click tab **Open in right pane**, Shift+click, or dragging a tab.
- Moved the **Scripts** button out of Board to directly above **Trash** at the bottom of the left session column (`#padscripts` / `#scriptsbtn`), opening a **Scripts** modal dialog (`#scriptsdlg`) with all script keys and **+ New script** (and mounted `#tabmenu` inside open dialogs so right-click Edit/Delete works cleanly inside modals).
- Improved PC **Two-chat view** session switching: replaced the right-pane native `<select>` dropdown with a slim title bar Deck menu that does not flicker on live updates, added **L**/**R** tab badges, drag-and-drop from sidebar tabs onto either pane or the right-edge **Split chat** rail, and Shift+click to open on the right.
- Fixed the PC **Two-chat view** right pane (`#chat2pane`) so it matches the primary chat: pane surface tokens (`--c-*`), chat prose typography (`--fs-chat` / `--prose`) and gutter, **Tool calls in chats** (`.notools`) filtering, a full-width rounded composer pill (`#chat2msg` borderless/auto-sizing, Send hidden while working without text, `.chat2foot` outside the pill), and a scroll-to-latest **↓** button.
- Added a PC **Two-chat view** expanded from a thin right-edge **Split chat** column (`#chat2rail`) in Chat view (`#chat2pane`, resizable with `#docgrip`), with a live second chat stream, session picker, **⇄** left/right swap, composer, Stop button, status line, right-click tab **Open in right pane**, and collapse back to the right edge.
- Added **AGENTS** (`AGENTS.md` and `hosts/*.md` from `DECK_NOTES`) to **Deck files** at the top of the Shelf (opening live in Review), and updated `DECK_CONTEXT` so agents do not save, pin, or link deliverables to the shelf by default.
- Fixed the top-left Deck header name and LED showing the follower host's alias instead of the active site host (`GET /api/site` writer), and restored the chat status line (`#agentbar`) under the message box on PC browsers so `Show status line`, `Status line items`, and `Status line format` work on PC as well as phones.
- Fixed Gemini (`agy`) sessions started with an initial prompt immediately flipping from `working` to `your_turn` on startup (`finish_ready()` now only emits `your_turn` when no turn is active).
- Fixed slash commands and composer/Harness command menus (`/resume`, `/mode`, `/compact`, `/plan`, etc.) on brand-new local draft chats: typing a `/command`, clicking a Harness command, or opening a bridge-backed menu now starts the session cleanly and delivers the command through the bridge instead of showing `"Send a first message to use this menu"` / `"Terminal not connected yet"` or passing the slash command as an initial CLI prompt.
- Fixed overlapping chat menus (`#harness`, `#msgmenu`, and `#slashmenu` are now mutually exclusive, `.hpop`/`.msgmenu` sit at `z-index: 25` above sidebars, right-aligned menus clamp left overflow in narrow split panes, and `.msgbar` wraps cleanly in all split views), and added **Restart** to the right-click session tab menu.
- Moved **Scripts** out of the left session column (where they hid whenever a right pane was open) into a collapsible **Scripts** section at the top of **Board**, and split **Stream** and **Web** back into two separate top-bar view tabs.
- Instant-feeling chats and tabs: **New session** opens a local draft tab immediately (0 ms) and spawns the host agent bridge only when the first message is sent (passing picked model, effort, and folder in one request); swapping agents runs non-blocking on the backend while preserving messages typed mid-swap (`command_pos` + PID-scoped `quit`); closing and renaming tabs update optimistically without waiting on `poll()`; messages typed while a chat WebSocket connects buffer and flush automatically; and remote host New Session pickers open immediately from cached settings.
- Streaming agent replies now render Markdown live as chunks arrive instead of waiting for the full message to finish (deferring async Mermaid diagrams and unclosed LaTeX fences until finalized to avoid flicker).
- Fixed Claude chats getting stuck showing **Working…** after a turn, local slash command, `/clear`, API error, or answered prompt finishes (synced `busy` with bridge state, cleared working on fresh local command replies, session switches, API error records, and `idle_prompt` notifications, and avoided re-arming working on late `end_turn` replies).
- Quieter chats: a long turn no longer shows every checklist update as its own open card (only the chat's newest checklist stays open, until its steps are done; the others are one line that opens on a click, and an open card is no wider than 560 px); the bar above the message box is a plain line until its list is opened; and on a PC only the newest reply shows **Hide reply**, **Save turn** and **Save messages**, while an older reply's show when the pointer is on that reply.
- A chat at its last message stays there when its pane changes size (a view opened beside it, the message box growing, a phone's keyboard) instead of leaving the last lines under the message box.
- Chat and Board details: the **Effort** button shows the session's effort when the agent names it in the model label (Claude: `Opus 5.5 xhigh` reads **Opus 5.5** and **Extra high**) instead of the word Effort; the Context popover says Context once; a Board card names its session by title instead of its id, fades where its text is cut, and no longer stretches to the tallest card in its row; Code's folder box shows a long path's end without moving its leading slash; the session column's arrow, **New session** and the microphone have tooltips.
- Chat step checklists no longer show twice, one above the other: the pinned bar above the message box starts as its one-line summary (count, current step, progress) and opens on a click; the card in the reply keeps the full list.
- Question cards: options are equal neutral buttons instead of each being a primary button, long options sit one per row, a multi-select option carries a check box (ticked and outlined once picked), **Submit** / **Send** is the only filled button, and **Skip** is quiet text.
- PC chats: **Working…** moved out of the pill that floated over the last lines of the chat and into the row under the message box, and a round **↓** button appears over the chat's end after scrolling up, to go back to the newest message.
- UI consistency pass: corner radii come from one scale (`--r-xs`, `--r-s`, `--r-m`, `--r-l`, `--r-pill`) instead of 22 raw values, no text sits under the 12 px floor (model picker badges and counts), colours come from the tokens (diff colours, warning fills), every segmented control marks its selected button the same way (`--seg-shadow`), the open session column's `+` reads **New session**, a working session's spinner sits level with its title, a sent message outlines on hover (it opens on a click), dialog checkbox labels are sentence case, and a phone's status line fades at its cut end.
- Added rendered **Mermaid** (` ```mermaid `) diagram blocks (lazy-loaded SRI-pinned `mermaid@11.17.2`, strict security mode, light/dark theme sync, error fallback, and Source/Preview toggle) and rendered **LaTeX** (` ```latex ` / ` ```tex ` / ` ```math ` fenced blocks plus standalone `\begin{equation|align|gather|multline}` environments) across Chat, Review, Shelf, and Board.
- Upgraded `deck-iroh` (`tunnel/`) to hybrid post-quantum TLS 1.3 key exchange (**`X25519MLKEM768`**) by switching `iroh` from `tls-ring` to `tls-aws-lc-rs` with `rustls` `prefer-post-quantum`.
- Added clean (no-harness) chat mode (`clean: true`, optional `wsl: true` on Windows, and optional `bin` wrapper on agent buttons / `POST /api/agent`) so isolated agent chats run with zero Deck context, timestamp stamps, or `DECK_*` environment variables.
- Reworked the closed-chats **Trash** menu from a cramped inline sidebar drawer into a modal dialog (`#tabtrashdlg`) with live search, host filter chips, one-row **Restore** / **Delete** actions, and confirmed **Empty trash** (`DELETE /api/session-trash`).
- Added stale-while-revalidate `localStorage` caching for Chat composer menu buttons (`/effort`, `/mode`, `/planner`, `/executor`, `/resume` via `deck-menu-cache`, with instant click queueing before live reply) and the Scripts pad buttons (`deck-buttons-cache`).
- Added Antigravity-compatible plugin support (`deck/plugins.py`, `deck/api/plugins.py`, `deck/static/app/13-plugins.js`):
  - Discovers plugins with `plugin.json` from `DECK_PLUGINS` or default roots (`DATA/plugins` and `~/.gemini/config/plugins`), alongside the built-in **Review** plugin (combining the Review document reader and Shelf sidebar into one plugin), with **Settings → Plugins** toggles stored in `settings.plugins`.
  - Gives native built-in plugins (**Shelf & Review**) their own view tab in the top bar, while grouping enabled external GUI plugins (Antigravity MCP Apps) into a **Plugins ▾** dropdown menu in the top bar, opening in a right-hand split view beside Chat on PC (full-screen on phones).
  - Hosts MCP Apps (`ui://.../app.html`) interactively in a sandboxed same-origin iframe (`X-Frame-Options: SAMEORIGIN`, `frame-ancestors 'self'`) bridged via JSON-RPC `postMessage` (`ui/initialize`, `tools/call`, `resources/read`, `ui/open-link`, `ui/message`, live theme sync) over lazy-started stdio MCP servers with 10-minute idle shutdown.
- Fixed **Queue** mode (`sendmode: "queue"`) across all agent adapters (`agy`, `codex`, `opencode`, `pi`, `acp`, and `claude`) so messages typed while an agent works are held until the turn completes (with **Send now** and **Edit** buttons), while **Send now** (`sendmode: "now"` or `Ctrl+Enter`) steers immediately.
- Moved the embedded native browser (WebView2 in `deck-app.exe`, iframe in regular browsers) into the **Screen** view as a **Desktop | Browser** mode toggle, removing the separate **Web** tab.
- UI & polish improvements: carded **Settings** dialog layout, flat non-bubble **Layout** buttons, removed the `REQ` header indicator, compact `+` attach menu (**Upload files from device…** + expandable **Attach from Shelf**), fixed minimized session column height so rows never shift vertically, tighter spacing between thinking blocks, full words in the chat status line (`Context`, `5-hour`, `Weekly`, `Medium`, `Bypass permissions`, `Accept edits`), and consistent host alias display across the header, sidebar, status bar, and Screen picker.
- Added **Settings → Appearance → Layout & keys → Session column fully collapses** (`padfullshut`) so the PC session column can collapse to a thin edge strip instead of the icon rail.
- Redesigned the PC chat composer into a rounded `Reply` pill with an in-pill Stop/Send button and a single unified footer row below (`+`, mic, and Harness chevron on the left; centered status line telemetry; live Model, Effort, and Mode controls on the right).
- Added an ORX-inspired grouped provider/model picker (`GET /api/models`) with disk + `localStorage` stale-while-revalidate caching, startup prewarming, live search, manual refresh (`↻`), and in-session agent swapping (`POST /api/sessions/{name}/swap`), plus a `+` attachment picker to choose files/items directly from Shelf or upload from device.

### Fixes
- Fixed shelf, Board, skills, and code routes (`deck/api/shelf_board.py`) returning 500 on unexpected file errors: they now answer with JSON 4xx responses, and a missing skills file returns 404 instead of 400.
- Fixed permission modes across all agent bridges and exposed the **Mode** button and `/mode` switcher for Claude, Codex, OpenCode, Gemini (`agy`), and generic ACP (all agents except Pi):
  - **Gemini (`agy`)**: separated `auto` ("Auto (safe commands)", which still prompts on irreversible actions) from `yolo` ("Skip permissions (YOLO)"), and ensured switching into `yolo` leaves `plan` mode.
  - **Claude Code**: non-YOLO sessions now explicitly pass `--permission-mode default` so host `defaultMode: "bypassPermissions"` settings cannot silently bypass Deck; added live `/mode` (`default`, `acceptEdits`, `auto`, `plan`, `dontAsk`, `bypassPermissions`) with clean in-place restart and transcript mode persistence without conflicting `--dangerously-skip-permissions`.
  - **Codex**: added live `/mode` (`read-only`, `workspace-write`, `auto`, `yolo`) applying per-turn `approvalPolicy` and `sandboxPolicy` overrides and emitting the mode chip in the `mode` slot.
  - **OpenCode**: non-YOLO sessions now merge `bash: "ask"` and `edit: "ask"` into `OPENCODE_CONFIG_CONTENT` so workspace edits and shell commands prompt instead of auto-allowing; added `/mode` (`ask`, `accept-edits`, `plan`, `yolo`) and `/plan` switching OpenCode's `plan` agent, and fixed the status-bar `mode` slot.
  - **Generic ACP**: switching `/mode` now clears `yolo` and `allow_all` so stricter modes prompt as expected, and offers an explicit YOLO option alongside agent-advertised modes.
  - **Agent swap**: `swap_agent` now clears saved `prefs` (`model`, `effort`, `mode`, `orchestrator`, `yolo`) when changing agent type so incompatible mode names do not leak across bridges.
- Chat tool cards and notes-file detection now read `agy` 1.5.22+'s capitalized `Edits` array (`Target`/`Replacement` hunks) as red/green diffs instead of a raw JSON row, and `agy` multi-edit permission cards show the tool kind and edit count.

## 0.7.0 (2026-12-01)

### Changes
- Refined Chat and Board layout:
  - Renamed the **Terminal** view tab to **Chat**.
  - Simplified the chat log to reduce visual clutter (borderless single-line inline tool rows, hairline-only expanded thinking blocks, unbordered inline code, flat code blocks, checklists, and question cards) and made the message box smaller while removing the collapse toggle (`#msgshut`).
  - Refactored **Board** from a zoomable absolute-positioned corkboard into a structured, filterable responsive card grid (**All**, **Alerts**, **Status**, **Notes**, **+ Card**, **Trash**) that opens in the PC side split pane beside **Chat** (sharing the horizontal divider with Review, Code, Web, and Screen) while staying full-screen on phones.
  - Simplified typography onto a unified 3-step UI scale (`--fs-sm` / `--fs` / `--fs-lg` with a 12px floor, tracking `Text size` gently within 13–15px and scaling with `UI text`) paired with proportional chat-internal secondary sizing (`--fs-chat-sm`), restrained `.cprose` heading ratios (`1.15em / 1.07em / 1em / 1em`), 3 weights (`400 / 500 / 600`), exact `font()` sizing without the `+1px` chat offset, pre-paint `--chatfont` initialization, and unified Review/Code text scaling.
  - Compacted the top header, auxiliary pane bars, message box, and chat status bar to give more vertical space to the chat log.
  - Simplified the Settings dialog to a single clean column under a solid sticky header + tabs (removing the multi-column layout and fixing `<select>` overlap on long model names), moved visual/display settings (`UI size`, `UI text`, `Tool calls in chats`, `Thinking expanded`, `Infra changes expanded`, `Message box`, `Shelf: new items go`) into **Settings → Appearance**, and added chat status line customization (`Show status line`, toggleable `Status line items`, and optional `Status line format` template).
- Added Git integration to Deck (`deck/git.py`, `deck/api/git.py`, Code view Git tab, and `@codemirror/merge` editable inline diff):
  - **Read-only status & editable inline diff**: Code view gains a **Files | Git** sidebar switcher showing branch, ahead/behind counts, worktree/visibility badges, and changed files, refreshed on save and agent turn end. Opening a changed file or toggling **Diff** renders CodeMirror 6's editable `unifiedMergeView` with per-hunk revert and hunk navigation (**↑** / **↓**), saving through `PUT /api/code/file` with SHA-256 version checks to prevent overwriting concurrent agent edits.
  - **Git actions**: stage/unstage (per-file or all), discard (double-click confirmed), commit (without AI attribution), fast-forward pull, push (with confirmation prompt on public repositories), and GitHub pull request creation via `gh pr create`.
  - **Opt-in Git worktrees**: New session and Ask dialogs include an optional **Start in a new Git worktree** toggle (off by default, keeping the main repository tree as default).
  - **Turn checkpoints**: opt-in Settings → General → Advanced → Git turn checkpoints (`git_checkpoints`) snapshots the working tree into hidden Git refs (`refs/deck/checkpoints/<session>/<turn>`) after each agent turn without touching the real Git index, with manual snapshot and safe rollback (taking a `pre-restore` snapshot first) in the Git tab.
- Added a generic Agent Client Protocol adapter (`deck/bridge/acp.py`, JSON-RPC 2.0 over stdio) for third-party/new ACP agents configured via Settings → General → Advanced → ACP agent command (`acp_command`) or `DECK_ACP_CMD`, leaving the five existing native bridges (`claude`, `codex`, `opencode`, `pi`, `agy`) untouched.
- Refreshed Deck's UI and Screen layout:
  - Layered dark (cool slate) and light (cool alabaster) surface palettes, segmented pill view tabs in the header, compact desktop sidebar rows with tinted active highlights, structured tool-call cards and thinking rails, elevated composer and question cards, rounded Board cards, and a unified 5-step typography scale separating UI chrome sizes (`--uitext`) from conversation text size (`--chatfont`).
  - Moved the **Screen** view into a side-by-side right pane beside the chat on PC (sharing the horizontal splitter and unified top bar with Review, Code, and Web, with a docked status/controls bar and Chat full-width toggle), while keeping the stacked layout above chat on phones.
- Simplified and slimmed down backend and frontend:
  - Converted `deck/static/app/*.js` to native ES modules loaded from `/static/app/14-start.js` (dropping the `/static/app.js` server bundle and `APP_ORDER`).
  - Made the Review pane read-only (code editing remains in the Code view), dropped client-side `pdf.js` and `mammoth.js` PDF/DOCX parsers (PDF/Word files open in a browser tab or download directly), and dropped `/api/web/check` and docked pop-up fallbacks for the Web pane.
  - Removed the Brain workflow, the OpenClaw adapter (`deploy/agents/openclaw-bridge/`), session descriptions (`deck/describe.py` and `/api/sessions/{name}/describe`), legacy non-detached tmux chat mode, the `openrouter` setting, the Google Docs instruction from `DECK_CONTEXT`, and dead endpoints/helpers (`POST /api/clear`, `POST /api/sessions/{name}/send`, `/api/site/journal`, `Agy.copy_notes`, `site.seq`, `access.local_name`/`sender`, `skills.ensure`, `auth.ensure_host_key`).
  - Consolidated backend agent metadata (`deck/agents.py`) and shared `shorten_home`/`project_slug` helpers (`deck/config.py`), centralized step normalization in Python (`deck/bridge/bridge.py`), removed hardcoded `agy` model codenames, and skipped redundant frontend/peer polling while live WebSockets or fresh peer pushes are active.
- `agy` ACP bridge: added per-session Orchestrator **Planner** and **Executor** split controls (`/planner`, `/executor`, `/orchestrator`, plus **Planner** and **Executor** buttons in the chat bar when an Orchestrator model is active) using a per-session `--cli_dir_name` settings overlay, and added a dedicated step checklist widget (both a live pinned bar above the message box and a single in-place checklist card per turn) for `update_steps` / `TodoWrite` updates instead of raw tool call rows.
- Computer mode now passes Deck's desktop MCP server (`deck/computer_mcp.py`) to every agent in Deck (`claude`, `codex`, `opencode`, `pi` via `deploy/agents/pi-computer.ts`, `agy` via ACP `mcpServers`, and `openclaw` on a local Gateway), and **+** → **Computer** lets you choose any installed agent.
- Header bug button (`/api/bug`) now launches the configured **Default agent** with its Settings default model and effort instead of hardcoding Claude Opus at medium effort.
- Streamlined Deck across backend and frontend:
  - Replaced incremental `journal.jsonl` replication (`deck/site.py`) with persisted monotonic revisions (`DATA/site-rev.json`) and manifest-verified snapshot transfers so `shelf-files/` deletions replicate reliably (`GET /api/site/journal` returns 410 pointing peers to `/api/site/snapshot`).
  - Consolidated `deck/api/` from 17 modules to 6 route modules (`access`, `host`, `sessions`, `terminal`, `shelf_board`, `site_peers`) plus shared atomic storage helpers in `deck/store.py` and shared `JsonRpcAdapter` in `deck/bridge/adapter.py`.
  - Standardized UI onto the `plain` surface tokens folded directly into `deck/static/style.css`, removing alternate look stylesheets (`deck/static/looks/`).
  - Replaced `12-editor.js` / TipTap (`esm.sh`) with inline CodeMirror 6 editing in Review (`openInlineEditor`), and consolidated frontend host URL, pointer drag, popup menu, and agent configuration helpers in `deck/static/app/01-core.js`.
  - Retired unused features and routes: `desk-goal` runner (`Screen` goals/settings), `deck/notes.py` HTTP/carry/UI routes (machine notes sync via `infra/bin/fleet-sync.py` and `deploy/deck-notes`), dynamic UI PC-linking codes (keeping `inventory.toml` iroh routing in `deck/links.py`), `textterm` / `#term2col`, `crop` terminal bar, `saves`, `pidurable` (`pi-durable`), and retired `deploy/agents/*` helpers replaced by `infra`.
- Settings → General → Logins now shows one unified shared list across hosts (showing per-host drift inline when one host needs sign-in) instead of split per-host sections, adds `?here=1` to `GET /api/logins`, labels `agy` as **Gemini**, and appends Windows fallback directories after inherited `PATH` so `infra/bin/shims` is not shadowed.
- New session, Default agent, Default model/effort and key pickers name agy **Gemini** (Google's Antigravity CLI), so Gemini is easy to find in those lists. Settings → General → New sessions → Default agent lists every agent (one not set up on the host serving the page is marked), so Gemini can be the default from any host.
- agy chats now run over Antigravity's Agent Client Protocol (`agy acp --stdio`): streamed thinking blocks, native tool permission cards, native `ask_question` cards (including multi-select and multi-question), live context usage, in-place `/model`, `/effort` (including `xhigh` and `max`), `/mode`, `/compact`, Stop (`session/cancel`), and full history replay on Restart and `/resume`.
- Script keys: **Fields** in the key editor (e.g. `Link, Size in MB`) gives the ask sheet one box per field, passed as `$1`, `$2`...
- Script keys can hand files to the device that pressed them: a file the script puts in `$DECK_OUT` is saved by the key's window (a browser: its downloads; the phone app: Documents/Deck), and `.<file>.saved` beside it tells the script it arrived.
- Review: **Source** / **Rendered** in the reader's bar switches a Markdown document (or saved turn) between formatted and its raw text, remembered per browser.
- Claude's "You should know" card: **Turn off suggestions** now turns the plugin off in Claude's settings (`enabledPlugins`) and stops its cards in the chat. It used to press the card's hotkeys 4 4, which went into the next message as "44" when the card took no keys. The card's other buttons press keys only while the card is on Claude's screen.
- `tests/test-deck.sh start|stop|url|log [PORT]` runs a test Deck next to a real one and stops it by pid file (agents' `pkill -f DECK_PORT=8790` killed their own shell).

### Fixes
- A Claude chat started through a `.cmd` wrapper on Windows (such as a shim that injects a login token) now gets its whole first message: cmd.exe cut it at the first line break, so bug-button reports arrived as one line. The message is typed into Claude instead.
- Audit fixes across frontend, server, site replication, bridges, and tunnel (preserving all remote-control features): fixed missing ES module `wsPath` import, removed leftover `picking` call, scoped `11-review.js` `MutationObserver` and switched doc polling to lightweight `GET /api/skills/stat` and `/api/shelf/{id}/mtime` checks, and invalidated sibling `/static/app/*.js` entries in `sw.js`; hardened `/peer/*` path normalization, `DummyCookieJar` on `peer_http`/`session_move`, `X-Deck-Proxy` checks on internal host routes, PDF `object-src 'self'` / DOCX attachment handling, and strict session-name validation (`valid_session_name`) across WebSocket/upload handlers; made `site.restore` / `site.replay_tar` stage archives before mutating `DATA`, added `site.note_write` for direct local writes, backed up un-handed-over changes on repeated handover failures, and rejected boolean/non-finite numeric settings; added locks around shared bridge `asks`/`waiting`/`_settings_cache`, replaced `pty.fork()` with `pty.openpty()` + `Popen` and fixed Windows busy-loop PTY reads in `claude.py`, added atomic `.tmp` writes and URL-quoted OpenCode IDs, clamped `computer_mcp` `wait`/`settle` delays, and added tunnel peer connection limits, `accept_bi` idle timeouts, and Windows `icacls` ordering before writing tunnel keys.
- Hardened server, tunnel, desktop app, Android app, and frontend security and reliability: enforced `Origin` checks on `/vnc/` and `/api/sessions/stream` WebSockets; blocked path traversal and internal `host_only`/replication routes through `/peer/<host>`; added `CSP: sandbox` / `nosniff` / attachment headers on `/api/shelf/{id}/file` downloads and raster-only `data:image/` + `svg`/`math`/`template`/`style` sanitization in `safeHtml`; added `DummyCookieJar` + private-IP SSRF guards in `/api/web/check`, Web-pane iframe sandboxing, follower-safe `Secure` pairing cookies and `PER_NODE` settings splitting, gzipped tar replication/deletion handover with hysteresis, bounded queues and lock safety across chat bridges, supervisor PID locks and rotating logs in `desktop/`, bounded stream concurrency and lock-free `open_bi` in `tunnel/`, Android Dictation/Tunnel lifecycle fixes, and safe key/env parsing in deploy scripts.
- Fixed UI and reliability bugs: `#toasts` renders in the browser top-layer (`popover="manual"`) above open `<dialog>` modals; `#harnessbtn` has `type="button"` so opening Harness inside `#say` never submits the form; closing a Code view tab clears `cmShownKey` cleanly so prior buffers are not restored onto the next tab; mobile tablet/phone outside-click listeners keep `#tabmenu` and `.fullread` usable; Android shell `reach()` probes cached iroh tunnel ports before failover and rejects plain `http://` additions.
- Fixed backend/bridge edge cases: atomic PID/thread-scoped temp writes with Windows retry in `deck/store.py`, follower forwarding for `POST /api/shelf-arrange` and pairing routes, `asyncio.to_thread` wrappers for git/file checks and `tailscale whois`, thread-safe Claude terminal grid locking, OpenCode pre-session command queueing, Agy ask cancellation on Stop, and monitor-relative Screen stop guard in `deck/computer_mcp.py`.
- Script output shows the downloaded file and a **Save on this device** button, with a choice of save location in supported browsers.
- Machine notes sync (`infra/bin/fleet-sync.py` and `deploy/deck-notes`) safely skips merges when local tracked files are dirty instead of aborting user merges.

## 0.6.0 (2026-11-22)

### Changes
- Chats: Ctrl+Enter (Cmd+Enter on a Mac) in the message box sends the waiting messages now, as their Send now does, with any typed text.
- Chats show a thin scroll bar at their right edge; it was hidden.
- Chats: tap one of your messages for Collapse (beside Back to this) to fold it to its first two lines; a tap on it shows it all again. Offered on messages longer than two lines or with attached shelf items.
- PC: the tab column and the shelf always sit at the window's edges. The draggable margins beside the session pane are gone, with the Fullscreen button and Settings → Advanced → Resizable session pane; saved layouts keep their other settings.
- Paste images and files into a chat (Ctrl+V): a screenshot or files copied from the file manager upload and attach to the next message, as with `+`.
- Two-column Terminal (PC): rest the mouse on the Terminal tab for a second and pick Two columns to show a second live terminal beside the first, with its own session picker.
- The message box and slash-command lines follow Text size in every look; the Message, Plain, Blueprint and Zine looks had tied them to UI text.
- Saved layouts keep UI size, UI text and Text size as well as the columns, and their buttons restore all of them (before, only the columns were saved).
- Code view (PC view tab, between Review and Web): the chat, a code editor (CodeMirror 6) and, in the shelf's place, a file tree of the folder the open session works in, on its host. Ctrl+S saves; a save refuses to overwrite a file an agent changed meanwhile and offers Reload theirs or Overwrite with mine; an open file an agent changes reloads by itself unless it has unsaved edits; Deck's reload after an update waits for unsaved edits. Sessions report the folder their agent moved to (`PUT .../project {folder}`), which the tree opens.
- Deck app window (Windows): `deck-app.exe` opens Deck in its own window (WebView2) with a taskbar button and a Start menu entry (`deck shortcut`); links to other sites open in the default browser, the title bar follows light and dark, and the Web view loads any site with the window's own logins.
- A new Deck mark, Stack: a deck of session cards, the live one in front in Deck's orange with its LED, for the browser tab (now versioned, so a cached old icon is replaced), the home-screen icon (with a full-bleed maskable version) and the app window.
- Settings → General → New sessions → Default model has a Computer row: the model Computer sessions start on (Claude's list; blank uses Claude's).
- Phones: the shut shelf is as narrow as the shut tab strip in every look (Plain and Message made it 28-30 px).
- Phones: the open shelf is as wide as the open tab column (at most 48%, 210 px), so the chat shows beside it.
- Session note: agents ask through their question tool with options as buttons, Yes and No for yes/no questions, context inside the question.
- Machine notes: a host whose notes stop taking other hosts' changes (uncommitted edits or a conflict) gets a Board alert naming the changed files, removed once a sync merges again. Before, the warning went only to the session-start hook, which hides it.
- PC app: when a server start fails fast, the next start takes the server's packages from uv's cache (`--offline`), then the one after goes online again. Before, a PC with no DNS (Domain Name System) after logon could not start Deck until the network came back (48 minutes once), though the packages were already cached.
- Machine notes: a new file nobody has committed yet (a session's script, a `.claude/` worktree) no longer stops the sync; only uncommitted edits to tracked files do. Before, one such file on one host stopped merges and pushes for every host.

## 0.5.0 (2026-11-14)

### Changes
- Chat UI refactor: consecutive tool and thinking steps group tightly together, fenced code blocks render as cards with a language bar and Copy button, headings and lists have cleaner spacing and hanging indents, Plain centers chats into an 820 px column on wide screens, minimal single-line tool call rows are kept across looks, and `agy` tool calls render in the same style (`$ cmd` + description, colored diffs, and written file content).
- Dark mode menus and `<select>` option lists use opaque surface and text colours across all looks.
- Closing a session tab lives in the tab menu (right-click on PC, hold on touch) rather than tapping the active tab twice.
- agy chats in Ask before tools (the default for a new chat) ask again before running a tool: agy 1.5.7 made Auto its default mode, so tools ran without asking while the bar showed `ask`. Deck now starts agy in Default mode for that session.
- Claude chats on Windows start in seconds again: the first message waited 90 s, because Claude draws its prompt as `>` there and Deck looked only for `❯` before typing.
- `deck-notes sync` skips a host that is down after one 3-second check of all hosts at once, instead of trying it with git up to three times; a host off for days made every Claude start wait out its 30 s SessionStart hook.
- Layouts menu: UI text (75–150%) sizes the page's own text (tabs, buttons, menus, settings, shelf, board) without zooming the layout; chats and terminals keep Text size.
- The shelf has a Deck files area at its top, styled apart from saved items: Skills lists each skill in the skills folder (`DECK_SKILLS`) with its description and text files; a file opens in Review (the whole text on a phone), and Edit saves it to the skill's own file.
- Claude chats on a host where Claude starts slowly no longer merge the first lines: `/model`, `/effort` and a message sent before Claude's input box showed reached it as one `/model` whose argument was all three, and the request failed. Each line now waits for the input box, and a line after `/model` or `/effort` waits for its reply.
- A Claude chat's `/model` or `/effort` pick no longer changes the host's own Claude defaults with Claude Code 2.1.322, which records slash-command replies differently and saves effort per model.
- Messages sent to a new chat in its first seconds, before its bridge had started (a few seconds on a small host), are no longer dropped.
- A Claude chat's status bar starts on the model it was started with (Settings → General → New sessions → Default model), not the host's Claude default.
- Board cards have an × to remove them and a corner handle to resize them by dragging.
- Settings → General → Logins lists agy: signed in when its model list answers; Log in opens agy to sign in.
- The header shows the word "deck" after the name in every look (Plain, Message and Zine hid it), with a line under the name.
- Settings → General → New sessions → Default model is a menu for every agent, listing the models that agent offers (one list for the whole Deck: the longest any host has).
- Settings looks the same throughout: every control is one kind of row (name, hint under it, control on the right, or under it for a wide one), in every look, on phones and PCs; field names no longer switch to small capitals. Default model and Default effort are headings over their rows. Default folder and Brain data follow the switches in their sections, and Advanced groups its switches. Screen settings uses the same rows and switches (it keeps Save and Cancel). Resizable session pane, PC only, no longer shows on phones. Every place Deck names a setting reads Settings → tab → section → row, and points where the setting is now.
- PC: Settings → General's two columns are balanced: New sessions sits under Deck and Logins, Chat starts the right column.
- The rich document editor's page fills the reader column, with no wide side margins.
- PC: the collapsed session column is wider (52 px, was 40-42).
- PC: the collapsed session column shows the start of each tab's title under its icon.
- Session tabs no longer carry their host's colour dot; the host headers in the column and the session trash keep theirs.
- A session tab's corner shows a small spinner while it works, instead of a ring while it is idle.
- Settings has three tabs: Appearance (Look, Accent colour, Theme, Text size, Quick keys; first), General and Hosts (what only matters with more than one host: names and colours, site order, the phone app's fallback, linking PCs). With one host, Hosts is greyed out and PCs sits in General → More. Done is larger.
- Appearance → Accent colour sets this PC's colour; before, a Deck with one host had no way to change it.
- Logins: Settings → Logins and a new setup step show each host's agents and tools (Claude Code, Codex, OpenCode, GitHub, Hugging Face) as signed in, or **Log in**, which opens a tab running that tool's own sign-in.
- Review: a text document on the shelf (or a machine notes file) redraws within 2 s when an agent changes it, as linked files already did; a ↻ button reloads the open document by hand.
- Hosts in the machine notes inventory can talk over iroh: an entry's `iroh` key routes this host's traffic to it (sessions, sync, moves) through a local `deck-iroh connect` forwarder while that answers, and back to its `deck_url` within about 3 s when it doesn't. Settings → Hosts shows which one each host uses now.
- A `deck-iroh connect` forwarder now ends with its server, even when the server is killed with no cleanup; before, it kept running.
- A script key's tab shows the script's name when the program in it sets no title; before, it showed the folder (often "~").
- Faster tab column: sessions are pushed to open pages and between hosts as they change, instead of each page asking every 2 seconds and each host every 3. A new or closed tab shows in about a quarter of a second, on this host or another. Each host lists its sessions once a second for every page, not once per page. An open page makes about a tenth of the requests it did.
- The Screen tab's desktop viewer (noVNC, about 50 files) loads when Screen first connects, not with every page.
- Removed: reading and continuing an offline host's chat from a copy (Transfer here). Chats are no longer copied to every host. Every line an agent wrote went to every host and counted as a change to the shared state, so each open page re-downloaded settings, scripts, hosts and the shelf (about 1.2 MB a minute) every 2 seconds while any agent worked. Move host still carries a chat between hosts that are up.
- Agent chats no longer run in tmux. Each chat's bridge is a process of its own, detached from the server, so it still survives Deck restarts and updates, with no MSYS2 tmux or bash in between on Windows. Terminals and script keys stay in tmux. Chats already open keep their tmux pane until closed. A chat has no terminal view; a bridge that fails on start shows its output as the tab's preview. After a reboot, chats stay in the tab column as failed, and Restart continues them. Restart on a chat still in tmux moves it out of tmux, on the same conversation.
- Settings: edit the default model for every agent using an alias or model ID. Blank restores the agent default; session model picks remain separate.
- Deck opens on the last view you used (Board, Terminal or Screen), kept per browser. A first visit still opens on the Board.
- Layouts: rename a saved layout in place, or save the current columns over it. Right-click its header button, or pick Edit in the Layouts menu. A named layout's button shows the name you gave it.
- Board: each project has one status card (key `status-<repo>`) that every session in the project updates, instead of one per session. The agent prompt now tells each session to update it after each large step.
- Shelf: PDFs and other documents download on a PC. A document's card has Download beside Review, and the Review reader has a Download button for the open document; both save the file itself (a PDF as the PDF), from whichever host has it.
- Screen: more room for the desktop. The bar floats over the stream and fades while you watch, the shelf folds while Screen is open, the desktop takes 80% of the height by default, and a new Chat button hides the chat history so only its message box stays.

### Fixes
- Trash: closing a chat on a host that isn't the site's writer put nothing in the Trash, since the writer's copy of the shared trash file replaced it, and Restore went to the writer's host. Each host now keeps its own trash again (`session-trash-local.json`), started from its entries in the old shared file.
- Windows: checking whether a computer-use run survived a Deck restart queries its process handle; the Unix signal probe could terminate it on Windows.
- Codex model and effort menus refresh the ChatGPT account's list when opened, so models do not disappear behind a stale Codex cache.
- Slow pages on a node writing for others: while a node was offline or far behind, the writer parsed up to 200 journal entries for it every 2 seconds on the server's main loop before finding it needed a snapshot. Every request waited behind that (up to 12 seconds for the session list). It now checks first, and reads the journal off the main loop.
- Claude chats: on a busy machine the chat could go back to "your turn" before the reply showed, or stay on Working. Claude Code 2.1.318 can write the reply to its transcript seconds after the Stop hook runs. A turn now ends on the transcript's end-of-turn record (turn_duration), with or without the Stop hook, or 10 seconds after Stop if that record never comes.
- Claude chats: Claude Code 2.1.317's "Session paused" dialogs (a refused message: retry on the fallback model or edit the prompt; a model that needs usage credits: switch models or set up credits) showed as an Allow / Deny card whose buttons pressed the wrong keys. The card now shows the dialog's own text and options, read off Claude's screen, and presses the option picked; one it cannot read says to answer in the terminal. The live agent test asks Claude for Haiku, so an account without usage credits no longer stops it on that dialog.
- agy chats: a turn agy cut short (its `--print-timeout`, from agy 1.4.11's `finished_reason`) looked complete. Deck now notes "agy stopped early: print timeout" (or interrupted), keeps the partial reply, and hands back the waiting messages.
- Terminal: on a phone it could send tmux one column too many after the Board became the first view (the terminal opened while its font was still loading, and measured the fallback's cells); it now measures again once the font is in.

### Screen
- The desktop sits above the chat on a phone and a PC, with a divider to share the height, so you can message the agent while watching it work.
- Goal row under the desktop, for a host with a computer-use loop (`computer.json` `goal`): give the loop a goal, Pause it (the desktop is yours meanwhile), Resume or Stop it. View log shows each step and every model call with what it was sent; the row shows the run's cost. Screen settings (⚙) pick the loop's paid model, its effort, whether the fast model decides first, and steps per goal. Each goal starts one paid-model session with Deck's context and the files named in `computer.json` `context_files`.
- Message a session from under the screen: a picker beside the box chooses Desktop (type on it, as before), any running session, or a new Claude session, and the picked session's latest line shows above the box, so you can watch an agent work the desktop and talk to it in one view.

### Computer sessions
- **+** offers **Computer** on a host whose `computer.json` sets it up: a Claude session with that host's desktop as tools (screenshot, click, type, key, scroll, drag, and `run_goal`, which hands a whole task to the host's computer-use loop), through an MCP server (`deck/computer_mcp.py`). Opening its tab shows that host's screen above the chat. Moving the mouse to the top-left corner stops every action.

### Board
- A new first view, Board: one board for every session and host, of square cards that stay where you drag them. Agents post cards to it (`POST /api/board`, types note, link, list, status and alert; a `key` keeps one card per run current). You add notes, links and lists with +, pinch a card to resize it, pinch the board to zoom, tick list items, and drop a card on the trash can to remove it (restorable for 30 days).

### Skills
- One skills folder for every agent: Deck links each skill in `DECK_SKILLS` (default `~/.config/deck/skills`) into the skills folders of Claude Code, Codex, Pi, OpenCode and agy, at server start and before each agent session. `python -m deck.skills` runs it by hand.

### Site
- Settings no longer reset after an update: settings are saved whole (the sync once copied a half-written, empty file to every node), an empty copy never replaces a node's settings, and a node that lost the node order takes it from the serving node instead of serving its own stale copy (which also turned off bypass permissions for new chats there).
- A node whose journal had a line cut short (two writes at once) stopped handing the site back and kept serving its own stale settings: the journal now takes one write at a time and skips a broken line.
- A node that served while the higher one was away now takes the serving node's copy whole when it follows again, instead of keeping its own stale settings.

### Chat
- Edit on a waiting message and ↩ Back to this open the keyboard on a phone (the box had kept it shut). Pi chats get Edit for messages typed while Pi works (its `clear_queue`). Each agent's waiting messages show only the buttons that work for it.
- A new agy chat starts at once: it no longer waits about 30 seconds on the machine-notes sync when a host is offline (the sync now runs in the background).

### Bug button
- A bug icon at the top right of the header: type a report and a new Claude session (Opus, medium effort) fixes Deck in its own checkout, then pushes and deploys to every host (`POST /api/bug`).

### Looks
- UI size: the Layouts menu (top right on a PC) zooms the whole page from 75% to 150%, with Text size beside it. The terminal stays sharp (drawn at a bigger font, not stretched).
- Chat text spreads as wide as the chat in every look: Pad, Rack, Blueprint, Zine and Plain no longer cap a line at about 70 characters.
- Settings → Appearance → Look: five complete looks, each its own layout as well as its own style, each with Light and Dark. **Pad**: the console, with the sessions as a grid of lit keys (where Deck began), recessed displays, keycaps, a dot-matrix readout, a chat that reads as a log. **Rack**: a channel strip, the sessions across the top with LEDs and running meters, the scripts as patch buttons. **Blueprint**: a drafting sheet on grid paper, the tab column a parts list, the status line a title block, messages as revisions. **Zine**: cut and pasted, hard rules and hard shadows, block type, the host's colour as a marker pen. **Plain**: one surface ruled into columns, the system's type, a chat as a transcript. The page loads the saved look before its first paint and swaps looks in place; the browser's theme colour follows the page. Shared by the whole Deck, like the theme (`look`).
- The stylesheet is one structural sheet (`style.css`) with every colour, font, radius and shadow a token, plus one sheet per look (`deck/static/looks/`); the light theme is a token set, not a block of overrides. Fonts load per look.
- The key row and the message box sit under the screen column only (the terminal or chat), not across the tab column and the shelf.
- One more look. **Message**: a text thread (a conversation list with avatars, bubbles with tails, "Delivered" and the time, a pill to type in, sheets with grouped rows).
- Theme, look and every other setting apply the moment they're changed, then save; before, the page waited for the host's answer (a tunnel away, seconds) and re-measured every chat reply for a theme change. A page set to System no longer flashes dark before the script runs on a light OS.
- The agent's thinking is set near the chat's own size in every look (0.95 of it); before, most looks set it at 12px. Tool calls stay small.
- No colour bars on one side of a thing anywhere: your messages and the agent's questions are filled panels, the open tab is filled or outlined, a lit key is outlined in its colour, folders' tabs step in beside a hairline.

### Fixes
- Deck opens faster: the page, its script and style and the API (Application Programming Interface) lists go gzip-compressed (about 900 KB down to under 200 KB per open), and the shelf list cuts every long saved item (not only documents) to a preview, fetching the rest when a card opens.
- A startup error on every page load (`hostList` read before it existed) is gone; the session trash loads once the host list is known.
- A host without `tmux` (or with a PATH entry the service can't read) answers `/api/sessions` with no sessions instead of a 500.
- The Guide opens at its top, not scrolled to its only button.
- Toasts stack instead of covering each other.
- The tab column's and shelf's collapse buttons, the Send button and the message box's collapse toggle are drawn icons, not glyphs that sat off-centre in some fonts.
- Keyboard focus shows as a ring in the accent everywhere.
- The retired Pad view, its toggle and the hidden "Open on" setting are gone from the page.
- `tests/test_server_site.py` no longer races the site loop (the fixture keeps it idle).

### Code (no change in behaviour)
- `deck/core.py` is split by concern: `config.py` (paths, environment, platform), `settings.py`, `agents.py` (agent command lines, the Deck context), `buttons.py`, `sessions.py` (tmux), `status.py` (pane analysis), `projects.py`, `screen.py`.
- `deck/server.py` keeps only the process (bind, restart, `main`); the API is the package `deck/api/`, one module per area, each with a `routes()` list, joined by `make_app()`. The request guards are `deck/api/access.py`.
- `deck/chat_bridge.py` is now the package `deck/bridge/` (the bridge, one adapter per agent, Claude's hooks); the script a pane runs stays where agents and hooks find it.
- The page script is in fourteen parts by concern (`deck/static/app/`, `01-core` to `14-start`), with everything that runs at load in `14-start.js`; the order is `api/pages.py APP_ORDER`. Dead code is gone (the ask sheet's unused "new session" mode, an unused `.splitline` rule, unread state).
- `ruff.toml` holds the Python lint settings; `bash tests/run.sh lint` runs ruff and a syntax check of the page script. `tests/test_server_api.py` checks that every route module registers and the parts are served in order.

### Shelf
- Download on a document gives the file itself (the PDF), from whichever host has it. Before, a linked document downloaded as its extracted text, and an uploaded one on another host failed.
- An agent on a follower can link a file again (`POST /api/shelf/link`). The follower forwarded the request to the writer, which looked for the path on its own disk and answered "path must be an existing file". The follower now reads the file and sends it along, and the item records the follower as the file's host.

### Screen
- `vnc.json` can name `vnc_on` and `vnc_off` commands, so any host (Linux too, not only Windows' scheduled tasks) starts its VNC server when a stream opens and stops it a minute after the last one closes.
- Stop shows OFF again; it stayed on LIVE after the stream closed.
- A host picker in the Screen bar: show any host's desktop, not just this one's (before, another host's showed only when this one had none). Remembered per browser. The bar fits a phone's width with the picker in it.

### Fixes (look and theme)
- A look or theme picked in Settings stays. The sync poll reloaded the host's settings before a follower had the save, putting the old look back; the page now keeps what it is saving until the host has it. On Windows a follower also dropped the settings write when the file was briefly open elsewhere; the file swap is now retried.
- Your own messages sit on the right and are set apart from the agent's in every look (Pad, Rack, Blueprint, Zine and Plain stretched them across like the agent's text).
- Plain's light theme is cream, not white.
- No light theme paints a surface pure white (Message did).

## 0.4.0 (2026-10-26)

### Multi-host
- One site on every node: every chat is in every node's copy. A follower sends its own chats to the writer (`POST /api/site/offer`); before, only the serving node's files were journaled, so a sleeping PC's chats were missing from the copies ("no copy of this here"). Linked PCs count as nodes while away, and a write made in the second before a hand-back is kept. None of it needs Tailscale.
- A node restarted after another went down still lists that node's chats, from the copy.
- The "X serves the site now; this is Y's copy" banner on a follower's page is gone; Settings → Deck → Site order says which node serves.
- `+` on another host with Choose agent each time off starts the default agent there without flashing the agent picker; the picker shows only when that agent isn't set up there.

### Phone app
- Settings → More → App in the app (which can't save downloads) shows a 10-minute link to the APK for the phone's browser (`POST /api/app/link`); the next app build hands such downloads to the browser itself.

### Phone app (needs a new app build)
- The host list moved into Settings → More → Hosts; the app opens the Deck straight away and Back leaves the app. The Deck's nodes are listed under its entry in the site order and can be opened one by one. The old Chats copies view is gone (the one-site copies replace it).

### Settings
- Done is a full-size button.

### Chat
- A message that is only `/` is dropped with a note instead of reaching the agent: typed into Claude Code's terminal it opened the command picker, and the Enter after it ran the first command listed.
- Phone chat: Working… and Stop in the top bar are easier to see: a small pulsing accent dot for Working…, Stop outlined in red; both fit beside two view tabs.
- Phone chat: `+` (attach files) moved from the key row's right end to the left of the message box.

### Screen
- The phone screen (virtual monitor) is attached only while streaming; **Phone** is now a per-device preference, and the host detaches an unwatched one after 3 minutes.
- With `deck/win/phonescreen-setup.ps1` (admin once), the Virtual Display Driver itself is enabled only while streaming, so Windows doesn't list a phantom monitor.

## 0.3.0 (2026-10-23)

### Docs
- README rewritten for app users; new [user guide](docs/user-guide.md), [optional features](docs/optional-features.md) page and [agent guide](AGENTS.md). Settings paths corrected across the docs and the in-app Guide.

### Multi-host
- One page for every host: tabs, Settings → Deck → Hosts and Build on another host all go through the `/peer` proxy (no hand-off to a host's own page).
- Paired devices sync between hosts: pair once, every host admits the device; removal on any host removes it everywhere.
- The Deck's name (Settings → Deck → Name, was Alias) syncs to every host. Each host has a name and LED colour (Settings → Deck → Hosts), set from any host.
- One session trash for the whole Deck: closed chats from every host, each marked with its host; Restore and Delete act on that host.
- Keys carry a "Run on" host, so a key synced from another host runs where its script lives.
- New session checks the selected host for installed agents.

### Agents and chats
- New session lists only the agents set up on the host. Settings → New sessions → Choose agent each time, off, makes `+` start the Default agent straight away; holding `+` (right-click on a PC) still opens the picker.
- OpenClaw agent type: a chat on its Gateway's shared `main` conversation (`deploy/agents/openclaw-bridge`), with question cards and inline images and files.
- agy (Google's Antigravity CLI): mode selection, native Effort levels, default effort, question cards, visible native commands, actionable headless permission denials, compaction into a fresh conversation with a handoff; the model variant survives restarts; Google's standard install directory is detected before PATH updates.
- `/goal` for Claude and Codex chats (Codex: set, pause, resume, clear via its app server); a Goal chip shows the goal in force. `/goal` no longer sticks on "Sending…".
- Messages sent while an agent is starting are kept; status saves are serialized (fixes a false send error during agy startup).
- Harness → Sampling (OpenCode): `temperature`, `top_p`, `top_k` for the plan and build agents through an OpenCode plugin; models that reject them are retried without them.
- `openrouter` setting: OpenRouter provider preferences, synced across hosts, applied to every OpenRouter request from OpenCode sessions.
- Chat Markdown: `[label](url)` links (http, https, mailto), `>` quotes, `~~strikethrough~~`, `<details><summary>` folds; other HTML stays text.
- Settings → Chat: Thinking expanded shows the agent's thinking unfolded.

### Projects, shelf and documents
- Project main pages: a shelf link made main (by an agent's pin or Main for … on its card) shows in a bar atop every session in that project (a session's git repo), on every host. Settings → Projects lists them.
- Machine notes (infra) open in the Review reader; Save or Ctrl+S commits and pushes to the other hosts.
- Web view (PC): a web page beside the chat; links clicked in Deck open there. Sites that refuse framing open in a browser window laid over the pane.
- Shelf: Open and Download on items; Copy on plain-http and iroh pages; folders as headings; a mark per item kind; a fixed slot for a pinned page's ↗; the Copy row at the top of an opened item.
- Brain: Select messages → Send to Brain, Lint wiki and Ingest newest, beside Resume (Settings → Brain data names the repo).

### Interface
- Phones: Working… and Stop in the top bar, a full-width status line, a slimmer key row, a growing one-line message box, Settings cards that fit a 360 px screen.
- Settings reordered into Appearance, Devices / PCs / Notes / Guide / App, Chat, New sessions, Deck and Projects; rare switches under Advanced. The default Agent picker is gone (+ asks each time).
- PC: saved layouts (Layouts button; numbered header buttons restore them); one 20 px chat gutter; a click on the tab column's empty space no longer shuts it.
- Tab column: a Scripts bar above the hosts, shown when enabled or when a script exists; tab folders rename again (right-click: Rename, Ungroup).
- Text on the host colour turns dark when the colour is light.

### Phone app (needs a new app build)
- The Deck is one entry; its hosts are tried in turn (most recently used first) when the chosen one is down. A switch turns this off.
- A 2 s host wait (was 4); CDN scripts and fonts load from cache on restart; "open another host" moved to Settings → Advanced.

### Internals and docs
- The page script is split by area (`deck/static/app/`), joined by the server into `/static/app.js`.
- Agent add-ons moved from `deploy/` to `deploy/agents/`.
- Releases are titled "Deck vX.Y.Z".
- Documentation rewritten as a technical reference (README, guide, install, security, development, architecture).

## 0.2.0 (2026-10-15)
- Each session keeps its own unsent message: switching tabs swaps the message box's draft (kept on the device).
- Releases: Linux `deck-iroh` (x86_64, aarch64), a signed Android app and `SHA256SUMS` on each version tag;
  `install.sh` downloads the tunnel instead of building it with Rust.
- Security: `SECURITY.md`; CDN libraries pinned to hashes (SRI); pages can't be framed; installer checks Python 3.11+;
  the app download needs a paired device; CI actions pinned to commits.
- Another host shows offline only after 3 failed checks in a row, so slow links (train Wi-Fi) stop flickering.
- Agents can list, read and message other sessions, and pin web pages to the shelf (Settings opt-ins).
- Session descriptions by Claude Haiku or OpenAI (Codex), a Settings toggle.
- Reader: tabs, PDFs with selectable text, Word files, a Markdown editor; Review view with a draggable divider.
- Tab column: per-host headers and +, tab folders, foldable scripts, idle rings; one Light theme.
- Chats kept on the device, so reloads and switching are quick; slash commands show as labels.
- Windows: the Terminal tab and shell keys take typed input (panes run the kit's own bash, not Git for Windows').
- Agents always start as a chat; their terminal mode is deprecated (the Chat view setting is hidden and ignored).
- agy (Google's Antigravity CLI) as an agent type: chats through its stream-json print mode (always a chat on Windows).
- Removed: computer use (work in progress).

## 0.1.0 (2026-10-09)
First tagged version.
