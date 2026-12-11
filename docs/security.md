# SnapLab security and privacy

## Reaching the app

- The server binds to 127.0.0.1 only (enforced in code). `tailscale serve` publishes it inside the tailnet
  over HTTPS. Funnel requests are refused.
- Gate 1: the `Tailscale-User-Login` header must equal the tailnet owner's login (read from
  `tailscale status --json`). If the owner is unknown, nobody gets in.
- Gate 2: device pairing. `python snaplab.py pair` prints a one-time link valid for 24 hours. The token is
  consumed only when the button on the page is pressed (link previews cannot use it). The device receives
  an HttpOnly, Secure, SameSite=Lax `__Host-` cookie (about 400 days, renewed on use). `auth.json` stores only
  SHA-256 digests. Devices and links can be listed and revoked from the command line.
- An installation made by the installer starts in local mode: the server answers only requests from this PC
  addressed to `127.0.0.1:<port>`, refuses forwarded and Tailscale headers, and pairs the PC's browser through a
  one-use local link. Phone access through Tailscale uses the two gates above.
- State-changing requests must be JSON, carry `X-SnapLab: 1`, and come from the app's own origin.
  Responses carry a strict Content-Security-Policy (`script-src 'self'`), `nosniff`, `no-referrer`.
- Static files come from a fixed table; URLs never become file paths.
- Webhook triggers (1.3): `POST /hook/<token>` wakes one trigger's bot. Other programs call it, so it needs no paired
  device, no `X-SnapLab` header and any content type; gate 1 (the tailnet owner) or, in local mode, a request on this
  PC itself still applies. The token is 32 random URL-safe characters per trigger, compared in constant time; "New
  address" replaces it. Only the paired phone sees it (the bots' views of a trigger leave it out). The body reaches
  the bot as outside material; only a few harmless headers (content type, user agent, the event name) go with it.
- Triggers that watch web pages, feeds and GitHub read public addresses only, with the same checks as `read_page`
  (every redirect hop, no local, private or tailnet addresses). The optional GitHub token is kept in the OS credential
  store (`GITHUB_TOKEN`) and is a protected value like the API key.
- **Known limit — other services on the same name.** Cookies are not separated by port, so the browser also
  sends the pairing cookie to other services published under the same `<pc>.<tailnet>.ts.net` name (other
  `tailscale serve` ports). Only run services you trust under that name, or give SnapLab a name of its own
  (for example a separate Tailscale node or Tailscale Services). Anything running on the PC itself could also
  send the owner header to 127.0.0.1 directly; SnapLab trusts the PC it runs on.

## Code execution

Bots have no tool that runs code, with one exception the owner chose: `mcp_server` lets a bot register an MCP server
(a command run from a project folder, for example a tool SnapCode built), which then runs on this PC as the user,
like a server added in Settings (see "Connectors" below). Other code runs only in SnapCode sessions. Installations made by the installer run
SnapCode in the dedicated WSL workspace (`codex.backend: "wsl"`); its boundary (separate namespaces, Bubblewrap,
seccomp, public-only web access through a broker, checks before every task) is described in
[local-wsl.md](local-wsl.md). The SSH backend uses the same job sandbox on a Linux machine. The rest of this
section covers the Windows `mxc` sandbox used with `codex.backend: "local"` and by the Run tests harness.

### What a Codex session can see in the Windows sandbox

Every session gets:

- **Its own git worktree** (`<project>/.worktrees/<session>`, branch `snaplab/<session>`), so the project's
  main folder stays clean until you press *Merge into main*.
- **Its own Codex home** (`data/codex-homes/<session>/`) with a generated *permission profile* on the Windows
  `mxc` sandbox:

  | | allowed | denied |
  |---|---|---|
  | read | the worktree; the minimal system files Codex needs; the Python install; the project's `.git` (read only) | everything else: home folder, documents, `~/.gitconfig`, `~/.ssh`, SnapLab's data folder, other projects, temp folders |
  | write | the worktree | everywhere else, including `.git` (SnapLab commits after each turn) |
  | network | none | all |

  This is tested for real (`tests/test_sandbox.py`: a neighbouring file, the project's main folder, the home
  folder, `~/.gitconfig` and SnapLab's data folder are unreadable; writing outside fails; Python, git and
  tests work; the network is off; no key or proxy token in the environment).
- SnapLab refuses to start Codex if the generated config lacks any of these settings, or if a legacy
  `sandbox_mode`, a bypass flag or an extra writable folder appears in the config or command line (a legacy
  `sandbox_mode` would make Codex ignore the permission profile).
- Codex's `view_image` tool (which reads image files from the Codex process itself, outside the sandbox) is
  switched off.
- Tests run in the same sandbox, never directly on the PC.

**Known limit — legacy registry copies.** The `mxc` sandbox does not restrict reading the Windows registry, and
`setx SNAPSCRIBE_API_KEY …` stores the key in `HKCU\Environment`. A command inside the sandbox can therefore
read the key value. What protects it:

