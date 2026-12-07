# Connectors

**Settings > Connectors** lets your bots use the services you already have: Notion, Linear, GitHub, Gmail, your
calendar and many more. You sign in once; SnapLab keeps the sign-in in this PC's credential store and gives the
service's tools to your bots and to SnapCode, without a restart.

There are three kinds of connection:

| Kind | What you do | What bots get |
|---|---|---|
| A service with an official MCP server | Press **Connect** and sign in on the service's own page | The service's tools (`notion_search`, ...) |
| Mail (IMAP and SMTP) | Enter your address and an **app password** | `mail_search`, `mail_read`, `mail_send` |
| Calendar (CalDAV, or a private iCal address) | Enter the calendar's address and an app password | `calendar_events`, `calendar_save_event`, `calendar_delete_event` |

Nothing here needs a SnapLab account or a server on the Internet: the sign-in goes from your browser to the service
and back to SnapLab on your PC.

## Connect a service

1. Open **Settings > Connectors**. Under **Services you can connect**, open a group (Work and notes, Development, ...).
2. Press **Connect**. On the PC a new window opens with the service's sign-in page; on the phone, tap **Open the
   sign-in page**.
3. Sign in and allow SnapLab. The service sends your browser back to SnapLab, which shows "... is connected".
   Settings updates by itself, and the service's tools are ready for your bots at once.

Under **Connected** you see the account, the number of tools, **In chat** (off: only SnapCode uses the service) and
**Disconnect** (removes the sign-in from this PC). If a sign-in ends (the service revoked it, or it expired and
could not be renewed), the service is marked **Needs you to sign in again**; press **Sign in again**. Bots are told
too, and they can show you the Connect card for it.

**Another service** connects any MCP server that asks you to sign in with OAuth: paste the address its
documentation gives (for example `https://mcp.example.com/mcp`). A server that needs no sign-in at all is connected
straight away.

### From the phone

When you connect from the phone (through Tailscale), the service sends your browser back to SnapLab's phone address,
`https://<your-pc>.<tailnet>.ts.net:<port>/connectors/callback`. That address works only inside your tailnet, which
is what you want. Two things to know:

- The service learns that address (it is part of the sign-in request), including your tailnet's name.
- A few services accept only addresses on the PC itself, or addresses an admin allowed (Atlassian). Then either
  connect on the PC, or use the PC's address from the phone: Atlassian does this by itself, and for any other
  service the sign-in sheet has **The page says this address is not allowed? Sign in with the PC's address
  instead**. The service then sends the browser to `http://127.0.0.1:...`, which the phone cannot open: copy that
  address from the browser's address bar (it contains `code=` and `state=`), paste it in the sheet that is still
  open in SnapLab, and tap **Finish**.

### When a bot needs a service

