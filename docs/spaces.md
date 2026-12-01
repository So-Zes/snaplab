# Spaces

A **space** is a small app that a bot builds for you and keeps up to date: a savings tracker for a trip, a weekly family
planner, a renovation board, anything you want to keep using. You open it full screen from the **Spaces** tab, pin it to
**Home** or the **dashboard** as a card, and put that card on your phone's home screen as a widget
([widgets.md](widgets.md)).

You and the bots share the space's data: you change it in the app, a bot changes it with its tools ("I put 50 dollars
in", "move the sink to done"), and both see the change at once. A bot can also rewrite the app later; every version is
kept, so a bad update is one tap away from being undone.

## Using spaces

- **New space**: tell a bot what it should do (the Spaces tab's **New space**, or just ask in a chat), or start from a
  template (**tracker**, **planner**, **board**) and change it later.
- **Open**: tap a space. The app fills the screen under a small header: back, the space's bot (chat) and the menu.
- **Menu**: pin to Home, pin to the dashboard, add to the phone's home screen, chat with its bot, rename (name and
  emoji), versions (restore an earlier app or earlier data), delete. A deleted space is moved to
  `spaces/.deleted/` in the data folder, so it can still be recovered by hand.
- **Offline**: if the PC cannot be reached while a space is open, the app keeps working with its data; changes wait on
  the phone (in `localStorage`, this device only) and are sent in order when the PC is back. A change that can no
  longer apply (the space was deleted, or a whole replacement raced another one) is dropped with a notice.
- **A new version while open**: a band says the space was updated and offers **Reload**, so nothing you are typing is
  lost by surprise.

## For bots

Tools (every bot has them; no approval card, because a space runs sandboxed and every change can be undone):

| Tool | What it does |
|---|---|
| `list_spaces` | Every space with its id, version and data revision |
| `read_space` | One space's data, files (or names), versions and earlier data; `guide=true` explains how to write a space's app; `template=<name>` shows a template |
| `create_space` | Build one, usually from a template; `files`, `data`, `card`, `icon`, `color`, `pin` |
| `update_space` | Change the files or card (a new version), the data (`ops`, `data`, `patch`; the data before the change is kept), the name, icon, colour or pins; `restore_version`, `restore_data` |
| `delete_space` | Delete it (its folder is kept aside) |

Bots see their spaces in the SnapLab context of each turn, one line each (the newest 30; `list_spaces` has all). The
house rules say: build a space for a small app the user will keep using, and that a message starting with
`[Space "Name" (sp-...)]` came from that space's app (`space.ask`), usually when the user pressed something in it.

### The app API

A space is `index.html` plus any `.css`, `.js`, `.json`, `.svg`, `.txt`, `.md` or `.csv` files. Style sheets and
scripts it links by file name are put inline; other files are `data:` addresses or `space.file(name)`. Before the app's
own code runs, SnapLab puts `window.space` into the document:

```js
space.data, space.rev                 // the data object, kept current, and its revision
await space.update([                  // changes, applied on the phone at once and then saved on the PC
  { op: "append", path: "entries", value: { id: "e7", amount: 50 } },
  { op: "inc", path: "saved", value: 50 },
  { op: "merge", path: "cards", where: { id: "c2" }, value: { col: "done" } },
  { op: "remove", path: "cards", where: { id: "c3" } },
  { op: "set", path: "goal", value: 2000 },
]);
await space.set(obj); await space.patch(obj)   // replace the whole data; merge into it (null removes a key)
space.onChange((data, by) => render());        // after every change: this app, a bot, another phone
const reply = await space.ask("Any tip?");     // a message to the space's bot in its chat; resolves with the reply
space.theme, space.onTheme(fn), space.lang, space.toast(text), space.openChat(), space.online, space.onOnline(fn)
```

Changes from several phones and bots all apply, because `ops` run on the newest data on the PC. `space.set` sends the
revision it started from and is refused if the data changed since (the app gets the newest data back).

CSS variables follow SnapLab's light and dark theme: `--sl-bg --sl-surface --sl-surface-2 --sl-ink --sl-ink-2
--sl-muted --sl-line --sl-accent --sl-accent-soft --sl-good --sl-warn --sl-bad --sl-radius --sl-font`, and
`--sl-safe-bottom` (and top, left, right) for the phone's home indicator.

### The card

The card is the space's compact view on Home, the dashboard and phone widgets. It has the same shapes as dashboard
widgets (`stat`, `progress`, `list`, `note`, `table`, `bars`), and its strings can read the data, so the card stays
current whoever changes the data:

| Binding | Value |
|---|---|
| `{{goal}}`, `{{trip.name}}`, `{{entries.0.note}}` | the value at that path |
| `{{count:cards}}`, `{{count:cards\|col=done}}` | how many items (with that field value) |
| `{{sum:entries\|amount}}`, `{{min:...}}`, `{{max:...}}`, `{{avg:...}}` | over a list's field |
| `{{pct:sum:entries\|amount,goal}}` | A / B in percent (0–100) |

A string that is exactly one binding keeps its type (a number for `progress.value`). Lists, tables and bars can be
made from data:

```json
{"type": "list", "title": "{{title}}",
 "items": {"from": "events", "where": {"done": false}, "from_today": "date", "sort": "date,time", "limit": 5,
           "text": "{{title}}", "meta": "{{date}} {{time}}", "done": "done"}}
