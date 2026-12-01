# Phone home-screen widgets

A space's card or a bot's dashboard card can sit on your phone's home screen as a widget. It shows the card, refreshes
on its own, and opens SnapLab when you tap it. Open a space's menu, or the phone button on a dashboard card, and choose
**Add to the phone's home screen**.

## What is and is not possible (checked December 2026)

**A web app cannot add home-screen widgets on iPhone or Android.** SnapLab is a web app (installed from the browser),
so a small widget app on the phone draws the widget from a link SnapLab gives it.

| | What works | Why |
|---|---|---|
| iPhone (iOS 26 and 27) | **Scriptable** (free, App Store) runs a script SnapLab writes for you; it draws small, medium, large and Lock Screen widgets in light and dark | Widgets are WidgetKit extensions of native apps. Safari 26 and 27 add nothing for home-screen web apps' widgets; only native apps (or a host app such as Scriptable) can have them |
| iPhone, no code | AnyMetrics or Widgeto ("API Widgets") can show a value from the same JSON link | Third-party apps; not tested with SnapLab |
| Android | **KWGT** (Kustom Widget Maker) reads the link with its `$wg()$` formula; HTTP Shortcuts or Tasker can too | Chrome on Android has no PWA widgets. The manifest `widgets` member works only in Edge on the Windows 11 Widgets Board |
| Windows 11 | Not offered yet | Edge PWA widgets (Adaptive Cards) would be possible here; SnapLab's PC is usually the server itself |

Other limits that do not depend on SnapLab:

- **Refresh**: the phone decides. iOS gives a widget that is looked at often roughly 40 to 70 refreshes a day (every
  20 to 35 minutes on average); KWGT refreshes as often as its Network refresh setting (for example every 15
  minutes) and battery savers allow.
- **Tailscale**: the link works only inside your tailnet, so the phone must be connected to Tailscale. On iPhone the
  Tailscale app keeps the tunnel up with VPN On Demand (keep its default rules). On Android turn on Always-on VPN for
  Tailscale and remove battery limits for Tailscale and KWGT. When the phone is not connected, the Scriptable widget
  shows the last card it read with a "Not connected" line.
- **Tapping the widget on iPhone** opens SnapLab in **Safari**, not in the home-screen app: iOS cannot open a
  home-screen web app from a link, and Safari keeps its own sign-in. If Safari asks to pair, pair it once from
  Settings › Phone access on the PC. On Android, a tap opens the installed SnapLab app when it was installed from
  Chrome (Install app), because the installed app handles links to its own address.

## How it works

```
 phone home screen                         tailnet (HTTPS, tailscale serve)            SnapLab on the PC
 ┌─────────────────────┐   GET /widget/<token>.json   ┌──────────────────────────┐   ┌─────────────────────────┐
 │ Scriptable / KWGT   │ ────────────────────────────►│ owner check (Tailscale   │──►│ widgets.py: token ->    │
 │ draws the card      │ ◄────────────────────────────│ identity header)          │   │ one card, read only     │
 │ tap -> /#/space/<id>│   {title, card, flat, ...}   └──────────────────────────┘   └─────────────────────────┘
 └─────────────────────┘
```

- **A link per widget**: `https://<pc>.<tailnet>.ts.net[:port]/widget/<token>.json`. The token is random (32 bytes);
  SnapLab keeps only its SHA-256 (`<data>/widgets.json`) and shows the link once, when it is made. Make a new link any
  time; the old one keeps working until you revoke it.
- **Read only, one card**: the link returns that one card and nothing else. It cannot change anything, and a revoked
  link (or a deleted space or card) answers 404 at once.
- **No cookie, still the owner**: a widget app has no pairing cookie, so the token takes the cookie's place. The
  Tailscale owner check still applies, exactly as for the app: a request from another tailnet user, or from outside
  the tailnet, is refused. The token is kept out of SnapLab's log.
- **Not cached**: answers carry `Cache-Control: no-store` (KWGT keeps answers that allow caching).
- **Revoke**: in the widget sheet of that card, or **Spaces › Phone widgets** for every link.

The answer:

```json
{"v": 1, "kind": "space", "title": "Okinawa trip", "icon": "💰", "color": "#12A37F", "updated": "2026-12-01T09:00:00+09:00",
 "open_url": "https://pc.example.ts.net:8445/#/space/sp-1a2b3c4d",
 "card": {"type": "progress", "title": "Okinawa trip", "value": 42, "note": "$420 / $1000"},
 "flat": {"title": "Okinawa trip", "value": "42%", "note": "$420 / $1000", "percent": 42, "lines": "", "updated_hm": "09:00"}}
```