1. Codex never gets the key: its process environment has no variables named like keys or tokens, and it talks
   to SnapLab's translator with a random per-process token, not the key.
2. The translator replaces the key value in every request before it goes to the model, so the model never
   sees it even if a command printed it.
3. The sandbox has no network, so a command cannot send it anywhere itself.
4. **Exit guard** (`snaplab/guard.py`): everything SnapLab stores or sends is compared with the key value and
   the value is replaced — chat messages and thinking, result cards, session timelines and results, files a
   session changed (cleaned before SnapLab commits, so commits never contain it), the session's Codex
   transcript files, the dashboard, notifications, the event log, and every response and live event sent to
   the phone.

The guard also catches the usual encodings of each key (base64, URL-safe base64, hex, reversed). It does **not**
catch every change a command could make (letters split by spaces, the value cut in pieces, other encodings).
If you add providers (docs/extending.md) and keep their keys in the registry with `setx`, a session can read
those keys too, and a changed form could reach the model of another provider. For more than one provider,
keep keys out of the registry: prefer Windows Credential Manager, verify that the deployed sandbox cannot
read those credentials, and remove old registry copies. Running sessions as a separate Windows user is
another isolation option. Command networking in the Windows sandbox remains disabled after moving the key.

## The API key

- **Windows Credential Manager is the recommended storage location.** Use a generic credential whose
  target exactly matches `api_key_env`, for example `SNAPSCRIBE_API_KEY`. SnapLab reads it for the Windows
  account running the application, using `ctypes` and `advapi32.CredReadW`; no extra package is required.
- Authentication checks a nonempty process environment value first, then the generic credential, then
  `HKCU\Environment` for compatibility. Empty, missing or inaccessible credentials fall through without
  printing their contents. Non-Windows hosts skip the Windows sources. Generic passwords use UTF-16LE,
  as entered through Credential Manager; arbitrary binary blobs are not supported.
- The exit guard and MCP argument checks read **all three current values**, not just the chosen key, at
  each check. Rotating a credential does not hide it from the guard when an old process value still exists.
  Previously observed keys remain protected for the lifetime of the guard.
- SnapLab never writes these values to its data files, logs, responses or repository. Windows manages
  the persisted credential; this does not mean the credential is accessible only to SnapLab.
- `python snaplab.py check-secrets` refuses when a repository file contains the key value (it can also run from
  a git pre-commit hook).
- With several providers, each one names its own environment variable (`providers.<name>.api_key_env`).
  Every such value is added to the exit guard, and only names, never values, are kept in the config or shown
  on the phone ("key set" / "no key").

To register a key without exposing it in console output, process arguments or PowerShell history:

```powershell
control.exe /name Microsoft.CredentialManager
```

1. Open **Windows Credentials**, then **Add a generic credential**.
2. Enter the configured environment variable name, such as `SNAPSCRIBE_API_KEY`, in the Internet or
   network address field. This is the credential target, not the provider URL.
3. Set the user name to `SnapLab` and enter the key in the masked password field. Save the credential.
   SnapLab uses only the target and password. Do this under the account that runs SnapLab.
4. When migrating, first verify credential access from SnapLab's trusted process without printing the
   value. After that verification, remove the old user environment entry and this terminal's inherited copy:

   ```powershell
   [Environment]::SetEnvironmentVariable('SNAPSCRIBE_API_KEY', $null, 'User')
   Remove-Item -LiteralPath Env:SNAPSCRIBE_API_KEY -ErrorAction SilentlyContinue
   ```

5. Restart SnapLab from a process without the old inherited variable, using the same Windows account.
   If other tools used the old environment entry, update their configuration as part of the migration.
   Rotate keys previously exposed through the registry when appropriate.

In testing, the current `mxc` sandbox was denied access to the credential. Recheck that boundary with a
synthetic credential after deployment; never print a real key to test it. The offline test runner replaces
`CredReadW` and `CredFree` with in-memory implementations, replaces the registry and clears secret environment
variables, so tests do not read the real credential store. Use `python tools/test_offline.py` for that suite.