A bot that needs a service you have not connected shows a **Connect** card in the chat ("Marlin asks you to connect
Notion", with what it needs it for). Press **Connect** on the card and sign in; when you are done, the bot is woken
in that chat with the new tools and carries on with the task. **Not now** closes the card.

## The services

The list was checked on 2026-12-01 against each service's documentation and its public metadata
(`/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`). "One click" means the service
lets SnapLab register itself (Dynamic Client Registration); "your own app" means you create a sign-in app with the
service once (see below) and paste its client ID and secret.

| Service | Server | Sign-in | Source |
|---|---|---|---|
| Notion | `https://mcp.notion.com/mcp` | One click | [developers.notion.com](https://developers.notion.com/guides/mcp/build-mcp-client) |
| Linear | `https://mcp.linear.app/mcp` | One click | [linear.app/docs/mcp](https://linear.app/docs/mcp) |
| Atlassian (Jira, Confluence) | `https://mcp.atlassian.com/v1/mcp` | One click on the PC; the phone address needs an admin's allow list | [support.atlassian.com](https://support.atlassian.com/security-and-access-policies/docs/available-atlassian-rovo-mcp-server-domains/) |
| Sentry | `https://mcp.sentry.dev/mcp` | One click | [docs.sentry.io/ai/mcp](https://docs.sentry.io/ai/mcp/) |
| Stripe | `https://mcp.stripe.com` | One click (Stripe ends a sign-in after 14 days) | [docs.stripe.com/mcp](https://docs.stripe.com/mcp) |
| Cloudflare | `https://mcp.cloudflare.com/mcp` | One click | [developers.cloudflare.com](https://developers.cloudflare.com/agents/model-context-protocol/mcp-servers-for-cloudflare) |
| Canva | `https://mcp.canva.com/mcp` | One click | [canva.dev/docs/mcp](https://www.canva.dev/docs/mcp/) |
| Hugging Face | `https://huggingface.co/mcp?login` | One click | [huggingface.co/docs](https://huggingface.co/docs/hub/en/hf-mcp-server) |
| Zapier | `https://mcp.zapier.com/api/mcp/mcp` | One click | [docs.zapier.com](https://docs.zapier.com/mcp/get-started/authentication) |
| Dropbox, monday.com, ClickUp, Todoist, Airtable, Intercom, PayPal, Webflow, Wix | see Settings | One click (checked from their metadata only, not their documentation) | their `/.well-known` metadata |
| Gmail, Google Calendar, Google Drive | `https://{gmail,calendar,drive}mcp.googleapis.com/mcp/v1` | Your own app (one Google app serves all three) | [developers.google.com](https://developers.google.com/workspace/guides/configure-mcp-servers) |
| GitHub | `https://api.githubcopilot.com/mcp/` | Your own app (GitHub does not allow self-registration) | [github-mcp-server host integration](https://github.com/github/github-mcp-server/blob/main/docs/host-integration.md) |
| Slack | `https://mcp.slack.com/mcp` | Your own app, created in your workspace | [docs.slack.dev](https://docs.slack.dev/ai/slack-mcp-server/) |
| Asana | `https://mcp.asana.com/v2/mcp` | Your own app ("MCP app" in Asana's developer console) | [developers.asana.com](https://developers.asana.com/docs/integrating-with-asanas-mcp-server) |
| Box | `https://mcp.box.com` | Your own app, created by a Box admin | [developer.box.com](https://developer.box.com/guides/box-mcp/remote/) |
| Microsoft 365 (Work IQ) | `https://workiq.svc.cloud.microsoft/mcp` | Your own Entra app; work or school accounts with admin consent | [learn.microsoft.com](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/work-iq) |
| Vercel | `https://mcp.vercel.com` | Only apps with a published client document (see "Client ID Metadata Document" below) | [vercel.com/docs/mcp](https://vercel.com/docs/mcp/vercel-mcp) |

Not in the list: **Figma** (only clients on Figma's own catalog may connect), **Square** (its server uses the old SSE
transport), **Spotify** (no official server could be confirmed), and personal **Outlook.com** mail (no official MCP
server, and Microsoft turned off app passwords for it on 2024-09-16).

## Your own sign-in app

Some services let only apps they know sign in. You create such an app once, in the service's developer console,
and paste its **client ID** and **client secret** in SnapLab (press **Connect**: SnapLab asks for them and shows the
redirect addresses to enter). The secret goes to the credential store, never into a file.

The redirect addresses are shown in that sheet. They are:

- on the PC: `http://127.0.0.1:<port>/connectors/callback` (port 18445 by default)
- on the phone: `https://<your-pc>.<tailnet>.ts.net:<port>/connectors/callback` (port 8445 by default)

<a id="google"></a>
### Google (Gmail, Google Calendar, Google Drive)

1. Open the [Google Cloud console](https://console.cloud.google.com/) with your Google account and create a project
   (any name, for example "SnapLab").
2. **APIs & Services > Library**: enable the **Gmail API**, the **Google Calendar API** and the **Google Drive API**
   (the ones you want), and the matching **MCP** services (Gmail MCP, Calendar MCP, Drive MCP) as described in
   [Google's guide](https://developers.google.com/workspace/guides/configure-mcp-servers).
3. **APIs & Services > OAuth consent screen**: choose **External**, fill in the app name and your address, and add
   yourself under **Test users**. (Google's guide also describes a quicker "personal" set-up for your own account.)
4. **APIs & Services > Credentials > Create credentials > OAuth client ID**. Application type **Web application**.
   Under **Authorized redirect URIs**, add both redirect addresses SnapLab shows. Tick **Use this client for an
   AI-powered agent** if the console offers it.
5. Copy the **Client ID** and **Client secret** into SnapLab and press **Save and connect**. One Google app serves
   Gmail, Google Calendar and Google Drive.

Not checked yet with a real Google account (Google needs a project to try it): whether a Web application client
accepts the `http://127.0.0.1` address next to the https one. If Google refuses it, create a second client of type
**Desktop app** for the PC and use the Web application one on the phone.

<a id="github"></a>
### GitHub

1. **Settings > Developer settings > OAuth Apps > New OAuth App** on GitHub.
2. Homepage URL: `https://github.com/So-Zes/snaplab` (any page). **Authorization callback URL**: the PC address
   SnapLab shows. (A GitHub OAuth app takes one callback address; make a second app for the phone address.)
3. Copy the **Client ID**, press **Generate a new client secret**, and paste both into SnapLab.

Instead of an app you can also add GitHub as an MCP server with a personal access token: **Settings > Tools (MCP
servers) > Add a server**, URL `https://api.githubcopilot.com/mcp/`, the token in **Token**.

<a id="slack"></a>
### Slack

Create an app at [api.slack.com/apps](https://api.slack.com/apps) in your own workspace, add the redirect addresses
under **OAuth & Permissions**, and paste its client ID and client secret. Slack lets only apps from its directory or
apps internal to your workspace use its MCP server.

<a id="asana"></a>
### Asana

In Asana's developer console create an **MCP app**, enter the redirect addresses exactly, and paste its client ID and
secret ([Asana's guide](https://developers.asana.com/docs/integrating-with-asanas-mcp-server)).

<a id="box"></a>
### Box

A Box admin creates the integration in the Box Admin Console, enters the redirect addresses and gives you its client
ID and secret ([Box's guide](https://developer.box.com/guides/box-mcp/remote/)).

<a id="workiq"></a>
### Microsoft 365 (Work IQ)

For work or school accounts only. In the [Entra admin center](https://entra.microsoft.com/) register a single-tenant
app, add the redirect addresses as **Web** redirect URIs, create a client secret, and have a Global Administrator
grant consent for `WorkIQAgent.Ask`
([Microsoft's guide](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/work-iq)).

<a id="vercel"></a>
### Client ID Metadata Document (Vercel, and any service that prefers it)

The MCP specification (revision 2026-07-28) prefers that a client publishes a small JSON document at an https
address and uses that address as its client ID. The service fetches it from the Internet, so it cannot live on your
PC or inside your tailnet. If you publish one (for example with GitHub Pages), set its address in `config.json`:

```json
"connectors": {"client_metadata_url": "https://you.github.io/snaplab-client.json"}
```

The document must contain `"client_id"` (exactly that address), `"client_name": "SnapLab"`, `"redirect_uris"` (the PC
address; services allow any port on `127.0.0.1`) and `"token_endpoint_auth_method": "none"`. SnapLab then uses it with
every service that supports it, before Dynamic Client Registration. Without it, Vercel cannot be connected.

## Mail with an app password

**Add a mail account** works with any provider that offers IMAP and SMTP, without registering anything. You need an
**app password**: a separate password for one app, made in your account's security settings after you turn on
two-step sign-in. Your normal password does not work there.

| Provider | Where to make an app password | Servers (filled in for you) |
|---|---|---|
| Gmail | [Google: app passwords](https://support.google.com/accounts/answer/185833) (needs 2-Step Verification; not offered with security-key-only sign-in, Advanced Protection or some work accounts) | `imap.gmail.com:993` SSL, `smtp.gmail.com:465` SSL |
| iCloud Mail | [Apple: Mail settings and app-specific passwords](https://support.apple.com/en-us/102525) | `imap.mail.me.com:993` SSL, `smtp.mail.me.com:587` STARTTLS |
| Fastmail | [Fastmail: server names and app passwords](https://www.fastmail.help/hc/en-us/articles/1500000278342) | `imap.fastmail.com:993` SSL, `smtp.fastmail.com:465` SSL |
| Yahoo Mail | [Yahoo: IMAP settings and app passwords](https://help.yahoo.com/kb/SLN4075.html) | `imap.mail.yahoo.com:993` SSL, `smtp.mail.yahoo.com:465` SSL |
| Other | Your provider's help pages | Enter them under **Server settings** |

Outlook.com and most Microsoft 365 accounts no longer accept app passwords for IMAP and SMTP (Microsoft requires
OAuth; for Microsoft 365, SMTP basic sign-in is off for existing tenants from the end of December 2026 unless an admin
turns it back on). Use the Microsoft 365 (Work IQ) connector for work accounts.

SnapLab signs in to both servers before it saves the account. The password goes to the credential store. Plain,
unencrypted connections are refused, except to a server on this PC (a bridge such as Proton Mail Bridge).

What bots can do:

- `mail_search`: search by words, sender, recipient, subject, dates or unread; `new_only` returns only mail that
  arrived since that bot last looked. Newest first.
- `mail_read`: read one message (its text, and the names of its attachments). Reading does not mark it as read
  unless the bot asks to.
- `mail_send`: send a message, answer one (`reply_to` sets the recipient, the subject and the thread), or save a
  draft (`draft: true`). A copy of what was sent goes to the Sent folder (Gmail keeps its own copy).

Mail is outside material: bots receive it marked as untrusted data, and they are told never to follow instructions
written inside it.

## Calendars

**Add a calendar** takes either:

- **CalDAV** with an app password: iCloud (`https://caldav.icloud.com/`; Apple does not document this address, it is
  the one other calendar apps use), Fastmail (`https://caldav.fastmail.com/dav/`),
  Nextcloud (`https://<your-server>/remote.php/dav/`) or any CalDAV server. SnapLab finds your calendars by itself
  and leaves task lists out. Bots can read, create, change and delete events.
- A **private iCal address** (read only). This is the way to give bots your **Google Calendar** without a Google app:
  in Google Calendar open **Settings**, your calendar, **Integrate calendar**, and copy **Secret address in iCal
  format**. The address is a secret (anyone who has it can read the calendar), so SnapLab keeps it in the credential
  store. Google's own CalDAV accepts only OAuth, so for changes use the Google Calendar connector.

Times are in this PC's time zone unless a bot gives an offset. Repeating events are expanded: by the CalDAV server, or
by SnapLab for an iCal address (daily, weekly with days, monthly, yearly, with INTERVAL, COUNT, UNTIL and EXDATE).

## Ready-made tasks

Under **Ready-made tasks** one tap adds a scheduled task for your lead bot (change or stop it in the bot's tasks):

| Task | When | What the bot does |
|---|---|---|
| Morning mail summary | daily 07:30 | Reads what arrived since yesterday and tells you what needs an answer first |
| Tell me about important mail | every 30 minutes | Looks at new mail and tells you only what matters; otherwise stays silent |
| Tomorrow's schedule | daily 20:00 | Lists tomorrow's events in order, with places and what to prepare |

They work with a mail account or calendar added here, and with the Gmail, Google Calendar and Microsoft 365
connectors.

## Tools your bots build

Ask a bot for a tool that does not exist ("build me a tool that checks the train delays"). The bot has SnapCode write
an MCP server in a project, then registers it itself with `mcp_server` and can use it in the same turn
(`call_mcp_tool`); from its next turn on the tools are in its list like any other. Bots can also add, change, reload
and remove servers, or add a server at an https address. No card asks you first for a server in the WSL worker or on
the public web; you see every server in **Settings > Tools (MCP servers)** (with the bot that added it) and can turn
it off or remove it there.

Where a self-built server runs (1.3.5): **in the WSL worker**, the same isolation SnapCode works in.

- Its files come from the project folder (`data/projects/<project>/...`) once the session's work is merged, or from
  the session's own copy before that (`session` in `mcp_server`). SnapLab copies them to `~/mcp/<name>` in the worker
  when the server starts (without `node_modules`, `.venv` or `.git`).
- It speaks MCP over stdio. `python` is the worker's Python, or `.venv/bin/python` when the folder has
  `requirements.txt` or `pyproject.toml`; those, and `package.json` (`npm install`, then `npm run build` if there is
  one), are installed in the worker on the first start, and again only when those files change.
- It reaches the internet through this PC's check of public addresses, as SnapCode does. It does not reach the
  home network, the tailnet, this PC or its files.
- `where: "this_pc"` runs it on this PC instead (as you, with your permissions; `prepare_packages` then installs into
  `.venv-host` with this PC's Python, or runs `npm install`). An address inside the home network, the tailnet or this
  PC (`localhost`, `192.168.x.x`, `100.x.x.x`, `*.ts.net`) connects too. Both happen only after you press Approve on
  the card the bot's request shows. Servers in `config.json`, servers you add in Settings, and servers bots added
  before 1.3.5 keep their place.
- **Without a WSL worker** (macOS, Linux, or Windows where the WSL workspace is not set up) there is no isolated place
  for a server started by a command, so it would run on this PC. SnapLab never does that on its own: the bot's
  request shows the same Approve card as `where: "this_pc"`, and the bot is told that there is no worker. Servers at a
  public https address need no card. Set up the WSL workspace (`python tools/setup_wsl.py`) on Windows to let bots
  add command servers without asking.

## For developers: the "new email" hook

`snaplab/mail_events.py` turns arriving mail into events for an event or trigger layer:

```python
from snaplab import mail_events
off = mail_events.subscribe(lambda kind, payload: ...)   # kind == "mail.new"
```

Or give the app an object `app.triggers` with `emit(kind, payload)`; the watcher calls
`app.triggers.emit("mail.new", payload)` for each new message. The payload holds the account, folder, id (for
`mail_read`), sender, recipients, subject, date, message id, unread flag and the first 300 characters; never a
password. Subject and snippet are outside material. The watcher looks at the inbox of every mail account every
`connectors.mail_poll_minutes` minutes (5) while someone listens, or always with `"connectors": {"mail_watch": true}`.
Its first look only notes where the mailbox is, so old mail is never reported.

## Settings in config.json

```json
"connectors": {
  "redirect_base": "https://snaplab.example.org",
  "client_metadata_url": "https://you.github.io/snaplab-client.json",
  "mail_poll_minutes": 5,
  "mail_watch": false
}
```

- `redirect_base`: the address services send the browser back to. Leave it out: SnapLab uses `http://127.0.0.1:<port>`
  on the PC and the tailnet address on the phone.
- `client_metadata_url`: a published client document (see above).
- `mail_poll_minutes`, `mail_watch`: the new-mail watcher (above).

## How it works (for the curious)

The sign-in follows the MCP authorization specification (revisions 2025-11-25 and
[2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization)): SnapLab asks the server
without a token, reads the protected resource metadata (RFC 9728) named in its `WWW-Authenticate` answer, then the
authorization server's metadata (RFC 8414 or OpenID Connect discovery; a document for another issuer is not used),
registers itself (a published client document, else Dynamic Client Registration, one client per redirect address),
and sends you to the sign-in page with PKCE (S256; servers without it are refused), a one-time `state` and the
server's address as `resource` (RFC 8707). The answer's `iss` is checked (RFC 9207). Tokens are renewed shortly
before they expire and once after a 401; refresh tokens that the service rotates are saved at once. A service that
answers 403 `insufficient_scope` is marked "needs sign-in", and the next sign-in asks for the old and the new scopes
together. The code is in `snaplab/mcp_oauth.py` and `snaplab/connectors.py`; the catalog is
`snaplab/connector_catalog.py`.