`card` is the full card (the dashboard widget shapes); `flat` is the same card as plain strings for apps that put one
value in one text box.

## iPhone: Scriptable

1. Install **Scriptable** (free) from the App Store and open it once.
2. In SnapLab, choose **Add to the phone's home screen** › **iPhone** › **Make a widget link**, then **Copy the script**.
3. In Scriptable tap **+**, paste, and name the script **SnapLab**.
4. On the home screen: touch and hold › **Edit** › **Add Widget** › **Scriptable**, pick a size.
5. Touch and hold the widget › **Edit Widget** › Script: **SnapLab**.

One script serves every widget: for another card, make its link and paste it into the widget's **Parameter** field.
The script draws each card type for small, medium and large widgets and the Lock Screen (rectangular, inline,
circular), uses dynamic colours for light and dark, keeps the last answer for when the phone is offline, sets the tap
target to the space, and asks iOS for a refresh after 15 minutes. The script is `snaplab/spaces_assets/scriptable.js`.

## Android: KWGT

1. Install **KWGT** from Google Play.
2. In SnapLab: **Add to the phone's home screen** › **Android** › **Make a widget link**.
3. Touch and hold the home screen › Widgets › KWGT, place a widget and tap it.
4. Add Text items with the formulas SnapLab shows, for example
   `$wg("https://pc.example.ts.net:8445/widget/<token>.json", json, ".flat.value")$` (also `.flat.title`, `.flat.note`,
   `.flat.lines`, or any path in `card`).
5. Touch › Open link: the address SnapLab shows (`…/#/space/<id>`).
6. KWGT settings › Network refresh (for example 15 minutes). Android settings: Always-on VPN for Tailscale; no battery
   limits for Tailscale and KWGT.

Any app that reads JSON from a web address can use the same link (HTTP Shortcuts with a repeating shortcut and a
variable widget, Tasker's Widget v2).

## Not tested on real phones

The endpoint, the script and the steps are tested on the PC (unit tests, a Scriptable stand-in in Node, and Chrome).
Before release, check on a real iPhone (Scriptable sizes, Lock Screen, refresh while on Tailscale, the Safari tap) and
a real Android phone (KWGT formulas, the deep link opening the installed app, including the `#/space/…` part).

## Sources

- WebKit, Safari 26 (home-screen sites open as web apps; no widgets): https://webkit.org/blog/16993/news-from-wwdc25-web-technology-coming-this-fall-in-safari-26-beta/
- WebKit, Safari 27: https://webkit.org/blog/17967/news-from-wwdc26-webkit-in-safari-27-beta/
- PWA features on iOS (no link capturing, storage not shared with Safari): https://firt.dev/notes/pwa-ios/ and https://bugs.webkit.org/show_bug.cgi?id=181849
- Scriptable: https://apps.apple.com/us/app/scriptable/id1405459188, https://scriptable.app/docs/reference/listwidget/,
  https://scriptable.app/docs/reference/config/, https://scriptable.app/docs/reference/device/ (dark mode is not
  readable in widgets; use `Color.dynamic`), https://scriptable.app/docs/reference/urlscheme/
- WidgetKit refresh budget: https://developer.apple.com/documentation/widgetkit/keeping-a-widget-up-to-date
- AnyMetrics: https://apps.apple.com/app/id1609900961; Widgeto: https://apps.apple.com/app/id6756238482
- Tailscale on iOS (VPN On Demand): https://tailscale.com/docs/features/client/ios-vpn-on-demand
- PWA widgets (Edge on Windows 11 only): https://learn.microsoft.com/en-us/microsoft-edge/progressive-web-apps/how-to/widgets;
  W3C discussion, November 2025: https://www.w3.org/2025/11/13-pwa-widgets-minutes.html
- WebAPKs open links in their scope: https://web.dev/articles/webapks
- KWGT `wg()`: https://docs.kustom.rocks/docs/reference/functions/wg/; refresh: https://docs.kustom.rocks/docs/common_issues/widget_not_udpating/
- HTTP Shortcuts: https://raw.githubusercontent.com/Waboodoo/HTTP-Shortcuts/develop/CHANGELOG.md; Tasker Widget v2: https://tasker.joaoapps.com/userguide/en/widgetv2_custom.html
- Tailscale on Android (Always-on VPN): https://tailscale.com/kb/1386/mdm-google-workspace