```

`rows: {"from": ..., "cells": ["{{a}}", "{{b}}"]}` for a table, `items: {"from": ..., "label": "{{name}}", "value":
"amount"}` for bars. The card is checked when it is set (a bot gets the reason when it does not fit) and filled again
every time it is shown.

## How a space is kept apart from SnapLab

```
  SnapLab's page (its own origin, cookie, API)              the space's document (an opaque origin)
 ┌──────────────────────────────────────────────┐          ┌─────────────────────────────────────────┐
 │ web/spaces.js                                │ message  │ window.space (spaces_assets/sdk.js)     │
 │  bridge: one space, its data, its bot ───────┼─────────►│ the app's own HTML, CSS, JS (inline)    │
 │  POST /api/spaces/<id>/data|card|ask   ◄─────┼──────────┤ https services only, no cookies, no     │
 │                                              │          │ storage, cannot reach SnapLab's page    │
 └──────────────────────────────────────────────┘          └─────────────────────────────────────────┘
        <iframe sandbox="allow-scripts allow-forms allow-modals allow-popups ...">  (never allow-same-origin)
        GET /spaces/<id>/frame  ->  Content-Security-Policy: sandbox ...; default-src 'none'; connect-src https:; ...
```

- The server sends the app as **one document** (`GET /spaces/<id>/frame`, paired device only) with a
  `Content-Security-Policy` that starts with `sandbox` (without `allow-same-origin`): the document gets an opaque origin
  even if it is opened on its own, and the iframe carries the same sandbox. Its origin is `null`, so it cannot read
  SnapLab's cookie or storage, cannot reach SnapLab's page, and SnapLab's API refuses its requests (they are
  cross-origin, carry no `X-SnapLab` header and no cookie).
- `default-src 'none'`, `form-action 'none'`, `frame-src 'none'`, `base-uri 'none'`; scripts, styles, images, fonts and
  connections may come from the space itself (inline) and from https addresses (`script-src 'unsafe-inline' https:`,
  `connect-src https:`, ...): an app can call a public API, load a chart library from a CDN or show a map. Plain
  http, other frames and form posts stay closed. `frame-ancestors 'self'`: only SnapLab may show it. The server also
  refuses it when the browser says it is not being loaded into a frame (`Sec-Fetch-Dest`).
- The only way out is `postMessage` to SnapLab's page. The bridge there (web/spaces.js) accepts messages only from that
  frame's window, only for that space, and only these requests: read or change this space's data, set its card, ask
  its bot, show a short notice, open the bot's chat. It never hands over anything else.
- `space.ask` posts a normal, visible message in the bot's chat, marked `[Space "Name" (sp-...)]`; the bot knows where
  it came from.
- Everything a space stores passes the exit guard like every other file (API key values are removed).
- Network: on by default since 2026-12-01 (the owner: "remove every needless restriction"; until then apps had no
  network unless config said so). `config.json` `"spaces": {"web": false}` turns it off again: then `connect-src
  'none'` and no outside scripts, fonts or images. Either way the app keeps its opaque origin, so SnapLab's cookie and
  API stay out of reach.

## Files

| Where | What |
|---|---|
| `snaplab/spaces.py` | Spaces on disk, data operations, card bindings, versions, the app document |
| `snaplab/space_tools.py` | The bots' tools (mixed into `tools.Toolbox`) and the guide (`read_space guide=true`) |
| `snaplab/spaces_http.py` | The HTTP routes (called from `server.py`) |
| `snaplab/spaces_assets/sdk.js` | `window.space`, put into every space's document |
| `snaplab/spaces_assets/templates/<name>/` | The templates: `template.json` (name, description, icon, colour, data per language, card) and the files |
| `web/spaces.js` | The Spaces screens, the bridge, pinned cards, the widget sheet |
| `<data>/spaces/<id>/` | `space.json`, `versions/<n>.json`, `data.json`, `data-history/<rev>.json` |

A new template is a folder with `template.json`, `index.html` and its files; it appears in the app at once and the
tools accept its folder name in `template`.
