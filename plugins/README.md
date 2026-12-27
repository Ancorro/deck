# Plugins that come with Deck

Each folder here is a plugin that runs inside Deck. The user turns it off or on in **Settings → Plugins**; what it saved
is kept while it is off. Plugins added by the user live in Deck's data folder instead and run as separate programs.

| File | Use |
|---|---|
| `plugin.json` | `displayName`, `version`, `description`, and `deck`: `api` (its name under `/api/`, so changes go to Deck's main copy) and `sync` (files in Deck's data folder to copy to every host) |
| `server.py` | `routes()`: its web routes. They answer only while the plugin is on |
| `agent.py` | `TOOLS`: `name: (function(client, arguments), input schema)`. Standard library only |
| `INSTRUCTIONS.md` | With `agent.py`: `## instructions` for agents, and `## tools` with one `name: description` line per tool |
| `page/page.js` | Its page, opened from the Plugins menu. The default function gets a `DeckPage` and returns a `PluginPage` (`deck/static/types.d.ts`) |
| `page/style.css` | Styles, required with `page.js`, loaded after Deck's own |

Only `plugin.json` is required. Agents get the tools of a plugin when their chat starts, so turning one on or off reaches
new chats.
