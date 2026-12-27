# Custom interfaces

A custom interface changes how Deck looks and works without changing Deck's source. It survives Deck updates, reaches
every device and PC of this Deck, and the user can switch between several in **Settings → Appearance → Interface**.
**Default** is always there.

## Make or change one

Agents use the `custom_ui` tool:

| Action | What it does |
|---|---|
| `list` | Every saved interface, which one is in use, and the working folder |
| `open` + `id` | Puts a saved interface's files in `<working folder>/<id>/` so you can edit them |
| `save` + `id` (`name`, `description`) | Saves that folder. Pages showing it change at once |
| `use` + `id` | Shows it on every device. `default` goes back |
| `check` + `id` | Says whether pages loaded this version, with any error |

A new interface needs only a new folder with a file in it, then `save`. Pass `folder` to keep the files somewhere else.
To look at one without turning it on for the user, open `http://127.0.0.1:8787/?ui=<id>` (use this Deck's port). Add
`&pc=0` for the phone layout and `&pc=1` for the PC one; each lasts in that browser until you set the other.

If `save` says it was changed since you opened it, `open` it again: your own edits are kept in a `before-…` subfolder.

## Files

| File | Use |
|---|---|
| `style.css` | Loaded after Deck's own styles, so it wins at equal strength |
| `ui.js` | A script with one default function, for anything styles can't do |
| Others | `.json .svg .png .jpg .webp .gif .woff2`; in styles `url("name.png")`, in scripts `deck.file("name.png")` |

One of the first two is required. Everything together can be 1 MB. No subfolders, no imports of other scripts.

## Styles

Change these variables first: they recolour and resize all of Deck.

| Variables | What they set |
|---|---|
| `--bg`, `--frame`, `--frame-2`, `--frame-3` | Page, bars and sidebars |
| `--frame-text`, `--frame-text-2`, `--frame-text-3`, `--frame-line` | Text and lines on them |
| `--pane`, `--pane-2`, `--pane-3`, `--pane-text`, `--pane-text-2`, `--pane-text-3`, `--pane-line` | Chat and side panes |
| `--accent`, `--on-accent`, `--ok`, `--warn`, `--danger`, `--link` | Buttons, states, links |
| `--ui`, `--mono`, `--prose` | Fonts |
| `--r-xs`, `--r-s`, `--r-m`, `--r-l` | Corner sizes |

```css
:root:root { --accent: #2f9e6e; --r-m: 16px; }
:root:root[data-theme=light] { --bg: #eef5f0; --frame: #f4faf6; --pane: #ffffff; }
:root:root[data-theme=dark] { --bg: #0c1410; --frame: #101a15; --pane: #14201a; }
```

- `:root:root` beats Deck's own palettes. Set light and dark: the user can switch.
- `html.pc` is the PC layout, `html:not(.pc)` the phone one. Check both.
- Steady names to build on: `#app`, `.top` (header), `.tabbar`, `#padcol` (sidebar), `#chips` (chat list), `#term`
  (chat), `.cmsg.user`, `.cmsg.agent`, `#say` (message box), `#msg`, `#pagepane` (Board and other plugin pages), `#settings`. Others may change when
  Deck updates.
- The phone header is narrow: put wide things in `sidebar-top` or a tab when `deck.isPhone`.
- Keep `#hostbtn`, the button that opens Settings, visible and uncovered. Deck turns an interface off if it isn't.

## Scripts

```js
export default function (deck) {
  const { h } = deck;
  deck.add("header", h("button", { class: "ghost small", onclick: () => deck.newChat("Summarise my day") }, "Daily summary"));
  deck.command({ name: "standup", desc: "Write my standup", run: (args) => deck.send(`Write my standup. ${args}`) });
  deck.tab({ id: "busy", title: "Busy", render(el) {
    const draw = () => el.replaceChildren(...deck.sessions.filter((s) => s.state === "working")
      .map((s) => h("button", { onclick: () => deck.open(s.name) }, s.title || s.label)));
    draw();
    return deck.on("sessions", draw);
  } });
}
```

| Call | What it does |
|---|---|
| `h(tag, attributes, ...children)` | Makes an element; text is safe, `onclick` and the like take functions |
| `add(slot, element)` | Puts it in a slot: `header`, `sidebar-top`, `sidebar-bottom`, `chat-top`, `input-top`, `input-buttons` |
| `tab({ id, title, render(el) })` | Adds a tab beside Chat; `render` may return a function to run when it closes |
| `openTab(id)` | Opens it |
| `command({ name, desc, run(args) })` | Adds `/name` to the message box; Deck's own names are taken |
| `on(event, fn)` | `sessions` (the list changed), `chat` (another chat opened), `settings`; returns a function that stops it |
| `sessions`, `chat`, `settings`, `isPhone` | Copies of the chat list, the open chat's name, the settings, the layout |
| `open(name)`, `send(text)`, `write(text)`, `newChat(text, { agent, cwd, model })` | Open a chat, send to it, fill the message box, start one |
| `toast(text)`, `copyText(text)`, `openLink(url)` | Small helpers |
| `api(method, path, body)` | Deck's own web API, such as `api("GET", "/api/board")` |
| `load()`, `save(value)` | One value kept on this device |
| `file(name)` | Address of one of your files |
| `onRemove(fn)` | Runs when the interface is switched off or replaced |

Everything added through `deck` is removed for you. Undo the rest in `onRemove`: timers, listeners on `document`,
changes to Deck's own elements. Add elements to slots rather than into Deck's lists, which are redrawn often.

A session has `name`, `title`, `label`, `type` (the agent), `state` (`working`, `needs_you`, `your_turn`), `host`,
`folder`, `running`, `activity` (seconds).

## When one breaks

Deck switches to Default on that device, says why, and keeps the reason for `check`, when an interface fails to load,
freezes the page, or hides the Settings button. An error in one button or tab is shown and leaves the rest working. The
user can pick **Undo last change** beside the interface's name, or open Deck with `?ui=default`.

Scripts run with everything the Deck page can do, so only install ones you trust.