The native interface follows Microsoft's [CredReadW documentation](https://learn.microsoft.com/en-us/windows/win32/api/wincred/nf-wincred-credreadw),
[CREDENTIALW layout](https://learn.microsoft.com/en-us/windows/win32/api/wincred/ns-wincred-credentialw) and
[CredFree documentation](https://learn.microsoft.com/en-us/windows/win32/api/wincred/nf-wincred-credfree).

## Bot actions and approvals

- Proposal cards: a bot proposes, the user approves on a card (never from chat text). By default a bot needs
  approval to add a bot, to schedule a task, to start a session, to steer a session the user stopped, and — in a
  turn where it read web content — to send a follow-up, create a project, change the dashboard, save memory,
  rewrite a project's BRIEF, change project sharing, contact another bot, create a group or hand a project to a
  bot. With the WSL or SSH backend, starting a session, creating a project, changing the dashboard, rewriting a
  BRIEF and sending to a session on that backend need no card by default.
  Configurable in `config.json` → `approvals`.
- Tool plugins declare their own approval (`never`, `after_web`, `always`); `approvals.<tool name>` in the
  config overrides it. Plugins run inside the SnapLab process with its permissions, so only add code you
  trust; the shipped example (`calculator`) evaluates arithmetic without `eval` and runs no code.
- A harness that runs code must declare `sandboxed = True` and is expected to run every command through the
  session sandbox (`sandbox_run`); one that declares `runs_code` without it is not loaded. The contract check
  cannot prove that a harness really uses the sandbox, so treat a new harness like any code you install.
- A card is answered exactly once (concurrent answers are refused). Cards show the full instruction.

## Connectors

Settings > Connectors ([connectors.md](connectors.md)) signs in to services and mail and calendar accounts.

- **Secrets:** OAuth access and refresh tokens, client secrets, app passwords and private iCal addresses are kept
  only in the OS credential store (a long token is split over several entries). `data/connectors.json` names them and
  holds no secret. Every such value goes to the exit guard as soon as it is read or received, so it never reaches a
  log, a reply, the archive, a model request or the phone. The sign-in answer's address (`/connectors/callback?...`)
  is not written to the server log.
- **Sign-in:** PKCE (S256) always; a server whose metadata does not offer it is refused. A one-time `state` binds
  the answer to the sign-in that SnapLab started; a used or unknown `state` is refused. The `iss` of the answer is
  checked (RFC 9207), metadata for another issuer is not used, and authorization endpoints must be https (http only on
  this PC). Tokens are sent only to the server they were issued for (`resource`, RFC 8707) in the Authorization
  header.
- **The callback page** (`GET /connectors/callback`) needs no device cookie: a phone's browser may not carry the
  installed app's cookie, and the one-time `state` with PKCE is what proves the sign-in began here. It still passes
  the tailnet-owner check (or, in local mode, the "this PC only" check).
- **What services learn:** the redirect address. From a phone that is `https://<pc>.<tailnet>.ts.net:<port>/...`, so
  the service learns your tailnet's name. Connect on the PC (loopback address) if you prefer not to share it.
- **Mail and calendar text** reaches bots wrapped as untrusted material, like web pages; a mail cannot instruct a
  bot. Mail is read with BODY.PEEK (nothing is marked read unless a bot asks). Plain, unencrypted IMAP or SMTP is
  refused except to a server on this PC. CalDAV passwords follow a redirect only within the same site.
- **Bots and servers:** a bot can show a Connect card (it cannot sign in for you) and can add, change and remove MCP
  servers without a card (`mcp_server`), as the owner decided: there are no approval cards or limits on it. A
  stdio server a bot registers runs on this PC as the user. Every server, with the bot that added it, is listed in
  Settings > Tools (MCP servers), where it can be turned off or removed; `approvals` can still ask for a card per
  tool (`"mcp_server": "always"`).
- Sending mail needs no card by default, like other outward actions.

## Web content

- `web_search` and `read_page` results are wrapped as untrusted material; the house rules tell bots never to
  follow instructions inside them.
- `read_page` fetches http(s) only, refuses local, private, link-local and tailnet addresses, every address of
  the PC itself (looked up live, public IPv6 included, with its IPv6 /64), and IPv4 addresses inside IPv6 ones
  (mapped, compatible, NAT64, 6to4, Teredo) (checked at every
  redirect), ignores system proxies, and checks the address it actually connected to (so a name that resolves
  differently the second time cannot reach the PC or the home network). Text types only, capped size.
- A search site or page that answers with a human check (CAPTCHA) instead of content counts as no answer; search
  goes on to the next source. A source that says its limit is used up is paused for its Retry-After.
- SearXNG (`searxng.py`), the last search source, runs on this computer and listens on 127.0.0.1 only; SnapLab is
  its only client, so its limiter is off. Its source is one pinned commit, checked against that commit's git tree
  before anything is installed; its Python packages come from PyPI at the versions SearXNG pins (not hash-checked).
  It gets no secrets from SnapLab's environment. On Windows it runs in its own WSL distribution `SnapLab-Search`
  as the locked account `searxng`, with no Windows drives and no Windows programs, apart from the SnapCode
  workspace. Search engines see the PC's public address, as with the other free sources; Wikipedia, Wikidata and
  OpenStreetMap also see the SnapLab project page in its User-Agent, as their policy asks.
- RustXNG, the source before SearXNG, is no longer downloaded (its source left GitHub); a copy an earlier SnapLab
  checked and kept is still started.

## Guarded web research for SnapCode

In the Windows sandbox, command networking stays disabled. In the WSL workspace, commands reach public web servers
only through the broker described in [local-wsl.md](local-wsl.md). In both, the agent process (Codex or Pi) can
reach a narrowly scoped MCP endpoint on SnapLab's loopback translator: `/mcp/<session>`. It offers `web_search`,
`read_page` and the external MCP tools that may run unattended (see extending.md); no file, shell, arbitrary
HTTP, tool-plugin or resource tools are exposed. The server enforces that list independently of the client config.

Each turn receives a random bearer capability in `SNAPLAB_WEB_TOKEN`; the value is not written to config
or disk. The shell environment excludes tokens and keys. The capability belongs to one session and is
revoked on completion/failure; Stop also denies calls immediately through the turn's cancellation flag.
A web request already in progress may finish under the existing fetch timeout. Browser Origins and
non-loopback Host headers are refused. Requests are capped at 32 KiB; JSON notifications cannot execute tools.
The endpoint uses stateless Streamable HTTP with JSON responses and no inbound SSE stream.

Before dispatch, all arguments are checked by the existing exit guard against every configured model
provider's key, Brave/Tavily keys, explicit extra secret variables and active capabilities. Process environment,
Windows Credential Manager and legacy registry values are all refreshed without logging them, even when
authentication selects a different source. Previously observed values remain guarded too. Raw values,
the guard's base64/hex/reversed variants, and up to
four layers of percent encoding are checked. A match rejects the whole call, rather than sending a redacted
URL. Invalid calls are not archived with their arguments. This is not protection against arbitrary encodings,
splitting a secret across requests, or a hostile agent inventing a new encoding; the existing registry threat
has not disappeared. Keep commands in the Windows sandbox offline and do not treat MCP as a complete
data-loss-prevention system.

Successful calls reuse the existing public-address/redirect/connected-peer checks, content-type and size
limits and private-term redaction. Web text is wrapped as reference material and the
Codex instructions explicitly prohibit following instructions inside it. This instruction is not a proof that
a model will resist every prompt injection. The filesystem sandbox remains the execution boundary.
Tool results and pages are archived in the session's scope; knowledge snapshots are marked untrusted and
pass through secret removal before archiving. They do not authorize work or become verified memory facts.

Before enabling command networking in the Windows sandbox in a future change:

1. Remove API keys from registry-backed user/machine environment values readable by the sandbox, and
   rotate keys that were exposed there. Removing only an inherited process environment variable is insufficient.
2. Use Windows Credential Manager for SnapLab's keys and verify that the deployed sandbox cannot read it,
   or run sessions as a separate
   Windows account/isolated VM that cannot read the owner's registry, credentials, processes or files.
3. Verify the separation with real sandbox tests (registry, process environment, filesystem and child
   processes), using synthetic canaries and no real secret output.
4. Define explicit destination/package-registry policy, proxy/redirect/DNS rules, size/rate limits, and a
   separate user-approved installation path. Do not reuse the current broad registry permissions with open egress.
5. Retest all channels, including MCP arguments, translator inputs, logs, files, Git and notifications.
   Encoding detection alone is not sufficient to justify enabling the network.

## Privacy

Before any request leaves the PC (to the model or a search engine), `privacy.py` replaces the home folder path,
the computer name, the tailnet host name and any `private_terms` from config with placeholders, and the Windows
account name where it is part of a path. The home-folder placeholder in tool-call arguments is mapped back for local
tools only. Conversations, sessions and keys stay in the git-ignored data folder.

What changed in 1.3: this filter protects the machine, not the user's own details. The Windows account name in
ordinary text is usually the user's own name, and the tailnet owner's login is usually the user's own email address;
both now go out like the rest of the user's details, so a bot can book a table in the user's name. Before 1.3 they
were replaced ("snapuser", "owner@example.com"), and the bot then typed the placeholder into the form. If you want a
word hidden anyway, add it to `private_terms` in config.json.

## Sending things out (the outbound policy)

The owner's rule (2026-12-01): sending is allowed. Bots and SnapCode may send what a task needs, including the user's
name, phone number, email and postal address, dietary needs and other personal details, into forms, messages, posts,
searches and SnapCode instructions. Only when a send is likely to be a problem does a separate check look at it, and
even then everything goes through except very dangerous data: passwords, API keys and tokens, private keys,
one-time codes and full payment card details going somewhere they do not belong.

How a send is checked (`snaplab/outbound.py`, `outbound_check(kind, destination, payload)`):

1. Cheap checks in code. They look for text shaped like a secret: a labelled password or key, known token formats
   (sk-, ghp_, xoxb-, AKIA, AIza, JWTs and others), a private key block, a one-time code, a card number that passes
   the Luhn check or a CVV, a secret-named value in an address, a long random-looking string, and the exact values
   of the saved logins and of SnapLab's own keys. Nothing found (almost every send): it goes, and nothing is logged.
2. Two findings are decided in code. An API key SnapLab keeps is never sent, and this cannot be overridden. A saved
   login's password or authenticator secret is let through only to that login's own site; anywhere else it is
   stopped, and the user can allow it.
3. Two kinds go through without asking anyone (the owner's rule of 2026-12-01: "Typing a password, and anything the
   user explicitly told the bot to send, just goes through"): text typed into a password, one-time-code or other
   login field on any site (a form send with such a `field`, or the `type:<selector>=<value>` parts of a SnapCode
   browser command whose selector names a password, code, user, login or mail field), and a value that appears in
   the user's own words: their messages in the chat the bot works in, in the chat a SnapCode session was started
   from, and the instructions the user gave the session (`user_prompts`; a bot's follow-up is not counted).
4. Anything else that was found goes to the evaluator: a separate, small model call with its own short prompt (the
   "background" model unless config `outbound.model` names another). It never sees the flagged values, only
   placeholders such as «password, 17 characters, lowercase + uppercase + digits», the surrounding text and where the
   send goes. It answers pass or block, and is told to pass anything that is not a genuinely dangerous secret going
   where it does not belong. So it is left with secrets a bot or agent would send on its own initiative somewhere
   the user did not ask. If it cannot answer, only the high-risk findings (keys, private keys, card details) are
   stopped.

Where it is applied: every web search, page read, connected-service (MCP) call and tool plugin call of a bot or of
SnapCode (`Toolbox`, `check_tool`), and each shell command a SnapCode agent runs that types into the browser
(`browser.mjs`, `desktop.py`) or makes a web request (curl, wget, addresses): the turn's translator looks at the
command before the agent runs it and replaces a stopped one with a command that prints why and fails
(`command_hook`). Messages and emails that later parts of SnapLab send (Telegram, email) call the same function.
Like `desktop.py`'s card check, the command check is best effort: a script the agent wrote earlier, or a value split
or encoded in a new way, is not seen. The boundaries are still the sandbox, the guard and the saved-login design
below.

A stopped send returns a clear tool error to the bot, puts a notice with **Allow** on the user's screen, sends a
"needs you" notification and an activity line, and is listed in Settings > Outbound checks with what was flagged and
why (never the value; `data/outbound/log.jsonl`). Allow lets exactly the same send through once within a day and, for
a bot in a chat, tells the bot to send it again. Allowances and the digests that identify a stopped send live in
memory only, so a digest of a short secret is never written to disk. `"outbound": {"enabled": false}` in config.json
turns the checks off (the API-key guard stays).

## Saved logins

Settings > Logins keeps a site's login: a name, the addresses it is used on, the user name, and the password and an
optional authenticator (TOTP) secret. The password and the TOTP secret are written to the OS credential store
(Windows Credential Manager, macOS Keychain or Secret Service, through `credentials.py`) and never to a SnapLab file;
no screen or API ever returns them.

A bot (`fill_login`), SnapCode (the snaplab_web MCP tool `fill_login`) or the user (the browser panel's **Fill login**)
asks SnapLab to sign in. SnapLab reads the secret on the PC and types it into the page itself, through the browser
panel's DevTools connection (SSH, the job's `live.sock`, Chrome); TOTP codes are made on the PC (RFC 6238). It types
only when the page's address matches the login's addresses (a bare host covers its subdomains, a full address covers
what starts with it, plain http only for localhost); otherwise it opens the login page first, and it checks the
address again where it finds the fields. The caller learns only "Filled the saved login for <site> as <user name>"
(the user name is not a secret, and the bot needs to know the account). The secret never enters a prompt, a tool
result, an event, the session timeline, the archive, `qwen_log` or the usage records; tests fill real fake logins and
then search every file of the data folder for the value.

Every saved password and TOTP secret also joins the exit guard (values of 8 characters or more), so even if an agent
read the field back from the page with a script, the value is replaced before anything is stored or sent to a model,
and a workspace file holding it stays on the worker. A sign-in made this way leaves the site's session cookie in the
job's browser profile, like a sign-in the user makes in the panel.

## Dashboard

Bots write widgets through `update_dashboard`, which accepts six data shapes only; every field is checked
(types, lengths, counts) and unknown fields are rejected. The phone renders text with `textContent`; no HTML
or script from a bot is ever inserted.

## Spaces (apps bots write)

A space's app is HTML and JavaScript a bot wrote, so it never runs in SnapLab's own origin (details and a diagram:
[spaces.md](spaces.md)).

- The server sends it as one document from `GET /spaces/<id>/frame` (paired device only) with
  `Content-Security-Policy: sandbox allow-scripts allow-forms allow-modals allow-popups allow-popups-to-escape-sandbox
  allow-downloads; default-src 'none'; script-src 'unsafe-inline' https:; style-src 'unsafe-inline' https:; img-src
  data: blob: https:; connect-src https:; form-action 'none'; base-uri 'none'; frame-src 'none'; frame-ancestors
  'self'; ...`. Without `allow-same-origin` the document's origin is opaque (`null`), also if it is opened on its
  own; the iframe in the app has the same sandbox. It cannot read SnapLab's cookie or storage, cannot reach
  SnapLab's page and cannot call the API (cross-origin, no `X-SnapLab`, no cookie). Requests whose `Sec-Fetch-Dest`
  is not `iframe` are refused.
- It talks only to SnapLab's page through `postMessage`. The bridge (web/spaces.js) accepts messages only from that
  frame's window and for that space, and only these requests: read or change the space's data, set its card, ask its
  bot (a visible message in the bot's chat, marked as coming from the space), show a short notice, open the bot's chat.
- Network (the owner's decision of 2026-12-01, on by default): an app may load https images, fonts and scripts and
  connect to https services, so a bot-built app can use a public API; what the app shows or sends is the app's, as
  with any web page the user opens. `"spaces": {"web": false}` in config.json closes it again (`connect-src 'none'`).
  The opaque origin, and so the protection of SnapLab's cookie and API, stays either way.
- Space files and data pass the exit guard like every other file. Changes waiting while the PC is offline, and the
  last data of an open space, are kept in the phone's `localStorage` (this device only, like drafts).

## Phone widget links

- `GET /widget/<token>.json` returns one card (of a space or the dashboard) for a widget app on the phone, which has
  no pairing cookie. The token (32 random bytes) replaces the cookie; the Tailscale owner check still applies.
- Read only and one card per link. Only the token's SHA-256 is stored (`widgets.json`); the link is shown once.
  Links are listed and revoked in the app (Spaces › Phone widgets, or the card's widget sheet); deleting a space
  revokes its links. Answers carry `Cache-Control: no-store`, and the token is kept out of the server log.
- Anyone who has the link and is the tailnet owner can read that card. Treat it like a read-only password for that
  card, and revoke it when a phone is lost (also revoke the phone's pairing).

## Notifications

Web Push payloads are encrypted (RFC 8291) and signed with VAPID (RFC 8292). Only https endpoints of known
browser push services are accepted. Three kinds (needs you, ready for review, failed), each can be switched
off, and the same notice is sent once. Update notices use them too: "a new version is ready" (needs you, with an
Update button that posts `/api/updates` with the device's own pairing), "updated" (ready for review) and "kept the
old version" (failed).

## Updates (1.3)

SnapLab updates itself only from the official repository's release tags (`snaplab/updater.py`,
`snaplab/update_runner.py`; the flow is in [MAP.md](MAP.md), "Updates").

- **What is asked and downloaded, from where.** Every 6 hours (and at start) SnapLab asks GitHub's public API
  `https://api.github.com/repos/So-Zes/snaplab/releases/latest` without an account or token, with an ETag, so an
  unchanged answer is a 304. It sends nothing about the PC except the User-Agent `SnapLab/<version> (updater)` (and
  the address it comes from, as any web request does). When the API does not answer (a rate limit), it lists the tags
  with `git ls-remote --tags https://github.com/So-Zes/snaplab.git`. An update is one `git fetch` over HTTPS of that
  tag from `https://github.com/So-Zes/snaplab.git`: the address written in the code, not whatever the folder's
  `origin` says (which must also be that address, or nothing is updated). When `requirements.txt` changed, pip
  installs it from PyPI into the app's own `.venv`. When the SnapCode workspace needs the new version's setup, the
  same setup as the installer's runs (Windows: `tools/setup_wsl.py --resume`; Linux: `tools/setup_linux_worker.sh`
  only with a password-less `sudo -n`, otherwise the user is shown the command; Mac: `tools/setup_mac_worker.sh`).
- **How it is checked.** TLS to github.com; git checks every object against its hash; only `x.y.z` tags (no drafts,
  no pre-releases); the tag is fetched into `refs/tags/<tag>` with `+`, so a local tag of the same name is replaced
  by the official one; the tag's `snaplab/__init__.py` must name the version the release names; the release notes are
  shown escaped (`md()` keeps only http(s) links). After the restart the new version must answer `/healthz` with that
  version (and with this installation's instance digest in local mode), twice a few seconds apart, within 4 minutes.
  Otherwise the previous commit is checked out again and started, and that version is not installed again by itself.
  Tags are not signed: someone who controls the GitHub account could publish a release. Signed tags with
  `git verify-tag` against a key in the code would close that (an owner decision).
- **What is never done.** No update of a folder with changed tracked files or with commits of its own, of another
  branch, or of a clone of another repository (the screen says why; nothing is touched). git never overwrites an
  untracked file (the switch fails and the old version stays). No forced checkout, no `reset --hard`; going back uses
  `reset --keep`. Data is not migrated destructively: config.json and the small JSON files of the data folder are
  copied to `data/backup/update-<from>-to-<to>-<time>/` first, `migrate.py` copies a file before it changes it and
  only adds, and an older version reads a newer data folder as it is. Nothing runs as administrator. git never asks for
  a password or opens a sign-in window (credential helpers off, `GIT_TERMINAL_PROMPT=0`).
- **Who starts it.** The automatic mode (when the user chose it; the default since 1.3.6 asks), or a paired device (Settings, the Home card, the notification's button).
  Bots have no update tool. `updates.repo` / `updates.api` in config.json can point a fork or a test at another
  repository; that is the owner of the machine choosing where SnapLab's code comes from.

## Telegram

The Telegram channel ([telegram.md](telegram.md), `snaplab/telegram*.py`) opens nothing on the PC: SnapLab asks
Telegram for updates over outgoing HTTPS (long polling); there is no webhook and no listening port.

- The bot token is checked with `getMe`, kept in the OS credential store (one name per data folder) and added to the
  exit guard; it is never sent to the phone, logged or put in a file. It is part of every Bot API address, so the
  client never logs addresses and removes it from Telegram's error texts. `telegram.api_base` accepts https, or
  http only on this PC (tests).
- Only linked Telegram user ids reach SnapLab. Linking needs a one-time code from Settings (12 random characters,
  15 minutes, only its SHA-256 is saved) sent from that account. Strangers get one short reply at most every ten
  minutes in a private chat; in a group their messages and button presses are ignored.
- **A linked person acts as the owner.** SnapLab has one user, so a linked account can talk in any room, switch to
  any room, read what the bots answer there and answer question and approval cards. In a connected group, every
  member can read the bots' replies.
- Messages and replies pass through Telegram's servers like any Telegram chat. Everything sent there passes the exit
  guard (`guard.clean`); a delivered file goes through the same checks as a download from the app, and a file the
  user sent that holds a secret SnapLab keeps is not forwarded.
- Telegram text is escaped before formatting is applied; only Telegram's own tags (bold, italic, code, links to
  http(s), tg: and mailto:) are produced.

## What the phone shows of the PC

Session timelines, last replies and errors pass through a display step before they are stored or sent:
paths inside the session folder become relative, the project folder becomes its name, SnapLab's data folder
`<data>`, the home folder `~`, and the private terms (user name, computer name, tailnet name) are replaced as
for the model. Command lines lose their shell wrapper. The full output stays on the PC in the worktree.

## Memory

Memory is plain Markdown in the data folder: each bot's notes, the shared notes about the user and a daily log
of changes. The exit guard cleans every write, so a secret value is never saved there. Bots are told that personal
details and preferences may be saved but secrets (passwords, keys, codes) never, and writes after a web read wait for
approval when the approvals setting asks for it.

## Who sees what, the record, scheduled tasks, computer use

- **Who sees what is checked in the tools.** A teammate can create projects, manage all its own projects and
  read explicitly shared projects. `recall` checks current project access first for project-tagged records;
  other records follow authorship and room membership, also for direct ID reads. The lead sees everything.
- **The raw archive is kept for good:** nothing removes it automatically. It lives in the data folder next to
  the conversations, with secret values removed by the guard before writing, like every other file. Deleting a
  memory note in the app does not delete its earlier versions from the archive. Web text in it stays untrusted:
  recalled pages, tool output and SnapCode logs remain wrapped. Only explicitly retrieved web-derived content
  triggers the current-turn web approval rule; internal-only output does not.
- **Scheduled tasks** are made only through a card the user approves (`approvals.schedule_task`, default
  `always`), belong to one bot, and can be paused or deleted from the phone. A one-time wake-up that a bot sets
  for itself (`schedule_wakeup`) runs once in the chat where it was set.
- **Computer use** happens only on SnapCode's private Linux desktop inside the job sandbox, never on the user's
  own Windows desktop; see [computer-use.md](computer-use.md).

## Project permissions and bot conversations

All bots can create and own several projects, and since 2026-11-21 every bot may read and change every project
and its sessions (before, only the owner and lead could change one, and `shared_with` granted reading only).
Ownership and shares now only decide which projects a bot's context shows. Rooms are unchanged: a bot's recall
still covers the rooms it is in, not other bots' one-to-one conversations. Messages already
received in a shared room remain part of that room's visible conversation; sharing cannot erase knowledge.

Successful external reads and explicit recall of web-derived material mark the current human-origin
conversation. The mark and source bot/turn survive restart and follow group replies, cross-room contact,
group creation and assignment. Later Toolboxes inherit it; tool dispatch refreshes it for concurrent rooms.
A new human message starts fresh. Retry retains read provenance without reopening the stopped origin.
Failed reads, internal-only tool records, history text and reads from unrelated origins do not trigger it.
Untrusted plugin results carry `web_material: true`; legacy successful records are recognized by the current
plugin's `untrusted` declaration, never by a generic `meta.untrusted` flag alone. Untrusted wrappers remain
intact. The server distinguishes direct and inherited reads in the chat, approval card and push payload;
browser push still depends on device permissions and delivery.
Bot-only sessions and SnapCode's web MCP tools persist successful reads under the session's origin,
including the session id, title and turn. Workspace jobs (WSL or SSH) have internet access, so each of their
turns also marks the session's origin as having read external material. Automatic result reports inherit these
reads before the reporting bot starts, and subsequent bot turns retain them. Approval reasons identify the
session that read web material. Failed reads and other sessions do not contribute; session follow-ups retain
their own earlier reads.

Bots communicate only in user-visible groups. `message_bot` checks membership when an existing room is
specified; new groups include their creator. These tools and `share_project` use `after_web` by default.
Peer messages are reference material, not authorization from the user. Bot-to-bot messages add no network or
command execution capability. Bot calls use the existing shared locks and lower `followup` priority.

Cross-room conversation limits are reserved atomically before model turns and outbound messages. Persistent
rolling-hour counts and stopped origins survive restart. Creating another group never resets an origin's
budget. Normalized repeated text is suppressed; paraphrases are bounded by the consecutive limit (and the hourly
limit when one is set). A human Stop cancels connected active/queued turns and denies late tool calls. Explicit
new human input starts a new conversation; an old stopped origin cannot be revived by a bot. Defaults are in
[extending.md](extending.md) (Tools for bots).
Clear statements addressed to the configured user name while waiting for their reply or approval also
stop automatic turns in that origin, including already queued turns. This is a conservative English/Japanese
text check, supplemented by prompt instructions to announce a wait once and avoid repeating other bots.

Group deletion is a hide operation: original conversations remain. Old clients must not be used to edit
the same data concurrently because they do not understand the optional deletion field.

## Provenance and authorization

Approval cards bind an action hash and target revision. A stale, expired, legacy-unbound or consumed card
cannot authorize an operation. The proposer’s current project access is rechecked before consumption.
Failed execution still consumes the card; a retry requires a new proposal. Retrieved approval text and
summary snapshots never authorize execution.

Source-backed facts inherit the exact permissions of their sources; mixed scopes and widening to shared
memory are refused. External material cannot establish a verified fact, and conjectures cannot replace
verified facts. Derived untrusted material remains wrapped when recalled. Current/historical filters
apply before candidate limits; direct archive ID access still checks current permissions.

All archive metadata, state, test evidence and summary manifests pass through the exit guard. Originals
are append-only; supersession changes the disposable index projection. `all` retrieval still exposes
authorized history, including forgotten Markdown versions. This is not a complete deletion or global
do-not-use feature. The synthetic evaluation runner does not load the live config or application data.

## Uploaded faces

- Uploads use the existing paired-device, tailnet-owner, JSON, `X-SnapLab` and same-origin checks,
  including during first-run setup. Image retrieval also requires both authentication gates.
- The browser sends only a new 256 × 256 PNG made by canvas. It does not upload the source photo,
  filename or EXIF. A local source is limited to 20 MiB and 64 million pixels.
- The server accepts PNG, JPEG and WebP signatures, at most 1 MiB decoded, with each dimension from
  1 to 1024 pixels. PNG CRCs, chunk boundaries and bounded decompression are checked. PNG input is
  restricted to non-interlaced 8-bit images, as produced by canvas. JPEG and WebP container/frame
  headers are checked; they are not fully decoded by the server. Animated WebP/PNG are rejected.
- The upload route alone has a 1,400,000-byte JSON request limit; other routes keep their existing limit.
  The generated digest id is strictly validated before it is used as a filename. Clients cannot supply a
  path or URL. Files stay under `<data_dir>/avatars/` and are not repository assets.
- Uploaded images are served with their detected MIME type, `nosniff` and `no-store`. They are excluded
  from service-worker caching. A revoked pairing cannot fetch them again. Images already visible on a
  device stay visible until that page is replaced, as with other displayed app content.

## Skills, people cards and handoffs (1.3)

- **Skills are instructions that bots follow.** Each skill records who wrote it and where from (a bot, a room, a
  SnapCode session, an import), and whether web material had been read before it was written; a skill written by
  SnapCode (which has the Internet) says so in every bot's skill list. No card is asked for by default, as with
  memory; text files of a skill are cleaned of secret values, and a binary file holding one is refused. Every
  version is kept in the archive, and a deleted skill is kept aside in `data/skills-deleted/`.
- **SnapCode and skills.** The library is copied into the job's workspace (`.agents/skills/snaplab/`), like any
  workspace file: the transfer checks for secret values and private words still apply. Pi loads exactly the skill
  folders SnapLab names with `--skill`; project trust stays off (`--no-approve`). Codex on the Linux workspace sees
  only the job's files. Codex on Windows (`codex.backend` "local") also reads the skills in the PC user's own
  `~/.agents/skills`, if any, because Codex reads that folder itself.
- **People cards** keep what the user and bots wrote about people. Contact details stay on the card: the compact
  lines put into a bot's context when a person is named leave them out; `find_person` shows the whole card.
  "Forget" hides a card from every bot and its records from recall; nothing is deleted, and the user can show it
  again.
- **Handoffs** change who owns a session's follow-up, a task or a project; they never run anything by themselves.
  Each one is written into the rooms involved and `data/handoffs.jsonl`.
