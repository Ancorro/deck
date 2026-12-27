# The backend

`deck/` is one Python server. Its folders are layers. A module may import from its own folder and from the ones below it
in this table, never from the ones above, and never in a circle. `tests/test_layers.py` checks this.

| Folder | What goes there |
|---|---|
| `api/` | Web routes only: read the request, call a feature, reply |
| `features/` | What Deck does for the user: sessions, plugins, shelf, Git, skills, logins, screen |
| `hosts/` | The other Deck hosts: the list, the links to them, the files they share |
| `agents/` | What each agent supports, how to find and launch it, the chats that are running |
| `bridge/` | The program behind each chat, with one adapter per agent. Same layer as `agents/` |
| `core/` | Configuration, file storage, settings, sign-in keys, prompts |

The files directly in `deck/` are programs that start on their own: `server.py`, `auth.py` (the `deck-pair` command),
`cli.py` (the `deck-key` command), `chat_bridge.py`, `deck_mcp.py`, `computer_mcp.py` and `subagent_context.py`. Installed
services, commands and open chats start them by path or name, so keep them where they are.

## When a lower layer needs something from above

- **A new setting.** `core/settings.py` loads and saves. The feature that owns a setting calls
  `settings.register(name=check)` in its own module, and `settings.after_save(name, hook)` when it must act on a change.
- **A shared file.** After writing a file that Deck hosts share, call `changes.saved(path)`. To act when another host's
  copy arrives, call `changes.on_synced(path, hook)`.
- **Anything else.** Pass a function in, as `chat_bridge.py` does for Git checkpoints.
