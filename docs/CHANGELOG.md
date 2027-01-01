# Changelog

Newest first. Each entry: the date, what changed, and why.

## 2027-01-01 Version 1.3.8: finished SnapCode work no longer fills the disk

Why: every SnapCode session works in its own full copy of the project (`<project>/.worktrees/<session>`), and the worker
keeps a second full copy (`~/jobs/<session>`, for WSL inside its virtual disk). Nothing ever removed either one. A daily
task on a 2 GB project used about 4 GB more every day, until the disk was full.
- **Finished copies give their space back** (`snaplab/workspace_tidy.py`, once a day). From a copy that is over (done,
  reviewed, failed or stopped) for 3 days and not one of the project's 2 newest, SnapLab removes the files git has, and
  caches that running again makes anew (`__pycache__` and the like, where git ignores them). Work still waiting for your
  review keeps its files for 14 days; a session that runs or waits for your answer is never touched. With less than 20 GB
  free on that drive, finished copies go oldest first without waiting for those days, until there is room again.
- **Nothing is lost.** Each file is compared with the branch byte for byte first, and stays when it differs (a clean
  filter, line endings, Git LFS). The branch, the results, the plan and the session's records stay. Files git ignores
  (`.env`, build output, `node_modules`) stay where they are, because only you can know whether they matter. A copy
  stays whole when anything in it is not committed, when it holds another repository, when files are behind a link, when git was told to overlook
  files, when an object is missing, or when git is in the middle of something. Links and what they lead to are never
  touched.
- **The files come back by themselves** from the branch before the session's next turn, before a bot delivers one of
  them, and before a server is registered from that folder. `python snaplab.py workspaces` lists what the next tidy
  would free without changing anything; `--restore S-ID` brings one copy back, `--restore-all` every one (do this before
  going back to an older SnapLab, which does not know about tidied copies). A copy that came back stays for 3 days again.
  Files return under another name first, so a stop half way never leaves a part of one. When they cannot come back, the
  turn is shown as failed with the reason.
- **The worker's copies too** (`remote_worker.tidy_job`). During a later turn the worker clears up to 10 finished jobs in
  the background, and only jobs in which every file is at home with the same content; anything that never came back
  keeps the whole job. The browser's sign-ins (`.snaplab`), `.env` files and links stay. A WSL disk file does not
  shrink by itself, but the freed room is used again, so it stops growing.
- **Projects that commit large data every day stay small.** Git packs by itself only after some 6,700 objects, so 17
  versions of one 26 MB file took 170 MB. With 500 MB or more of loose objects, SnapLab now packs them once a day
  (10 MB in that case). Nothing leaves the repository.
- **A conversation survives a full disk.** A record cut off in the middle of a letter made the summary, older messages and
  search of that room fail, and the next message was lost with it (`store.py`). Now only the cut-off record is missing.
- **Full disks are said in words.** A new session, and bringing a copy's files back, first check that the disk can hold
  them. An update is refused before anything is downloaded when less than 1 GB is free (3 GB when Python packages
  change): "there is not enough free disk space". Updates keep their newest 5 copies of the settings
  (`data/backup/update-*`).
- Settings: `"workspace_tidy": {"enabled": true, "days": 3, "keep": 2, "review_days": 14, "low_free_gb": 20}` in `config.json`.
- Tests: `tests/test_workspace_tidy.py`, `tests/test_updater.py` (`DiskSpaceTest`).

## 2026-12-18 Version 1.3.7: SnapLab opens faster on a phone, and updates no longer slow the next open

Why: So found SnapLab slow to open from outside over Tailscale (home uplink about 230 KB/s, 190 ms or more per round
trip). The work was done and measured in So's SnapLab (2026-12-11 to 12-16) and ported here, adapted to the public code
(no advisors, speech or experiments).
- **The start-up sends only what changed.** `/api/bootstrap` sends the newest 30 sessions as compact briefs
  (`App.session_brief`, `BRIEF_FIELDS`; more with `/api/sessions?offset=&limit=`) and answers 304 to the phone's ETag.
  The phone keeps the last bootstrap in IndexedDB and paints it at once (`cacheGet`/`cacheSet` in `web/app.js`); any
  401/403 wipes IndexedDB, the service worker's caches and the saved ETag. Rooms load the newest 30 messages and older
  pages on scroll; the event stream replays what a reconnect missed (`bus.py`, `?boot=&since=`). The language file is
  sent per language (`i18n-<lang>.js`).
- **Screens open without reloading.** Uploaded bot pictures are sent as WebP thumbnails (`avatars.thumbnail`, `?s=96`
  or `256`) with `private, no-cache` and an ETag (not immutable, so an unpaired phone cannot keep showing them). Bot,
  settings, login and Team work pages show the last answer at once and revalidate (`swr()` in `web/app.js`).
- **Per-file addresses.** Each script and style sheet is addressed by a hash of its own content
  (`server.asset_tag`, `/assets/<hash>/<file>`, `Cache-Control: immutable`), so an update changes only the addresses of
  files that changed. `web/update.js` downloads the new page and its changed files before it reloads. The service
  worker keeps content-addressed files in `snaplab-assets-v1` across versions and carries the cached shell over.
- **Fixed: the service worker never revalidated the page.** `navigate()` added `If-None-Match` to the navigation
  request, which Chromium refuses; the error was swallowed, so after an update the phone could stay on the old version
  and the next open waited on a blank screen. It now fetches the URL, and `update.js` asks the worker
  (`X-SnapLab-Prepare`) to store the new page before reloading.
- **Smaller answers.** `/sw.js`, the manifest and the offline page answer 304 to an ETag; `/api/bootstrap` leaves the
  web version out of its ETag and sends it in `X-SnapLab-Version` (also on 304). At start the server warms its caches
  in a read-only thread (`server._warm_startup`): the first open after a restart answered in 0.8-1.5 s, now about 0.05 s.
- **The phone does less at start.** Home is rendered once (`updates.js` no longer paints during `applyBootstrap`),
  `teamwork.js` loads when a screen needs it (`data-assets` on the app script names the lazy files), `spaces.js` loads
  after `app.js`, the logo and the 192 px icon are palette PNGs (41 KB to 7 KB, 19 KB to 4 KB).
- Measured in So's SnapLab over a simulated home link with a slow phone CPU: a warm open's traffic 9 KB to 4 KB; the
  open after an update from "stays on the old version" to the new version in 3 s with 0.24 s of blank screen; a fully
  cold first open 6.8 s to 5.8 s. Tests: `tests/test_speed_remote.py`, `tests/speed_remote_ui.mjs`,
  `tests/nav_cache_ui.mjs`; `tests/test_round7.py` now expects `no-cache` with an ETag for pictures.

## 2026-12-11 Version 1.3.6: Snapscribe v1.2's 245K window, earlier compaction, retried empty replies, updates by button, swiping on a phone

Why: Snapscribe's endpoint now serves Snapscribe v1.2 (`snapscribe-v1.2`; `qwen3.8-27b` is an alias of it) with a
245,760-token context window. Tests in So's SnapLab (2026-12-10/11) found two SnapCode failures that this release
fixes, and So asked that public users get updates through the Update button rather than installed silently.
Ported from So's SnapLab and adapted to the public code.
- **The 245K window.** The Snapscribe preset (`presets.py`) and the `models.py` default now say 245,760 tokens. The
  model name stays `qwen3.8-27b`, so the fixed model works as before. An install that saved the old 131,072 for a
  Snapscribe model (`provider.json`, provider kind `snapscribe`) is raised once to 245,760 by a one-time step
  (`migrate.snapscribe_245760`, recorded in `data/migrations.json`; the old file is copied to
  `data/backup/migrate-once-snapscribe-*`; the data version stays 3, so older versions read the folder as before); any
  other value the user chose stays, and a value saved as 131,072 afterwards stays too. An older config.json that names no `context_limit` for Snapscribe
  gets 245,760 as well.
- **Codex compacts before a reply can be cut off.** The translator gives each reply the window minus the input, and
  Codex compacted only near the window's edge, so with 107K-130K tokens of input in a 131K window the reply had almost
  no room, was cut off, and the turn failed (5 of 18 test runs). Codex now compacts at
  `adapters.compact_limit(ctx) = max(ctx // 2, ctx - 32768 - max(1024, ctx // 20))`: `model_auto_compact_token_limit`
  in the WSL/SSH worker's config and this PC's Codex config, `auto_compact_token_limit` in the model catalog. A real
  test confirmed that Codex honours it.
- **Replies that only think are retried.** The model sometimes thought for 20K-33K tokens and then reached the reply
  limit or stopped with no text and no tool call; the first ended the turn as cut off, the second as finished with
  nothing done (10 of about 45 test runs). Such a reply (whitespace counts as no text; not a content filter stop) now
  raises `proxy.EmptyReply`; the translator answers `response.failed` (`server_error`) and Codex reconnects and asks
  again (checked with the real Codex CLI 0.162.1: "Reconnecting... 1/3", then the second answer). Text cut off at the
  limit is still reported as cut off.
- **The reply log records every model** (`qwen_log.py`), not only names that contain "qwen"; it would have stopped
  silently once the model is named `snapscribe-v1.2`.
- **Updates by button.** The default update mode is now "Ask me first" (`updater.DEFAULT_MODE = "ask"`): SnapLab
  still looks for new releases, shows the Update button at the top right and sends a notification, and installs when
  you press Update now. A mode chosen in Settings > Updates (`settings.json` `updates_mode`) is kept. Settings lists
  "Ask me first (default)" first (en, ja, ru); README, MAP and the Linux, Mac and security pages say so. Installs on
  1.3.5 or earlier are still in the automatic mode until they have 1.3.6, so 1.3.6 itself arrives the old way.
- **Swiping offers on a phone.** On Home (1.3.4 and later) a slow drag on a phone never moved an offer card: a finger
  that moved less than 10 px in the first half second counted as a long press, the detail sheet opened and the rest of
  the drag was ignored. Now the half-second hold only arms the card (a short buzz, it lifts a little): lifting the
  finger then opens the details, moving sideways drags the card however slowly (`auto.js` `swipeable`). Android's own
  long-press menu is ignored; a mouse right-click still opens the details. A dragged card no longer trails the finger
  (`.sug-deck > .sug-card.dragging { transition: none; }`). Checked with real touch input (Chrome through CDP, phone
  emulation): slow, drifting and held drags move the card, a hold and lift opens the details, a far drag decides.
- Tests: `tests/test_compact_1210.py`, `tests/test_empty_reply_1211.py`, `tests/test_snapscribe_v12.py` (preset,
  migration, older config.json), `tests/test_updater.py` (the default asks and never installs by itself; a chosen
  mode is kept), `tests/updates_ui.mjs` (the button and the Settings order in ask mode), `tests/test_swipe_offers.py`.
  The Update button was also checked in a headless browser at 390x844 and 1280x800 (`e2e/drive.mjs` with the demo server).

## 2026-12-07 Version 1.3.5: MCP servers a bot adds run in the WSL worker

Why: a review of So's own SnapLab found that a bot's `mcp_server(action="add", command=...)` started the program on
this PC with SnapLab's own rights, outside the isolation that keeps bots and SnapCode away from the home network, the
tailnet and the PC. Ported from So's SnapLab and adapted to computers without a WSL worker.
- **In the WSL worker.** A command server a bot adds runs inside the WSL worker in the same isolation as a SnapCode
  job (`mcp_sandbox.SandboxMCPClient`, `remote_worker.mcp_serve`). Its files are copied to `~/mcp/<name>`
  (without `node_modules`, `.venv`, `.git`); `requirements.txt`, `pyproject.toml` and `package.json` are installed
  there, again only when those files change. It reaches the internet through this PC's public-address check, as
  SnapCode does, and has no model access. The first test of such a server may take longer (it may start the worker
  and install packages; `mcp_admin.SANDBOX_TEST_TIMEOUT_S`).
- **Approval for this PC and the home.** `where: "this_pc"` and an address inside the home network, the tailnet or
  this PC (`mcp_sandbox.inside_url`: localhost, private and CGNAT ranges, `*.ts.net`, `*.local`, names without a dot)
  connect only after the user presses Approve on a card. The card carries a one-time mark that the bot never sees
  (`connector_tools._approved`; `data/mcp_host_approvals.json` keeps only its hash).
- **No WSL worker.** On macOS and Linux, and on Windows without the WSL workspace, a bot's command server has no
  isolated place to run. It never falls back to this PC on its own: it needs the same card as `where: "this_pc"`, and
  the bot is told there is no worker (`mcp_sandbox.has_worker`). Servers at a public https address need no card.
- **What keeps its place.** Servers in config.json, servers added in Settings, and servers bots added before 1.3.5
  keep running on this PC; an update that does not change the command keeps a server where it is.
- Tests never start the real WSL worker (`tests/helpers.py` puts `LocalSandboxMCPClient` in place and reports a worker;
  `tests/test_mcp_sandbox.py` covers both kinds of computer). Not ported: So's SnapLab's deploy step that refreshes
  the WSL workspace after a release; the public updater already does that.

## 2026-12-07 Version 1.3.4: linked files, the reply budget, the WSL workspace's readiness, result cards

Why: fixes found in So's own SnapLab on 2026-12-07, where two bots in one room kept failing and repeating each other;
all four causes were in SnapLab, not in the bots. 1.3.4 also carries the swipeable offers below.
- **Linked files no longer stop a SnapCode session.** When the agent made a link (`ln -s /opt/.../ffmpeg bin/ffmpeg`),
  the file list took it in, the read refused it, and every later turn of that session failed within seconds; the bot
  took it for an SSH outage. Links to files, files with a second hard link, sockets, pipes and devices now stay on the
  worker like linked folders and are reported as `linked` (`remote_worker.inventory`, `manifest`, `sync`, `run`). The
  worker code is sent with every turn, so a stuck session goes on with its next turn. When one of SnapLab's own
  checks stops the worker, its message reaches the bot instead of "SSH job or file return failed" (`remote.py`).
- **The reply budget.** With no configured reply limit, the translator asks for the room the context window leaves.
  Its estimate (about 4 characters a token) was 1,000 to 3,800 tokens short on JSON, signed URLs and scripts, more
  than the fixed margin of 1,024, so the model server refused requests whose input fitted, and Codex ended the turn
  as a context overflow. The estimate is now scaled by the counts the server reported for the job, with a 5% margin
  (`proxy._reply_room`, `_learn_from_usage`). A refusal that names an input count that fits is learned and answered
  with 503, so the agent's retry goes through (`_learn_from_refusal`, up to 3 in a row). A real overflow is described
  to the bot as the turn's conversation outgrowing the context window, not as a server problem.
- **The WSL workspace's readiness.** `wsl.version()` hashed all of `tools/setup_worker.sh`, so a change to its
  Linux-only part (after the `--wsl` branch) marked a working workspace as not ready. It now counts that script only
  to the end of the `--wsl` branch. The hashing scheme changed, so a workspace set up by 1.3.3 or earlier is `stale`
  once: the updater's workspace check sees it and runs `tools/setup_wsl.py --resume` once after the update, as it does
  for any changed part. `wsl.state()` (`ready`, `stale`, `missing`) is a new row in the dashboard's status.
- **Result cards in a group.** A bot's answer to a SnapCode result card, a wake-up, a trigger or a scheduled task
  asked every other member to add to it, so a second bot repeated the same status and set wake-ups for a session it
  had not started. Only a conversation the user started invites everyone now; otherwise others join when the bot names
  them with `@Name` (`chat._from_user`).
- Not ported, because the public version does not have the feature: `[END]` ending a whole group conversation (the
  public bots have no `[END]`), the effort passed by `send_to_session` (no per-message effort), and slots set to
  unlimited (public slots are always counted).
- Test: `tests/test_root_fixes_1207.py`.

## 2026-12-07 Swipe the bots' offers on Home

Why: So asked to decide offers like cards ("swipe to OK or reject, press and hold for details").
- Home shows the open offers as a deck, the newest on top. Swipe right for Do it, left for Not now; a short drag
  springs back. Press and hold (or right-click) to see the title, the whole offer, what the bot is told if you say yes,
  and a link to the chat. The buttons stay for mouse and keyboard. Offer cards in a chat take the same gestures.
- Vertical moves still scroll the page (`touch-action: pan-y`).
- Test: `tests/test_swipe_offers.py`, and `tests/auto_ui.mjs` still passes.

## 2026-12-03 Version 1.3.3: installs on Intel Macs

Why: Richard's report from a real Intel Mac (MacBook Pro, macOS 13.7.8, python.org's Python 3.13, SnapLab 1.3.2,
2026-12-02): install.sh stopped at cryptography, and python.org's Python could not check HTTPS certificates.
- **cryptography on an Intel Mac:** PyPI has had no Intel macOS wheel of cryptography since 49 (June 2026; checked:
  49.0.0 to 51.0.0 have `macosx_11_0_arm64` only), so pip built 51.0.0 from source, and the build stopped in
  openssl-sys because there was no OpenSSL to build against. The new `tools/pip_install.py` runs pip for install.sh
  and the updater. Before pip it asks whether the newest cryptography has a wheel here (`pip index versions`, then
  a wheel-only dry run of that version); where it has none and none is installed, it downloads OpenSSL 3.5.10 (the
  long-term 3.5 line; SHA-256 `809c7302…ca03`, the same in the .sha256 files on GitHub and openssl.org), builds it
  as static libraries into `.venv/openssl-3.5.10` (`darwin64-x86_64-cc no-shared no-tests`, for the Mac's own macOS
  version) and lets pip build cryptography against it (`OPENSSL_DIR`, `OPENSSL_STATIC=1`). Rust comes from maturin,
  cryptography's build tool (it fetches it with puccinialin when there is no cargo). These are Richard's steps, done
  by the installer. 48.0.1, the last version with an Intel wheel, was not used: it has three advisories fixed in 49
  (GHSA-jwv3-5hgf-82ww and GHSA-g6cj-pr64-35w5, high; GHSA-m2h6-j472-rp4c, medium). Windows and computers with a
  wheel go straight to pip as before. Everything else SnapLab and SearXNG install has Intel Mac wheels (checked
  with `uv pip compile --python-platform x86_64-apple-darwin --only-binary :all:` for Python 3.11 to 3.13).
- **Root certificates:** python.org's Python for macOS has none until its `Install Certificates.command` runs; calls
  to model providers then failed with CERTIFICATE_VERIFY_FAILED, which looks like a refused key. `snaplab/tls.py`
  points `SSL_CERT_FILE` at certifi's bundle (pip's copy, the file that command installs) when Python on a Mac has
  no root certificates and nothing is set. Certificates are still checked; other Pythons are left as they are.
- **CI:** `tools/ci/install-and-test.yml` gets an Intel Mac job (`macos-15-intel`, setup-python 3.13) that runs
  install.sh and checks that cryptography was built with the pinned OpenSSL. It runs once the workflow is turned on.
- Not tried on a real Mac yet: the automatic build itself (the decisions were checked against PyPI as an Intel Mac
  and as Apple silicon, the steps in unit tests).

## 2026-12-02 Version 1.3.2: SearXNG's packages checked by SHA-256, RustXNG only as a backup

Why: the owner's answers to the 1.3.0 questions about SearXNG: keep it running, raise its version with every
SnapLab release, check its Python packages by hash, and start RustXNG only while SearXNG cannot be used.
- **SearXNG's packages, checked by SHA-256:** `snaplab/searxng_lock/` lists every Python package SearXNG and Granian
  need, with every dependency, its exact version and the SHA-256 of every file PyPI publishes for it, for every
  platform and every Python from 3.10 (`uv pip compile --universal --generate-hashes`, written by
  `tools/searxng_pin.py`). pip installs them with `--require-hashes --no-deps`, so a changed or substituted package
  file stops the install. The pin records the SHA-256 of the requirements files the lists were made from; for a
  source they were not made from, the old unchecked install is used and the install log says so. Tried for real:
  the Windows path (a WSL distribution, Python 3.13) and a Linux install (Ubuntu 24.04, Python 3.12), both installed
  every package by hash and answered searches.
- **SearXNG 2026.12.1+21ec6283b:** pinned to the newest commit of its master branch (21ec6283b); from now on every SnapLab
  release pins the newest SearXNG (`python tools/searxng_pin.py`, then a real install with
  `tools/setup_searxng.py --search`).
- **RustXNG only as a backup:** a RustXNG an earlier SnapLab downloaded is no longer started with SnapLab while
  SearXNG is on; it waits (`standby`). A search that finds SearXNG not ready starts it and uses it; the next search
  that finds SearXNG ready again stops it. Without SearXNG (turned off) or with RustXNG chosen as the only source,
  it starts with SnapLab as before.

## 2026-12-02 Version 1.3.1: every SearXNG engine, the Update button, English first

Why: the owner's answers to the 1.3.0 questions: "Bot" everywhere, English as the standard, every SearXNG restriction
removed, and updates either installed in the background while SnapLab is not working or shown at the top right.
- **Words:** the Japanese screens say "Bot" everywhere (44 places, mostly Telegram and connectors, said "ボット").
- **English first:** SnapLab starts in English whatever the language of the browser, the phone or Windows. A language
  picked in the first setup or in Settings is kept as before (`snapBrowserLang`, `ui_language` on the server: a
  chosen language, else the one in Settings, else English). The installer is in English
  (`SnapLab-Setup.exe --lang=ja` still shows Japanese).
- **SearXNG, every engine:** the full profile (the default) turns on every engine SearXNG ships turned off, about 180
  (Brave, Yandex, Baidu, Naver, small independent indexes, and the news, image, video, science, IT and file
  engines; Google, Bing, Yahoo and Qwant were already on), listed in `searxng_pin.json` as `engines_off` by `tools/searxng_pin.py`. Engines SearXNG itself marks
  inactive are not loaded by it. Measured with six real queries on this PC: 45 to 144 results from 6 to 18 engines
  instead of 21 to 39 from 3 to 4. Some engines set 20 s for themselves, so each search took 20 s;
  `outgoing.max_request_timeout` (6 s) keeps the wait at the old worst case (results of slower engines are left out).
  SearXNG's name now carries a fingerprint of its settings (`instance_name`), so one still running from 1.3.0 is
  started again with the new settings after the update instead of being reused.
- **web_search, no count cap:** a bot asks for any number of results (it was 1 to 10). SearXNG reads further pages
  until the count is reached or a page adds nothing; Brave and Tavily give up to their own maximum of 20.
- **Outbound check:** "the user wrote this value" looks at the whole chat, not only the last 200 messages.
- **Updates:** the automatic mode installs only when SnapLab is quiet (no reply being written, no SnapCode turn),
  however long that takes; 1.3.0 also installed at night after a day without a quiet moment, stopping work.
  Meanwhile, and always in "Ask me first", an **Update** button at the top right of every screen opens the notes and
  Update now (the Home card for a ready version is gone; the cards for an update running or done stay). Only on
  screens narrower than 360 px is the button the icon alone. `updates.night_hours` and `updates.wait_hours` are gone.

## 2026-12-02 Version 1.3.0: Telegram, skills, spaces, triggers, connectors and automatic updates

Why: the owner compared SnapLab with xAI's Grok Bot and Meta's Muse and chose what to add; seven workstreams were
built side by side, put together, reviewed hands-on (Neon) and fixed. In short: talk to your bots from Telegram;
triggers, change-only results, suggestions and goals; one-click connectors, mail and calendar, and bots that build and
register their own tools; skills, people cards, team work and "what are you doing?"; a much better browser takeover on
phones, saved logins filled without the model seeing them, and the owner's outbound policy; spaces (small apps) and
phone widgets; ARM64 and Raspberry Pi; SearXNG instead of the vanished RustXNG; and SnapLab now updates itself.

### Second review fixes (2026-12-02)

A second hands-on review (Neon) found every earlier finding fixed and these new ones, now fixed:
- Phone browser takeover: the back, forward, reload, tabs and View buttons could not be tapped. The rule that widens the
  address field hid the other buttons whenever anything in the bar had focus, so a tapped button vanished before its
  click. It now applies only while the address field itself has focus.
- Settings > Web search: a failed SearXNG setup shows plain words and a Try again hint first; the technical message
  (WSL error codes) is under Details.
- Settings: the jump row has Updates.
- People cards: snippets of messages with Markdown tables read as text (no |---| rows).

### Automatic updates (2026-12-01)

Why: SnapLab had no updater. People who installed 1.2.2 (collaborators among them) had to come back to GitHub and run
the installer again, and running SnapLab-Setup.exe again pulled the new files but left the running SnapLab on the old
version until the next sign-in. The owner wants updates to reach people without them ever visiting GitHub again.

- `snaplab/updater.py` (`app.updater`): looks for a newer release once at start and every `updates.check_hours` (6):
  GitHub's public `releases/latest` of So-Zes/snaplab with an ETag (an unchanged answer is a 304), or `git ls-remote
  --tags` when the API refuses. Versions compare as x.y.z; drafts and pre-releases are not offered.
- Modes (Settings > Updates, `settings.json` `updates_mode`; config `updates.mode` sets the default): **Automatically
  (recommended)**, the default: installs after two quiet looks in a row (no reply being written, no SnapCode session
  running or queued); an update that has waited a day without a quiet moment installs at night (2 to 5 o'clock).
  **Ask me first**: one notification with an Update button and a card on Home (only for a copy Update would work on).
  **Off**: no looking by itself. The demo tools (`tools/demo_server.py`, `tools/spaces_browser_fixture.py`) set
  `updates.mode` to off, so a demo never moves the checkout it runs from.
- Applying, only for a git clone of the official repository on `main` or a release tag, without changed tracked files
  and without commits of its own (anything else is left alone and the screen says why): the tag is fetched from the
  official address (a local tag of the same name is replaced), its `snaplab/__init__.py` must name the version,
  config.json and the small JSON files of the data folder are copied to `data/backup/update-<from>-to-<to>-<time>/`,
  and `snaplab/update_runner.py` (standard library only, copied to `data/updates/runner.py`) runs as its own process:
  stop (`data/stop`), `merge --ff-only` of the tag on main (or `checkout --detach` of the tag), `pip install -r
  requirements.txt` only when it changed, start held (`deploy.py`) the way the service starts SnapLab (respawn of the
  same command line, `systemctl --user restart`, `launchctl kickstart -k`, or the Windows logon task), `/healthz` must
  answer the new version twice, then the hold ends and cut-off replies and SnapCode sessions continue.
- Rollback: when the new version does not answer within 4 minutes (or its process ends), the runner stops it, goes
  back to the previous commit (`reset --keep` / `checkout`), starts and checks the old version and ends the hold. The
  automatic mode does not try that version again; Update now still can. Everything is in `data/logs/update.log`.
  The runner never ends a process by a stale `server.json` and never its own process tree (on Windows it is a child
  of the SnapLab it stops); a `runner.lock` older than 4 hours (a PC switched off mid-update) does not block updates.
- After the restart SnapLab reads `data/updates/result.json`: "Updated to 1.3.1" or "Kept 1.3.0 because 1.3.1 did not
  start on this PC" in Settings and on a Home card, a notification (review / failed) and an activity line. The
  screens show each step while it runs and "SnapLab is restarting" while the PC does not answer.
- The SnapCode workspace after an update: on Windows the new version's own test (`wsl.ready()`: the digest in
  `ready.json`) decides whether `tools/setup_wsl.py --resume` runs in the background, as the installer runs it. On
  Linux and a Mac a change of the worker setup scripts reruns them (Linux only with a password-less `sudo -n`;
  otherwise Settings shows the command).
- Notifications can carry buttons (`push.notify(actions=)`); `web/sw.js` handles "update" by posting `/api/updates`
  with the device's pairing and opening Settings > Updates.
- `requirements.txt` and `requirements-optional.txt` list the Python packages (before, each installer named them);
  the installers install them, and the updater installs them again when they change.
- SnapLab-Setup.exe run again over an installation stops the running SnapLab (`deploy.json` "resume", `data/stop`),
  goes back to `main` when the updater left a tag checked out, fast-forwards, and starts the new version at the end
  (until now it only ran `git pull`). `install.sh` does the same, also when run as `sh ~/.snaplab/app/install.sh` (it
  used to keep that folder as it was), and stops a running SnapLab before restarting the service.
- New: `snaplab/updater.py`, `snaplab/update_runner.py`, `web/updates.js` (through `EXT.about` and `EXT.home` in
  app.js), `requirements.txt`, `requirements-optional.txt`, strings `updates.*`, `push.update.*`, `act.update.*` in en,
  ja and ru. Docs: README "How updates reach you", MAP "Updates", security.md "Updates (1.3)", installer.md, linux.md,
  mac.md, raspberry-pi.md. Migration hooks: none were needed; `migrate.py` steps keep running at the new version's
  start and only add, and an older version reads a newer data folder unchanged, so going back needs none.
- Tests: `tests/test_updater.py` (a local bare repository as GitHub with v1.2.2, v1.3.0 and a broken v1.3.1; a fake
  releases API with ETags and a refusal; a stand-in server that really stops and starts, so the runner's update,
  rollback and the copied runner as its own process run for real; the quiet-time rule, the modes, the routes),
  `node tests/updates_ui.mjs` (Settings card, Home card, escaped release notes, strings in en, ja and ru).
- End to end on Windows with throwaway installations (2026-12-02, ports 18610-18615, no WSL, no logon task): the
  automatic mode installed 1.3.1 when quiet (restart and check in 28 s); in ask mode Update now over the API tried a
  1.3.2 that cannot start, SnapLab went back to 1.3.1 by itself in 21 s and did not try 1.3.2 again. SnapLab-Setup.exe
  run again over a 1.2.2 installation stopped it and started 1.3.0, which then updated itself with its `.venv` Python.
  Settings > Updates and the Home card were looked at in Chrome at phone width, in English and Japanese.

### Fewer restrictions: spaces may use the network, outbound sends the user asked for go (2026-12-01)

Why: the owner, after the review: "Remove every needless restriction."

- **Spaces may use https services by default** (`config` `"spaces": {"web": true}` is now the default; `false` turns it
  off). A bot-built app can call a public API, load a library from a CDN or show a map. It still runs in its own
  opaque origin (the CSP sandbox without `allow-same-origin`), so it cannot read SnapLab's cookie or storage, reach
  SnapLab's page or call its API. The bots' guide (`read_space guide=true`) says so. Docs: spaces.md, security.md.
- **Outbound: typing a password and what the user gave go through** (`outbound.py`, the owner's rule: "Typing a
  password, and anything the user explicitly told the bot to send, just goes through"). Text typed into a password,
  one-time-code or other login field on any site passes without the evaluator (a form send with such a `field`; in a
  SnapCode browser command, the values of `type:` parts whose selector names a password, code, user, login or mail
  field, `typed_into_login`). A value that appears in the user's own words passes too: their messages in the chat
  the bot works in and in the chat a SnapCode session came from, and the instructions the user gave the session
  (`user_texts`; sessions keep the user's own instructions in `user_prompts`, a bot's follow-up is not one). The
  evaluator is left with secrets a bot would send on its own initiative where the user did not ask. Kept: SnapLab's
  own API keys never leave, and a saved login's secret goes only to its own site (saved logins are typed by
  `fill_login`). Tests: `tests/test_outbound_policy.py`. Docs: security.md, MAP.
- **Telegram in three plain steps** (Settings > Telegram, `telegramView` in app.js; the owner: "extremely simple for
  any user"). Until someone is linked the page shows three numbered steps and moves on by itself: (1) a big "Open
  BotFather in Telegram" button (a phone opens the app) and the three lines to send, each with Copy: `/newbot`, a
  suggested name and a username such as `taro42_snaplab_bot`; (2) paste the token, or BotFather's whole message
  (the token is found in it, also when a text field dropped the line breaks: `Telegram.find_tokens`), with a Paste
  button where the browser allows it; a paste is checked with Telegram at once, and a refusal is said in the user's
  language under the field until the field is edited (review item: it was an English toast that vanished); (3)
  connect your own Telegram: the link code is made by itself; a phone gets one "Open my bot in Telegram" button (tap
  Start), a PC the QR code and a link; the page notices the Start and says "Connected as <name>". People, chats and
  options show once someone is linked. @BotFather in the text is a link. The first-run tour's last card offers "Use
  Telegram". Only linked accounts reach SnapLab, as before. docs/telegram.md: the new steps, and Telegram's managed
  bots as a possible future option (they need a central manager bot; not built). Tests: `node tests/telegram_ui.mjs`,
  `tests/test_telegram_channel.py`.

### Review fixes (2026-12-01)

Why: a hands-on review of the 1.3 candidate (a fresh installation, Codex CLI as the model, PC and phone sizes, light
and dark, Japanese and English) found raw keys, English in the Japanese screens, a check-in left behind by a handoff
and layout faults where the seven workstreams meet.

- Team work: goals and triggers have names in every language (`teamwork.kind.goal`, `teamwork.kind.trigger` showed as
  keys on the screen and in handoff notes). A test checks that every registered kind has a name in en, ja and ru.
- Handing a goal over moves its check-in too (`teamwork_auto._move_checkin`): the same scheduled task gets the new
  owner and a chat it is in, and the wake-up note says so. Before, the check-in kept running for the old bot.
- Work items carry their raw values in `ui` (schedule, next run, skill, steps, due date, trigger source, project,
  plan) and the Team work screen and the Now card say them in the user's language ("毎日 19:00 · 次：明日 19:00"
  instead of "every day at 19:00, next 2026-12-02T19:00:00+09:00"; states such as "active" in words). Bots still get
  the English lines; `teamwork.lean` leaves `ui` out of `team_overview` and `my_status`.
- "Bot conversation" marks only a reply to another bot's message (`chat.latest_input`). After a handoff the user wrote
  to the receiving bot at once; the turn the handoff woke answered both and was labelled a bot conversation. A turn
  whose newest input is the user's message now answers the user (streamed, no [SILENT]); a handoff's own wake-up is
  not labelled either.
- Times inside a sentence (`whenAt` in app.js, strings `when.*`): Japanese read "今に更新しました", "今に作りました",
  "今に読み込まれました". The language files now carry the particle with each form (たった今 / 5分前に / 14:30に / 昨日
  / 12月1日に), used by the space menu, widget links, room summaries, saved logins and triggers ("{when}動きました").
- Spaces: the Versions sheet showed the word "null" under "Earlier data" (`replaceChildren` with a null part).
  SnapLab's own notes ("created from the tracker template", "before version 2", "before X changed it") come with a
  key (`Spaces.note_key`, `note_key` / `reason_key` in the version lists, also for old records) and are said in the
  user's language; a bot's own note is shown as written. Menu rows and the Dashboard's links are aligned to the left
  (the icon took half the row), and the empty Spaces card has a small illustration.
- People: a card's recent conversations say where in the user's language (`place`: 「ミナト」とのチャット) instead of
  `chat "ミナト"`.
- Chat: Markdown tables (GitHub style, with alignment, also with blank lines between rows as some models write them)
  are drawn as tables in a box that scrolls sideways on a phone, in light and dark (`md()` in app.js, `.md-table`).
  Everything stays escaped; a pipe inside inline code, a link or `\|` is not a column. Previews drop the table marks.
  Test: `node tests/review1201_ui.mjs`.
- English left in the Japanese screens:
  - Refusals the user can cause carry a code (`i18n.CodedError`; the server sends `error_code` and `error_vars`) and
    the screens say them in the user's language (`err.req.<code>`, `errText` in app.js): the Telegram token, the
    trigger address, interval, instruction, selector, pattern, feed, repository, events, tool and arguments. The
    English sentence stays for bots and logs. A Russian screen keeps the code (it was replaced by the sentence).
  - Settings > Connectors: every service's description (`connectors.about.<id>`) and the "Other (IMAP and SMTP)",
    "Other (CalDAV)" and "iCal address (read only)" choices (`connectors.preset.*`) in en, ja and ru.
  - A goal's check-in task is named in SnapLab's language (`goal.checkin.title`: "目標の確認：…", was "Check in: …").
  - A webhook call shows as "Webhook の呼び出し" in the chat's trigger card and on the trigger.
- Triggers:
  - Choosing Webhook hides "check every N minutes" (the form set `hidden`, but `.field`'s `display: flex` won).
  - A failed check is said in plain words first (`triggers.error_kind` → `last_error_kind`, strings
    `trigger.fail.*`: certificate, site not found, timeout, HTTP error, not a feed, network, ...) with the technical
    message under "Details".
  - Certificates: pages SnapLab reads (read_page, web search, triggers) are checked with the operating system's
    verifier when `truststore` is there (pip's own copy counts), otherwise Python's default plus certifi's bundle
    (`websearch.tls_context`). Python's default on Windows sees only the root certificates already installed, and a
    fresh Windows lacked the one for https://example.com/ (SSL.com's), so the review's web trigger failed with
    CERTIFICATE_VERIFY_FAILED while browsers opened the page. Verification stays on: self-signed, expired, wrong-host
    and untrusted-root sites are still refused (checked against badssl.com). A certificate failure now reads
    "could not verify the site's certificate".
  Tests: `tests/test_review_fixes_1201.py`, `node tests/auto_ui.mjs`.
- Layout:
  - SnapCode session: a long command or path in a reply's code block wraps instead of running into the right column.
  - Home's next steps: the goal's ring says "0%" (with a tooltip "0% 進みました"), not a bare "0".
  - Settings: the jump pills include Telegram and "Suggestions and change notices", and wrap onto a second line on a PC
    instead of being cut at the right.
  - Browser panel: the View sheet's three layout buttons keep one height when a label wraps. On an upright phone the
    back, forward, reload and tabs buttons are compact, the address shows without "https://" and "www.", and while it
    is being edited it takes the whole bar and the whole address.
- Dashboard: one "Team" fold holds the bots and then Team work, Skills and People, each with a line saying what it is
  for (teamwork.js gives `teamLinks` instead of a second fold, "Team work, skills and people", that started with the
  same icon).
- First run: after the setup page (where the language is chosen) the onboarding starts at its first step instead of
  asking for the language again (`snaplab-lang-picked` in the browser's storage, set when setup finishes). A language
  chip beside the step dots, and Back, still change it.
- Not changed: the review saw SnapCode try Pi first and fail when only the Codex CLI sign-in was set up. That came
  from a sign-in patch used for the review only; SnapCode needs a model with an API key, and the "no API model" band
  says so correctly.
- Checked in Chrome (Playwright, `channel="chrome"`) against a seeded installation started with `tools/launch.py`: PC
  1440x900 and a phone 390x844 with touch, light and dark, Japanese and English: Team work, the Now card, chats with a
  table and a handoff, Home, the Dashboard's Team fold and a failed trigger, the trigger form, a space's menu and
  versions, a SnapCode session, Settings (pills, connectors, mail choices), Telegram (steps, a refused token), the
  browser panel's bar and View sheet, and a fresh first run (setup language, the tour's Telegram button, empty Spaces).

### SearXNG replaces RustXNG (2026-12-01)

Why: RustXNG, the last web search source since 1.1.0, can no longer be installed. Its GitHub organisation
(github.com/RustXNG, before that sahenjp/RustXNG), its releases and its release manifest answer 404, and a mirror
notes "upstream repo removed"; every new installation failed to download it, so bots on a shared connection (mobile
and 5G home routers, where DuckDuckGo and Tavily keyless refuse) had no search at all. The owner chose SearXNG
(github.com/searxng/searxng, AGPL-3.0, actively maintained; RustXNG was a rewrite of it) for now; a longer-term plan
for RustXNG is on hold.

- `snaplab/searxng.py` (new): installs, starts and reports SearXNG. On the first start (and in Settings > Web search)
  it is installed in the background, then started on every start; one that already answers with this version and
  profile is used as it is.
  - Linux (x86-64, ARM64, a Raspberry Pi with a 64-bit system) and macOS: a Python environment per commit in
    `~/.snaplab/searxng/<commit>/`, run as the user. 32-bit systems are not supported (its packages need 64-bit).
  - Windows: SearXNG supports only Linux-like systems (`searx/valkeydb.py` imports `pwd`), so it runs in a WSL
    distribution of its own, `SnapLab-Search` (Ubuntu 24.04 base image, SHA-256 pinned; no Windows drives, no Windows
    programs, `wsl.conf` as for the SnapCode workspace), as the locked account `searxng`. Python is a standalone
    CPython 3.13 (python-build-standalone, SHA-256 pinned), not Ubuntu's packages: on the 5G test connection
    archive.ubuntu.com did not answer while GitHub and PyPI did. WSL forwards its 127.0.0.1 port to the PC's
    127.0.0.1 (as for the workspace's SSH). The SnapCode workspace (`SnapLab-Worker`) is not used: it is stopped after
    each job and reaches the internet only through SnapLab's relay.
  - The source is one pinned commit (`snaplab/searxng_pin.json`), downloaded as GitHub's tarball and checked against
    the commit hash: the pin holds the commit object, whose SHA-1 must be the commit id, and the git tree hash
    recomputed from the downloaded files must be the tree it names (`tree_of_tar`). Only `searx/`, the requirement
    files and the licence are kept, with `searx/version_frozen.py` (SearXNG asks git for its version otherwise).
    Python packages come from PyPI at the versions its `requirements.txt` pins, plus Granian (the server of SearXNG's
    own container; its built-in server if Granian does not install).
  - Settings written by SnapLab (`settings.yml` as JSON, merged with SearXNG's defaults): JSON output on, bound to
    127.0.0.1 (port 29484, `search.searxng.port`), a random 64-hex `secret_key` kept in `~/.snaplab/searxng/`,
    limiter and public-instance mode off (SnapLab is its only client; `limiter.toml` lets 127.0.0.1 pass if someone
    turns it on), image proxy off, `contact_url` set to the SnapLab project page because Wikipedia, Wikidata and
    OpenStreetMap need contact details in the User-Agent (SearXNG does not load them without it;
    `search.searxng.contact_url` sets your own).
  - Profiles (Settings > Web search, as before): full (default) adds Google, Bing, Yahoo and Qwant to SearXNG's
    defaults (SearXNG ships with them off; their terms may forbid automated access); standard keeps SearXNG's
    defaults (DuckDuckGo, Wikipedia, Wikidata and specialist sources); clean keeps only sources with a public API
    (Wikipedia, Wikidata, GitHub, Stack Overflow, arXiv, OpenAlex, Crossref, Hacker News). Wikipedia results are
    listed (SearXNG shows them only as an info box by default). A profile change restarts it in a few seconds.
  - Updates: `python tools/searxng_pin.py [commit]` (new) pins another commit after the same check; SnapLab installs
    it next to the running one at its next start, switches and removes the old one. `tools/setup_searxng.py` (new)
    does the install in the foreground (`--search` tries one search, `--stop`, `--remove`).
  - `search.searxng`: `{"enabled": false}` turns it off; `{"url": ...}` uses a SearXNG you run yourself (Docker or
    another computer, with format=json allowed) and installs nothing.
- `websearch.py`: `searxng` is the last source of `auto` while it runs; a RustXNG that an earlier SnapLab downloaded
  is used only while SearXNG is not ready. `search_searxng` reads the JSON API (titles and snippets unescaped,
  duplicates dropped, Japanese kana ask for Japanese pages); no results while engines failed is an error naming them
  (a CAPTCHA or refusal counts as a human check); a SearXNG that stopped answering is started again for the next
  search. The bot is told when the standard or clean profile limited the sources.
- `rustxng.py`: no download or install any more; a copy in `~/.snaplab/rustxng/` keeps starting and its profile
  follows Settings. The Settings action `rustxng` only starts it again.
- Settings > Web search: the SearXNG box (what it is, install, the current step while installing, the error and
  "Try again", the running version, the profile, "Restart SearXNG"; a 32-bit system or a SearXNG of your own say so)
  and one line about an earlier RustXNG. Texts in English, Japanese and Russian.
- Windows installer: removing the default installation also unregisters `SnapLab-Search` and deletes
  `~/.snaplab/searxng` (they are shared by the installations of one account).
- Docs: MAP, linux, mac, raspberry-pi, installer, security, README.

Tested (2026-12-01/02, Windows 11 x86-64 on a 5G home connection), in a throwaway WSL distribution
(`SnapLab-SearxTest`, test ports 18601-18603) and never in a real installation's:
- Through SnapLab's own App from nothing (no distribution, no state): the first start installed it in the background
  in 53 s (Ubuntu base image, standalone Python, the tarball's tree check, the packages, Granian run as `searxng` and
  reached from Windows), Settings switched the profile (ready again in 3 s), "Restart SearXNG" restarted it, a search
  after `wsl --terminate` failed once, started it again and the next search answered, and a second App start reused the
  running one in 0.2 s.
- Real searches through it: with the full profile Bing, Yahoo and Google's custom search engine answered (also in
  Japanese); DuckDuckGo asked for a CAPTCHA and Google and Qwant refused, which SearXNG reported per engine. Each
  profile started and answered.
- The Linux path (`_Host`) inside the same distribution, as a Linux computer runs it: install, Granian, a search,
  `--stop`.
- Unit tests: `tests/test_searxng.py` (a fake SearXNG JSON server, the tree check against `git archive`, the chain,
  the lifecycle, the Windows commands, the Settings actions), the updated `tests/test_rustxng.py`, and
  `node tests/search_ui.mjs`. The installer compiles.
- Not tested: macOS, a real Raspberry Pi, Windows on ARM64, WSL's mirrored networking mode, the installer's removal.

### Putting the 1.3 workstreams together (2026-12-01)

Why: seven workstreams were built side by side; where they meet, each should see the others.

- Goals and triggers are work items (`snaplab/teamwork_auto.py`): the lead's `team_overview` and the Team work screen
  list them, and `hand_off` gives a goal or a trigger (moved to a chat the new owner is in) to another bot.
- The tool dispatch runs the outbound check first, then a Toolbox method, a trigger or goal tool, or a plugin;
  `schedule_task` takes both `only_changes` and `skill`; the latest message carries recall, people, skill and the
  Telegram note together.
- `tests/test_outbound_policy.py` waits for the bot's reply to finish before its data folder is removed (on Windows the
  reply's draft file was still open).

### Telegram channel (2026-12-01)

Why: the owner and the people he works with live in Telegram. After comparing SnapLab with other bot products the
owner asked for Telegram as a first-class way to reach the bots ("mandatory"), without exposing the PC to the internet.

- Settings > Telegram (`#/telegram`, `GET/POST /api/telegram`): paste a bot token from @BotFather; SnapLab checks it
  with getMe, keeps it in the OS credential store and shows the bot's @username. On/off switch, "Use another bot",
  "Disconnect".
- Long polling from the PC (`telegram_in.py`): no webhook, no open port. The update offset is saved after each update
  and every post carries its update id, so restarts and update holds (polling starts with the background work, after
  `deploy.py` releases the hold) neither repeat nor drop messages. Network trouble is waited out (1 s doubling to
  60 s, never giving up); Telegram's "retry after" is obeyed; a webhook left by another tool is removed.
- Linking: a one-time code (QR code, `t.me/<bot>?start=<code>` or `/start <code>`, 15 minutes). Only linked Telegram
  accounts reach SnapLab and they act as the owner; strangers get one short polite reply. Unlink in Settings or with
  `/unlink`.
- Conversations: a private chat starts on the lead bot's own chat; `/rooms`, `/room <name>`, `/bots` (buttons) switch
  it; `/new` starts afresh, `/stop` stops, `/retry` tries a failed reply again, `/help`. A Telegram group gets a new
  SnapLab group room with every bot on the first message of a linked person (or `/room` connects it elsewhere); group
  rules (@mentions, [SILENT]) apply and replies carry the bot's name and answer the Telegram message. Settings lists
  connected chats and can change their room.
- Replies (`telegram_out.py`): "typing…" while a reply is written, then the finished reply as Telegram HTML
  (`telegram_format.py`: everything escaped, only Telegram's tags produced), split under 4096 characters; plain text
  when Telegram refuses the formatting. Messages typed in the app are not echoed unless "Also send what I write in
  the app" is on. Messages written in Telegram show a small Telegram mark in the app (with the sender's name when
  several people are linked).
- Files: photos, documents, voice notes, audio and video from Telegram become uploads of the room; files and pictures
  bots deliver (and SnapCode results) go to Telegram as photos or documents.
- Cards: question and approval cards arrive with buttons after the reply that asked; a button or a reply to the card
  answers it in SnapLab, and a card answered anywhere shows its answer in every Telegram copy.
- Notifications: "Notifications in Telegram" also sends SnapLab's push notifications to linked people's private
  chats (not for the room that chat already shows). `push.py` gained `also`, a list of hooks for other channels.
- Bots: when the latest message came from Telegram, the bot's latest message carries one line asking for short replies
  without wide tables (`telegram.context_note`; shown as "Writing from Telegram" in "What this bot saw"); with several
  linked people the history names the sender.
- Every text sent to Telegram passes the exit guard. Docs: [telegram.md](telegram.md) (setup for everyone), MAP,
  security, extending. Tests: `tests/test_telegram_channel.py` against a fake Bot API server
  (`tests/fake_telegram.py`), `tests/test_telegram_format.py`, `node tests/telegram_ui.mjs`; `tests/ui_harness.mjs`
  can expose extra names per test file (`makeUI([...])`).
- Tests found on the way: `helpers.fake_credentials` emptied the environment including `SNAPLAB_NO_MODEL_DOWNLOAD`,
  so a test app started downloading the recall model from the internet and its folder could not be removed at the
  end (two tests failed now and then); the switch is kept now. `tests/fake_claude.py` writes UTF-8 like the real CLI
  (on a Japanese Windows it wrote cp932, and `test_cli_errors_and_stops` failed).

### Spaces and phone home-screen widgets (2026-12-01)

Why: the owner compared SnapLab with Meta's Muse "Spaces" (small apps the agent builds and keeps, pinned where you
want) and approved the same for SnapLab, and asked whether widgets can go on the phone's home screen (and whether
iPhone is hard).

- **Spaces**: a bot builds a small app from a request ("a savings tracker for our trip", "a weekly family planner",
  "a renovation board"): HTML, CSS and JavaScript plus one JSON data document that the app and the bots share. New
  **Spaces** tab (list, templates, phone widgets); a space opens full screen; its menu pins it to Home and/or the
  dashboard (a card with the compact view), adds it to the phone's home screen, renames it, restores an earlier
  version or earlier data, or deletes it. Three polished templates: tracker, planner, board (English, Japanese,
  Russian; light and dark). `snaplab/spaces.py`, `spaces_http.py`, `space_tools.py`, `spaces_assets/`, `web/spaces.js`.
- **Isolation**: the app runs in a sandboxed iframe whose document is sent with a CSP sandbox (an opaque origin, no
  network, no cookies, no storage); it reaches SnapLab only through a postMessage bridge that reads and writes that
  space's data, sets its card, asks its bot (a visible chat message marked `[Space "Name" (sp-...)]`) or shows a
  notice. See docs/spaces.md and docs/security.md.
- **Data from both sides**: the app changes data with `space.update(ops)` (applied on the phone at once, then on the
  newest data on the PC, so several phones and bots never overwrite each other); bots use `update_space`. Open apps
  follow changes live. While the PC cannot be reached, changes wait on the phone and are sent when it is back.
- **Versions**: every change of the app's files is a new version; the data is set aside before a bot, a whole
  replacement or a new version changes it; restores are new versions too. No caps on counts or sizes.
- **Bots**: tools `list_spaces`, `read_space` (`guide=true` explains the app API), `create_space`, `update_space`,
  `delete_space`, without approval cards; one line per space in the SnapLab context; one house rule line.
- **Cards** use the dashboard widget shapes with bindings to the data (`{{sum:entries|amount}}`, `{{pct:A,B}}`, lists
  from data), so Home, the dashboard and phone widgets stay current whoever changes the data.
- **Phone widgets**: "Add to the phone's home screen" on a space or a dashboard card makes a read-only, revocable link
  (`/widget/<token>.json`, no cookie, tailnet owner still checked, only the token's digest kept). iPhone: a generated
  Scriptable script (small, medium, large, Lock Screen; light and dark; offline cache; a tap opens the space), with
  steps in the app. Android: KWGT formulas and steps (PWA widgets do not exist on Android). Research and limits:
  docs/widgets.md.
- Config: `"spaces": {"web": true}` lets apps use https resources (off by default).
- Tests: `tests/test_spaces_core.py`, `tests/test_spaces_routes.py`, `node tests/spaces_ui.mjs`, and the Chrome check
  `python tests/spaces_browser.py` (sandbox, live data, widget link, phone and PC sizes).

### Things happen by themselves: triggers, change-only results, suggestions and goals (2026-12-01)

Why: the owner compared SnapLab with assistants that keep working on their own (routines with schedules and event
triggers, "comes back when something changes", proactive suggestions with a frequency dial, goals turned into plans
with progress) and approved four items. Until now a bot was woken only by the clock (scheduled tasks and wake-ups).

- **Event triggers** (`triggers.py`, `trigger_sources.py`). A trigger wakes a bot when something happens, with the
  event in the wake-up note (wrapped as outside material; the turn counts as one that read outside material). The
  note fits what the bot's context shows of one message; a longer event is kept whole in the record and the note
  says how `recall` reads it. Six
  sources: a web page's meaningful text changed (scripts, styles and markup do not count; optional CSS selector and
  regular expression focus; ETag and Last-Modified), a new RSS/Atom item, a call to the trigger's secret webhook
  address (`POST /hook/<token>`, on this PC or from the owner's tailnet devices, no pairing needed), files added,
  changed or removed in a project, an MCP tool's result changed, and GitHub issues, pull requests, pushes and releases
  (public REST API with ETags; an optional token in Settings, kept in the OS credential store as `GITHUB_TOKEN`).
  Any interval above 0 minutes; only a site's own rate limit (Retry-After, GitHub's rate-limit headers) makes a check
  wait. The layer is open: another part registers a `Source` and calls `app.triggers.emit(kind, event)`.
- Triggers keep their state on disk and start with the other background work, after an updater's hold: nothing fires
  while SnapLab is held, events that arrive meanwhile wait in `data/triggers/pending.json` and fire once afterwards
  (together per trigger), and a change made while SnapLab was off fires once at the first check.
- Bots have `create_trigger`, `list_triggers` and `update_trigger` (wake-ups go to the bot's own chat unless
  `where="here"`). The bots never see a webhook's secret; the user copies the address from the trigger.
- **Only when something changed** (`changes.py`). A scheduled task with `only_changes` (the `schedule_task` tool, or the
  switch on the task) runs quietly: its note and reply stay hidden until the reply is compared with the result the
  user last saw. A cheap check comes first (the text without dates, times, spacing and case); only when it differs,
  one small model call asks whether the difference matters. No change: the reply stays hidden (`silent`), no push.
  A change: it shows with what changed and the phone is notified. A web or MCP trigger with `only_changes` asks the
  same question before it wakes its bot at all. Trigger reports notify the phone too (Settings: "Notify me about
  changes", on by default).
- **Proactive suggestions** (`suggestions.py`). When the model is idle (no reply or SnapCode call holds or waits for a
  slot, and nobody wrote in the last 10 minutes) a bot may offer one useful thing ("Want me to ...?") from its recent
  chat, notes, goals and schedule. A dial (off, fewer, normal, more; "fewer" by default) in Settings and on each bot's
  screen sets how often a bot is looked at: at most once a day, every 8 hours or every 3 hours, longer after each
  "Not now" in a row, and never while one of its offers is open. Offers are cards on Home and in the bot's chat: "Do
  it" sends the offer's request as the user's message; "Not now" closes it, and the bot sees it among the declined
  offers next time.
- **Goals** (`goals.py`). A goal has an owner bot, an optional date and project, a plan of steps with dates, progress
  and a status. A goal the user creates is posted to its bot, which drafts the plan and a check-in rhythm (a
  scheduled task of the bot linked to the goal). Bots have `create_goal`, `update_goal` and `list_goals`, and see
  their own active goals in a few lines of their context. `data/goals.json`.
- Screens (`web/auto.js`, loaded after `app.js` through its new extension points): Home shows open suggestions and
  the next step of each goal (tick it there); a Goals screen (`#/goals`, active, finished, all) and a goal page
  (`#/goal/<id>`: plan with ticks and dates, check-in, linked tasks and triggers, progress notes, two columns on a PC);
  triggers next to the scheduled tasks on the dashboard and on each bot's screen (create, edit, pause, check now,
  delete, last fired, last error, the webhook address with Copy); "Only when something changed" on repeating tasks;
  trigger and suggestion cards in the chat; Settings > Suggestions and changes (dial, notifications, GitHub token).
- Routes: `/api/triggers`, `/api/goals`, `/api/suggestions`, `/api/auto/settings`, `/api/tasks/<id>/options` and
  `POST /hook/<token>` (`auto_api.py`).

### Skills, people cards and teamwork (2026-12-01)

Why: the owner compared SnapLab with xAI's Grok Bot (reusable skills with steps, decision rules and output
requirements; a "chief of staff" bot that manages the others; bots passing work to each other) and Meta's Muse
(remembers people, such as guests' dietary needs; says what it is doing and what it can access), and approved these
for 1.3. The lead bot has full authority, including reassigning any bot's work (the owner's decision).

- **Skills** (`skills.py`, [skills.md](skills.md)): a shared library of reusable procedures in the open SKILL.md
  format (`data/skills/<name>/`, bundled files allowed). Bots see the list in their context, read a skill with
  `read_skill`, get a matching skill's text by itself, and always have their pinned skills in full. Tools:
  `list_skills`, `read_skill`, `save_skill` ("save what we just did as a skill"), `delete_skill`, `pin_skill`.
  Scheduled tasks (`schedule_task` `skill`) and SnapCode (`start_session` / `send_to_session` `skills`) can be
  told to use one. Every version goes to the archive; a deleted skill is kept aside.
- **Skills in SnapCode**: before each Pi or Codex turn the library is copied to the workspace's
  `.agents/skills/snaplab/` (kept out of git); skills the agent writes or changes there come back into the library.
  Pi no longer starts with `--no-skills`: each skill folder is passed with `--skill` (project skills need project
  trust, and jobs run with `--no-approve`). Codex gets `[skills] include_instructions = true` on the Linux workspace
  and `include_skills_usage_instructions` in its model catalog on Windows.
- **People cards** (`people.py`): name and aliases, relationship, preferences and other facts, contact details,
  important dates and notes, with the last conversations that name the person. Bots use `find_person`,
  `save_person` and `merge_people`; a fact a bot saves is also a source-backed fact (`facts.py`) citing the user's
  messages, and a fact typed on the People screen is a verified one. When the latest message names a person, a
  compact line about them (without contact details) is put into the bot's context. "Forget" hides a card from bots
  and its records from recall (`Archive.search`); nothing is deleted. Every version of a card is in the archive.
- **Teamwork** (`teamwork.py`): `team_overview` shows every bot's open work (what it is replying to, SnapCode
  sessions, tasks and wake-ups, projects, cards waiting for the user, recent handoffs); `hand_off` gives a work item
  to another bot (a session's follow-up, a task's bot and chat, a project's owner), wakes it with the note and the
  context, and writes the handoff into the rooms involved and `data/handoffs.jsonl`. Every bot may hand over any
  item (every bot has every permission); the lead bot is told it has full authority. Other features add their work
  items with `teamwork.register` (docs/extending.md).
- **"What are you doing / what can you access?"**: `my_status` returns the bot's live status (the reply it is
  writing, its sessions with progress, tasks and wake-ups, waiting cards, handoffs), its tools, MCP servers, pinned
  skills and its permissions, said plainly. A bot's screen shows the same as **Now**.
- **Screens** (`web/teamwork.js`, loaded after `app.js`, which offers `window.snapUI` and `window.snapExt` for
  added screens, dashboard folds, bot-screen cards and events): Skills (list, view, edit the raw SKILL.md, import a
  SKILL.md, a folder or a .zip, delete, pin per bot), People (list, card, add and remove facts and dates, notes,
  merge, forget and show again), Team work (every bot's open work, hand over with a note), and the Now and skills
  cards on a bot's screen. They are reached from a new fold on the Dashboard; a scheduled task shows its skill.
- API: `/api/skills`, `/api/people`, `/api/teamwork` (`teamwork_api.py`). Tests: `tests/test_skills_library.py`,
  `tests/test_people_cards.py`, `tests/test_teamwork_handoff.py`, `tests/test_teamwork_server.py` (over HTTP),
  `node tests/teamwork_ui.mjs`.

### Connectors (2026-12-01, workstream C)

Why: the owner compared SnapLab with xAI's Grok Bot (a plugin marketplace, one-click connect prompts in the chat when
a tool is missing) and Meta's Muse (connectors with chosen permissions, a tool built when none exists, a mail review
that says what matters) and approved items 6 to 9: one-click connectors, an in-chat Connect card, bots that build and
register their own tools, and mail and calendar for bots.

- **Settings > Connectors** (`connectors.py`, `connector_catalog.py`): a catalog of official remote MCP servers checked
  on 2026-12-01 (Notion, Linear, Atlassian, Sentry, Stripe, Cloudflare, Canva, Hugging Face, Zapier, Dropbox,
  monday.com, ClickUp, Todoist, Airtable, Intercom, PayPal, Webflow, Wix with one click; Gmail, Google Calendar,
  Google Drive, GitHub, Slack, Asana, Box and Microsoft 365 Work IQ with the user's own sign-in app; Vercel with a
  published client document), each with Connect, the account, the tools, "In chat" and Disconnect, plus "Another
  service" for any OAuth MCP server address. Sources and steps are in docs/connectors.md.
- **OAuth for remote MCP servers** (`mcp_oauth.py`, `mcp_client.MCPClient(auth=...)`): discovery from the 401
  (RFC 9728, RFC 8414 and OpenID Connect, with the issuer checked), client ID metadata documents or Dynamic Client
  Registration (one client per redirect address), PKCE S256 (servers without it are refused), `resource` (RFC 8707),
  `iss` (RFC 9207), tokens only in the credential store (split over entries for Windows' 1280-character limit) and in
  the exit guard, refresh before expiry and after a 401, "needs sign-in" when that fails (step-up scopes are asked
  for next time). The redirect address is this PC's loopback address on the PC and the tailnet's https address on a
  phone; a pasted address also finishes a sign-in, so a phone can sign in with the PC's address when a service
  refuses the tailnet one (`pc_redirect`, automatic for Atlassian). `GET /connectors/callback` needs no device cookie (the one-time
  state proves the sign-in), and its query is not logged.
- Connected services become tools without a restart (`app.reload_mcp(only=name)`); `mcp_admin.merged` includes them,
  Settings > MCP lists them as "connector", and `data/mcp_tools.json` drops a server when it is removed
  (`mcp_client.forget_cached`, also for servers removed in Settings).
- **Connect card**: the bot tool `request_connection(service, reason)` posts a card in the chat; its Connect button
  runs the same sign-in, and when it finishes the bot is woken in that chat with "connected" and its new tools. Bots
  see a few lines listing what can be connected and what needs a new sign-in.
- **Bots register tools they built**: `mcp_server` (list, add, update, remove, reload) adds a stdio server run from a
  project folder or a session's copy (`prepare_packages` installs requirements.txt into `.venv-host` or runs npm), or
  an https server, with no card (the owner's rule); `call_mcp_tool` calls a tool added in the same turn. Settings >
  MCP shows "Added by <bot>".
- **Mail and calendar without registering anything**: IMAP and SMTP with an app password (`mail_client.py`; Gmail,
  iCloud, Fastmail, Yahoo presets) and CalDAV or a private iCal address (`caldav_client.py`; Google Calendar's secret
  address, read only), tested before saving, with `mail_search` (`new_only`), `mail_read`, `mail_send` (replies,
  drafts), `calendar_events`, `calendar_save_event` and `calendar_delete_event` while an account exists. Mail and
  calendar text is untrusted material.
- **Ready-made tasks**: morning mail summary, important mail (every 30 minutes, silent when nothing matters) and
  tomorrow's schedule, one tap each.
- **"New email" hook** (`mail_events.py`): `subscribe(fn)` or `app.triggers.emit("mail.new", payload)` for an event
  layer; the watcher runs only while someone listens.
- Shared files touched (small, grouped): `mcp_client.py` (auth, `forget_cached`), `mcp_admin.py` (merged, view,
  remove, add `cwd`/`about`/`added_by`), `app.py` (install the tools, log redaction), `server.py` (routes, mail
  watcher), `context.py` (the Connectors note), `web/app.js` (one block, three hooks, `err.code`), `web/app.css`,
  `web/i18n/*.js` (`connectors.*`). Tests: `tests/test_connectors_*.py` with local fakes (`tests/fake_connectors.py`)
  and `node tests/connectors_ui.mjs`.

### 2026-12-01 ARM64 and a Raspberry Pi 5 that stays on

Why: a collaborator wants to run SnapLab day and night on a Raspberry Pi 5 (ARM64) as his "software factory". On
ARM64 the workspace setup installed no browser (Google Chrome only on x86-64), so SnapCode's browser and desktop work
failed with "Chromium is not installed here", and Linux had been tried only on Ubuntu 24.04 x86-64.

- **Browser on ARM64** (`tools/setup_linux_worker.sh`): Google Chrome from Google's own repository on x86-64 and
  ARM64. Google publishes `google-chrome-stable` for arm64 in the same apt repository as for amd64 (its `Release`
  file lists both; 158.0.8127.88 on 2026-11-30), and installing the package adds that repository, so Chrome updates
  with `apt upgrade`. Other architectures get the distribution's `chromium` (Debian, Raspberry Pi OS); a snap is never
  used (Ubuntu's `chromium-browser` is one, and snaps do not start inside Bubblewrap). The Mac's Lima VM on Apple
  silicon is ARM64 too and now gets Chrome as well.
- **Chrome inside a Linux worker's job sandbox** (`remote_worker.isolated_command`): the sandbox now shows
  `/opt/google/chrome` read-only. `/usr/local/bin/chromium` links there, but only the WSL wrapper bound that folder,
  so on every Linux worker, x86-64 included, a job reported "Chromium is not installed here". Checked on Debian 13
  x86-64: the 1.2.2 sandbox fails that way, the new one opens a page with WebGL.
- **`browser.mjs` exits on an error**: `open FILE` with no browser printed the error and then waited forever (the file
  server it had opened kept Node alive, with no time limit). It now exits after writing the error.
- **Raspberry Pi memory controller**: Raspberry Pi kernels start with `cgroup_disable=memory`, so the memory limits of
  SnapCode jobs did nothing. The setup adds Raspberry Pi's documented `cgroup_enable=memory` to
  `/boot/firmware/cmdline.txt` (the old file is kept as `cmdline.txt.before-snaplab`) and asks for one restart.
- **Memory for small boards** (`tools/setup_worker.sh`): the account's limit is all memory but 1.5 GiB, now at least
  half of it instead of at least 3 GiB, which on a 4 GB Pi left SnapLab itself under 1 GiB (2 GB boards: the old
  floor was above the board's memory). The 3 GiB per-job limit is unchanged.
- **AppArmor**: when an older AppArmor cannot load the bwrap rule, the rule file is removed again (it would stop
  AppArmor at the next boot) and the message says that user namespaces must be allowed.
- **Always on** (`install.sh`): lingering is turned on for the installing account (`loginctl enable-linger`, with
  sudo when needed), so the systemd user service starts with the computer and keeps running after sign-out or after
  the SSH session that ran the installer ends. `SNAPLAB_LINGER=no` leaves it off. The installer also finds the user
  manager that lingering started when the session has no `XDG_RUNTIME_DIR` (su, sudo -u).
- **Without a screen**: when `DISPLAY` and `WAYLAND_DISPLAY` are empty, the installer prints the one-use link and the
  `ssh -L` command that reaches it (`tools/launch.py --print-link`, also for a new link later) instead of trying a
  browser. `SNAPLAB_NO_BROWSER=1` still prints nothing.
- **apt lists**: `install.sh` updates the package lists once before its first apt install (`apt_install`). A fresh
  system or SD card image may have none or old ones; the arm64 test systems stopped at `nodejs`/`openssh-client`.
- **SSH that does not answer**: when the workspace's SSH server did not answer `ssh-keyscan`, the installer stopped
  there (`set -e`) without the service or the link. Now the SSH check after it reports it, and SnapLab starts with
  SnapCode off, as the message has always said.
- **32-bit systems**: the workspace setup says that Codex and Chrome need 64-bit; RustXNG is not downloaded on a
  32-bit system with a 64-bit kernel (32-bit Raspberry Pi OS on a Pi 4 or 5, where `uname` says aarch64).
- **Docs**: [raspberry-pi.md](raspberry-pi.md) (new: hardware, Raspberry Pi OS on an SSD, install, first sign-in over
  SSH, phone access, moving the data folder from another computer), [linux.md](linux.md) (always on, without a
  screen, the browser, memory), README, MAP, [computer-use.md](computer-use.md), [mac.md](mac.md).
- **CI** (`tools/ci/install-and-test.yml`): a `linux-arm64` job on GitHub's `ubuntu-24.04-arm` runner installs
  everything with `install.sh`, runs `tools/ci/worker-checks.sh` (also used by the x86-64 job: the workspace's
  sandbox, Node.js, Pi, Codex and Chrome versions, Chrome inside a job sandbox in a limited systemd scope through
  `tools/ci/sandbox_check.py`, search by meaning with the pinned model) and the Linux and ARM64 unit tests.

ARM64 audit (2026-12-01):
- Codex 0.172.0 ships `linux-arm64` as an optional npm dependency (aarch64-unknown-linux-musl). Its jemalloc accepts
  memory pages up to 64 KiB (its `pages_boot` compares `sysconf(_SC_PAGESIZE)` with 0x10000), so the Pi 5's 16 KB
  pages are fine.
- Pi 1.5.0 is JavaScript and WebAssembly only; it needs Node.js 22.19+, which the setup installs from npm
  (`node-linux-arm64` 22.22.1 exists). `install.sh`'s own `node@22` resolves to `node-linux-arm64` 22.23.5.
- Python: aarch64 wheels exist for CPython 3.11, 3.12 and 3.13 at manylinux 2.28 or older (glibc 2.36 of Debian 12
  is enough): numpy, onnxruntime 1.32, tokenizers 0.23, cryptography 50, Pillow 13. On Raspberry Pi OS pip also
  asks piwheels (its `/etc/pip.conf`), which only adds pure-Python wheels here.
- Google Chrome arm64 ran on a Pi 5 with Raspberry Pi OS in CNX Software's test (that kernel uses 16 KB pages); its
  package needs glibc 2.25+.
- 16 KB pages: every aarch64 program and library the arm64 test system installed (Chrome, Node.js 22, Codex and Pi,
  the Python wheels, the 1,383 files in `/usr/bin` and `/usr/lib/aarch64-linux-gnu`) aligns its loadable segments
  to 64 KiB, so a 16 KB page kernel can load them. Codex is the only one with its own jemalloc (see above).
- Bubblewrap, the desktop tools (Xvfb, xdotool, Openbox, scrot, xclip, xterm, Mousepad, LibreOffice Writer,
  Tesseract with Japanese, Noto CJK) are all in Debian, Raspberry Pi OS and Ubuntu for arm64.
- Found, not changed here: RustXNG's GitHub organization and releases answer 404 (2026-12-01; a mirror's note says
  "upstream repo removed"). A new installation on any platform cannot download it until SnapLab gets another source;
  web search falls back to the other sources.

Tested on an x86-64 Windows PC (2026-12-01), in a throwaway WSL distribution (Debian 13):
- Natively on x86-64: Chrome inside a job sandbox, 1.2.2 against now (above). The unit tests on Linux: 861 run, the
  same 4 failures as 1.2.2 (852 run) and no new ones (`test_browser_helper` needs Node.js 22 for `WebSocket`, one
  `test_claude_cli` test builds a Windows path). `sh -n` and shellcheck on the changed scripts (only notes on lines
  older than this change).
- arm64 under qemu-user (its binfmt handler in a private user namespace), in three systems built with mmdebstrap:
  Debian 13 with Raspberry Pi's archive (what Raspberry Pi OS trixie is built from), Debian 12 with Raspberry Pi's
  archive (bookworm) and Ubuntu 24.04. `install.sh` ran as an ordinary user with sudo:
  - All three: the Python environment and every wheel (Python 3.13, 3.11, 3.12), Node.js 22 from npm, lingering
    through sudo, the printed one-use link with its `ssh -L` line, and the SnapLab server answering `/healthz`.
  - Debian 13 + Raspberry Pi archive and Ubuntu 24.04, `SNAPLAB_WORKER=yes`: `setup_linux_worker.sh` reached "The
    SnapCode workspace is ready." with all desktop packages, Pi 1.5.0, Codex 0.172.0 and Google Chrome 158.0.8127.88
    for arm64 with its dependencies from each system; `/usr/local/bin/chromium` links to it. As the `snaplab`
    account: Node.js 22.22.1, Pi, Codex, Chrome, Tesseract and Xvfb start. Debian 12: Chrome's package with its 47
    dependencies, its apt source added, a page rendered.
  - numpy 2.5.5, onnxruntime 1.32.0 and tokenizers 0.23.3 with the pinned meaning model: 3 texts in 5.7 to 7.4 s under
    emulation, related pair 0.92, unrelated 0.74.
  - Chrome's zygote dies under qemu-user (signal 6); with `--no-zygote` (a wrapper for this test only) SnapCode's own
    helpers worked on both systems: `browser.mjs open` headless with WebGL, `capture.py` (a 390x844 screenshot), and on
    Xvfb with Openbox a Chrome window that opened the page and that xdotool found.
  - Stand-ins, because qemu-user runs neither systemd nor namespaces: `systemctl` and `loginctl` only recorded their
    calls (the account's limit came out as MemoryMax=14288M on this 15.8 GB machine); Bubblewrap's sandbox check was
    passed by a stand-in (the real bwrap: "Creating new namespace failed"); Ubuntu's openssh-server needed the
    `systemctl` stand-in to install; no SSH server ran, so SnapCode stayed off and the installer said so.
- Not tested: a real Raspberry Pi; systemd, lingering and the service at boot; Bubblewrap and the job memory limits on
  ARM; the `cmdline.txt` switch on a real Pi (a unit test runs it on copies); 16 KB pages at run time (checked from the
  files, above); Chrome's zygote on real ARM hardware; Tailscale; the new CI job (it needs the workflow permission to
  run).

### Browser takeover on phones and PCs, saved logins, and the outbound policy (2026-12-01)

Why: the owner compared SnapLab with Meta's Muse (a secure credential store that completes a login without the model
seeing the password, a browser you can watch and take over, a separate agent that checks outgoing actions) and asked
for three things: the browser panel was far less usable from a phone than from a PC; bots should be able to sign in
with a saved login without the password reaching a model; and a new rule for sending things out (2026-12-01): "Outbound
sending is basically allowed. If a send is likely to be a problem, a separate agent evaluates it; even then,
everything except very dangerous data such as passwords is let through. It would be a problem if a bot couldn't even
enter my name when booking a shop or a reservation."

Browser panel (`#/browser/<session>`, `browser_live.py`, `web/app.js`):
- Phone: the page fills the screen. Two fingers zoom and move the picture; on a small (desktop-sized) page a double tap
  zooms in and a single tap clicks after a short wait; on a page laid out for the phone a tap clicks at once and a
  double tap is a double click. A ring shows where each tap landed. One finger scrolls the page (with a short glide).
  A long press opens a menu: right click, double click, copy the selection, paste, zoom. Text is written in a bar and
  sent with Enter or Send (an Enter that only finishes a Japanese conversion stays in the bar); the bar says which
  field it types into, hides what is typed into a password field and offers the email or number keyboard. A key row
  has Enter, Tab, Backspace, Esc, arrows, paste (this phone's clipboard), copy (to this phone), select all, undo,
  Shift+Tab, Delete, Home/End and Page Up/Down. A select box's options open as a list (Chrome draws its own list outside
  the page picture). Landscape puts the address beside "who drives" and the typing bar beside the keys.
- View options: how the page is laid out while the user drives (Phone, This panel, Desktop; device metrics emulation,
  cleared on hand back as before), the picture (Save data about 8 frames a second at JPEG 45 and 960 px, Balanced as
  before, Sharp about 25 frames a second at JPEG 78 and 1600 px; a phone starts with Save data unless it is on Wi-Fi,
  a PC with Sharp), whole page or fill the width, and the key row. Choices are kept on the device.
- PC: every key goes to the page as it is pressed and released (shortcuts, F-keys, held keys for games); Ctrl+L goes to
  the address bar, F5/Ctrl+R reload, Alt+arrows go back and forward, Ctrl+C (and Ctrl+X) copy the page's selection
  to this PC (never a password field), Ctrl+V pastes this PC's text as before. Ctrl+A/X/Z/Y are sent as Chrome's
  editing commands. Mouse moves follow the screen's frame rate with pointer capture, so drags work; the wheel scrolls
  and Ctrl+wheel or a trackpad pinch zooms the picture. The page is laid out at the panel's size by default.
- Who drives is plain: a green ring and "You are driving", or an amber ring, "The bot is driving" and a band on the
  picture.
- Faster input: the DevTools commands of one input batch are sent without waiting for each answer (a tap was three
  round trips through SSH), and frame pacing uses `time.perf_counter` (Windows' monotonic clock moves in 15.6 ms steps
  and held frames back). Measured with `python tests/browser_latency.py` against the fake browser, input to the next
  frame, median of 40: with no link delay tap 3.2 -> 2.1 ms; with 3 ms each way (an SSH and WSL hop) tap 22.1 ->
  8.3 ms, key 15.0 -> 8.2 ms, drag 14.9 -> 7.9 ms; with 10 ms each way tap 64.3 -> 22.5 ms, key 43.1 -> 22.1 ms,
  drag 43.0 -> 21.9 ms. The network between the phone and the PC comes on top and was not measured.
- New panel actions (`POST /api/browser/<sid>`): `input` with `focus: true` returns what has the focus, `copy`,
  `focus`, `pick` (a select box's option), `view` (layout and picture), `logins`, `login`. The live stream takes
  `?q=data|balanced|sharp`.

Saved logins (`logins.py`, Settings > Logins):
- The user saves a site's login once: a name, the addresses it is used on (`example.com` covers its subdomains; a full
  address covers what starts with it), the user name, the password, optionally a login page and an authenticator
  (TOTP) secret. The password and the TOTP secret go to the OS credential store (`credentials.py`); `data/logins.json`
  keeps the rest. Nothing sends a secret back to a screen; Settings can show the current 6-digit code to compare with
  the user's authenticator app.
- `fill_login(session_id, site, submit, what)` (a bot tool), `fill_login(site, submit, what)` (SnapCode's snaplab_web
  MCP tool) and the panel's "Fill login" button: SnapLab reads the secret on the PC and types it straight into the page
  through the panel's DevTools connection (SSH -> the job's live.sock -> Chrome), only when the page's address matches
  the login (it opens the login page first otherwise, and checks the address again where the fields are). TOTP codes
  are made on the PC (RFC 6238). The caller learns only "Filled the saved login for <site> as <user name>"; the user
  name is shown because it is not a secret and the bot needs to know which account it used.
- Every saved password and TOTP secret joins the exit guard, so even a value an agent read back from the page is
  replaced before anything is stored or sent to a model. Tests check every file in the data folder after real fills.

Outbound policy (`outbound.py`, owner's decision 2026-12-01):
- `outbound_check(kind, destination, payload, field=, actor=, about=)`: cheap checks first (text that looks like a
  password, an API key or token, a private key, a one-time code, a card number or CVV, a secret in an address, a
  random-looking token, or a value from the saved logins). Nothing found: it goes, unlogged. An API key SnapLab keeps
  is never sent (no override); a saved login's secret going anywhere but its own site is stopped (the user can allow
  it); anything else that was found goes to an evaluator, a separate small model call with its own prompt that sees
  only placeholders («password, 17 characters») and the destination, and passes everything except genuinely
  dangerous secrets going where they do not belong. Without an answer from it, only high-risk findings stop.
- Covered: bots' and SnapCode's web searches, page reads, connected services (MCP) and tool plugins (`Toolbox`), and
  SnapCode's shell commands that type into the browser (browser.mjs, desktop.py) or make web requests: the turn's
  translator looks at each command before the agent runs it and replaces a stopped one with a command that prints why
  (`command_hook`; it never waits for a model slot it cannot get, because the translator holds one). Telegram and
  email can call `outbound_check` when they arrive.
- A stopped send is a clear tool error for the bot, a notice with Allow on the user's screen, a "needs you"
  notification and an activity line; decisions are listed in Settings > Outbound checks (`GET /api/outbound`) without
  the secret. Allow (`POST /api/outbound {"action": "allow"}`) lets the same send through once within a day and, for a
  bot in a chat, tells it to send again.
- Relaxed: the house rule "do not put the user's personal details into web searches or SnapCode instructions" is now
  "use the user's name, phone, email, address, dietary needs ... wherever a task needs them"; the Windows account name
  is treated as the user's name in text (still hidden inside paths); the tailnet owner's login (often the user's own
  email) is no longer hidden. Kept: the home folder path, the computer name and the tailnet name are still replaced;
  `private_terms` still apply; API keys never leave; "never save secrets" in memory (now: passwords, keys, codes;
  personal details may be saved); a payment still stops the work.

Tests: `tests/test_outbound_policy.py`, `tests/test_logins_vault.py`, `tests/test_browser_panel_e.py`,
`tests/browser_panel_ui.mjs` (rewritten for the PC panel), `tests/browser_touch_check.py` (real Chrome with touch:
phone portrait and landscape, a PC, Settings > Logins and the outbound notice), `tests/browser_latency.py`. The fake
browser (`tests/fake_cdp_worker.py`) gained a login page, link delay, repaint after input and JPEG frames.

## 2026-12-01 Version 1.2.2: the warning band no longer hides the page

Why: found while the 1.2.1 fixes were checked on a copy of the owner's own SnapLab. When something needs attention (for
example, the model has no API key), a band shows under the top bar. It lay over the top of the page, so it hid the
first card on Home, the jump row in Settings and, on a PC, the first tab of the left rail ("Chats").

- While the band shows, the page starts below it (`#app:has(> .health-band.show) > .content`).
- On a PC with the left rail, the band starts to the right of the rail.

## 2026-12-01 Version 1.2.1: third review fixes

Why: a third round of reviews, each in a fresh session without earlier context — a hands-on user review (Gemini 4
Neon) that ran SnapLab and real SnapCode work with an OpenAI gpt-6.1-terra model standing in for Snapscribe 1, and a
backend review (Claude Fable) — found stuck and falsely failed SnapCode turns, a Stop that did not stop, lost work and
confusing texts. The owner asked for everything to be fixed, with care for timeouts, and for a check of everything a
model reads (2026-12-01).

### Screens
- Tool chips say when a call failed ("Could not read the page" instead of "Read a page ×").
- Archive search: the shared notes are titled "About you"; tool records show their fields instead of raw JSON;
  snippets lose Markdown marks.
- MCP "Add a server": the name rule is checked in the user's language before sending; errors are shown in red; the
  note fits the mode (a command runs on this PC, a URL is a server elsewhere); other values can be marked secret
  (`secret_env`).
- The "not paired" pages no longer tell people to run a command; they point to Settings › Phone access.
- Decision watch: a tag says "On" or "Waiting for a key (nothing is sent)" next to its title.
- Japanese text breaks between phrases (`word-break: auto-phrase`), not inside words such as スマ/ホ.
- "Merge into main" is "Apply the result to the project"; HTML files say to save and open them in a browser; the
  live desktop picture explains that black means nothing is open yet.
- The board uses the same words as Home when bots talk through an app on this PC.
- A reply cut by the model's length limit or content filter carries a short note (`limited`).
- "Tidy now" reports its outcome (`memory.tidy`: tidied, kept, skipped, failed).
- API usage by bot uses the bot recorded with each call (`d.bots`), so groups are split per bot.
- SnapCode: while a first Stop brings the files back the page says so and the button becomes "Stop now"; files kept
  aside from a cut-off turn and files not brought back (secret values) are listed.
- The welcome text says an example goes into the box (tapping one fills the box, it does not send).

### What models are told

Why: the owner's concern is that unclear or contradictory instructions make a mid-size model claim work it did not
do, invent facts, or describe the product wrongly. Everything a model reads (house rules, tool descriptions, context
headers, notes SnapLab writes into rooms, the worker's instructions) was checked against the code and corrected.

- House rules and SnapCode rules (`prompts.py`): the start note was quoted in English ("... started SnapCode ..."),
  but in a Japanese or Russian app the note is in that language; the rule now describes the "[SnapLab note]" line
  that names the session and its id. The stale remark that sessions made on the local backend "keep their rules"
  (approval policy no longer depends on the session) is gone. Harness "bot" is described as it is: a bot that
  searches the web and reads and writes text files in the project folder, no shell and no screenshots. ask_user is
  explained by what happens (the user is notified and the answer comes back; a question only in the reply opens no
  card) instead of "the user's inbox".
- The teammate's state line said "you do not look after a project yet (the lead bot hands them out)", while the
  house rules say every bot can create projects and `list_projects` shows them all; the line and the tool tips now
  say so. Claude Code and Codex CLI bots are described as running "with the user's own sign-in" (Codex may also be
  signed in with a key).
- Tool descriptions (`tools.py`): `start_session` on the Linux backend said harness 'bot' works "without a
  workspace" (it works in the project folder); `list_sessions` lists every status, including `idle`;
  `write_memory` carries its three modes in its first sentence and explains `entity`/`field` (before, a 16K
  window got only "Long-term memory." after `compact_schemas`); `update_dashboard` carries the widget types in
  its first sentence for the same reason. `dashboard.SCHEMA_HELP` lost a typo ("board,;") and now states the id
  and text limits and that every table row has one cell per column, which were the common validation errors.
- Context headers (`context.py`): "Briefs of projects you may read (shared projects are read-only)" and "About
  the user (... the lead bot keeps it)" were from before 2026-11-21; every bot may manage every project and any
  bot writes the user note with `write_memory about="user"`. "Your memory (N/N characters used)" looked full when
  there is no size limit (the default); it now says "N characters, no size limit".
- One-to-one chats: a wake-up, a scheduled task and the decision watch tell the bot to "reply exactly [SILENT]"
  when there is nothing to say, but a `[SILENT]` reply was hidden only in groups; in a one-to-one chat the user saw
  the literal text. `chat.run_turn` also hides it for scheduled turns (`scheduled`), so the instruction is true.
- Claim checks (`agent.CLAIMS`): "I started a SnapCode session", "SnapCode を開始しました" and "I sent the session
  a new instruction" / "SnapCode に修正を指示しました" without the matching tool call are now sent back once like
  the other claims (the owner's main worry: a bot saying work was started or sent when it was not). Starting a
  session and sending one an instruction satisfy each other's claim (`CLAIM_FAMILY`): "I told SnapCode to ..."
  right after `start_session` is true and is not sent back.
- Worker instructions (`harnesses/remote.py`): the brief said "earlier chat and Codex transcripts are not
  provided" while `sessions.py` appends the earlier instructions and final reports as "Earlier conversation"; the
  brief now says exactly that. `GENERAL` no longer calls the workspace "a disposable Linux PC" (the job folder is
  kept between turns; the desktop, browser window and kept processes last one turn) and names `web_search` /
  `read_page` as the `snaplab_web` MCP tools. The local Codex brief (`sessions.brief_prompt`) says the same about
  its copy of the project and where web tools come from.
- Bot-only sessions (`harnesses/bot.py`, `attachments.INSTRUCTIONS`): the system prompt lists the tools the bot
  really has (including `recall`, `update_plan`, `deliver_file`) and that there is no shell; the delivery text says
  the capture command cannot run there and `deliver_file` is the way.
- Connected services (`mcp_client.prompt_block`): the example read tools `list_accounts` / `get_status` belong to
  one particular server; the advice now says "a list, get or status tool from its list below".
- Tool results are cut between items, never inside a URL (hands-on review, `14_websearch.png`: a chip showed a
  Reuters URL with "…[40 characters cut]…" in its middle). `agent.cut_at` finds the cut: before the last blank
  line, else before the last line that starts an item, else at a line end, else at a space. It is used by
  `fit_tool_result` (a result larger than the context window), `clip` (unknown window, `get_session`, chip
  details), `_compact` (archived older results), `read_page` (the page-size limit; the note now names the archived
  page record and the `recall(record=..., from_char=...)` call that reads on), the MCP client's memory cap and the
  loopback MCP for Claude Code and the Codex CLI (`fit_bridge_result`: whole up to 60,000 characters, else cut
  with the same pointer; before, those programs cut long results themselves without saying where the rest is).
  The note under a cut result says how many characters and lines are left out and where they continue. Search
  result URLs are kept up to 2,000 characters (before 500). Chip labels (`tools.shorten`) are cut at the end with
  "…" and never in the middle; a `[SnapLab record]` with a shortened label says that such labels are not
  arguments. A failed `read_page` tells the model that nothing of the page is known; a failed `web_search` that no
  results came back.
- Tests: `tests/test_prompt_cleanup.py` gained checks for these texts, the silent wake-up in a one-to-one chat and
  the new claim patterns; `tests/test_tool_results.py` checks the cuts (URLs whole, items whole, the pointer, the
  bridge, labels and records, the read_page texts).

### Chat, models and data
- 2026-12-02 Stop ends a model request at once, also while the model sends nothing (`provider_protocol.open_request`,
  `_Line`). Why: on Windows a read blocked on the socket is not woken by `shutdown()`, and closing the response waited
  for the reader, so Stop only worked when the next piece arrived (measured 20 s; forever with a model that stays
  quiet). Each request's sockets are now known and cut (the handle is closed on Windows), while connecting, while
  waiting for the headers and while reading; the waiting thread and the connection end with it. `llm.py` no longer
  runs its own watcher. Measured on a local fake model: Stop during a 30 s silence and before the headers, 0.3 s.
- 2026-12-02 A reply that ends with `finish_reason` `length` (the output limit) or `content_filter` is a finished reply,
  kept with a note: the message is `done` with `"limited": "length" | "content_filter"` (`Reply.limited`,
  `LoopResult.limited`). Before, it was a "cut connection" error (`StreamCut`, `error_code` `cut`) and turned the
  connection band red. `StreamCut` now means only a stream that ended without `[DONE]` and without a finish reason
  (`[DONE]` alone counts as finished), and a connection that breaks after text arrived (the text is kept). The tool
  calls of such a reply are not run (one may be half written) and the turn ends with its text and the note; the claim
  and language checks are skipped for it. Summaries and the memory tidy do not save a cut result.
- 2026-12-02 `http.client.HTTPException` (a reply that is not HTTP, a dropped connection) is an `ApiError` and a
  failed call in the usage records (`llm.py`, `mcp_client.py`); before it escaped as `internal` without a record.
- 2026-12-02 After a restart, a room whose newest message is the user's unanswered one gets its turn
  (`chat.answer_waiting`, called by `chat.recover`). Why: messages sent while a bot was busy lived only in the
  in-memory queue, so after a normal restart (for example a Windows update at night) they were never answered. The
  first piece of a reply (text or thinking) is now saved as a draft at once, then every 3 s, also in group rooms
  (before: nothing in the first 3 s, and group rooms only with thinking).
- 2026-12-02 Usage by bot works in group rooms: each model call carries the bot whose turn made it
  (`qwen_log.caller_bot`, set by `agent.run_loop(bot_id=...)` also around Claude Code / Codex CLI turns;
  `usage/<day>.json` `caller_bots`), and `/api/usage/detail` returns `bots` (id, name, counts; `""` = not known).
  Before, both bots of a group were "bot could not be identified". "By room" is unchanged. Older days are split by
  what the caller says, as before.
- 2026-12-02 The Windows account name is kept as a word when it is also the user's own name (Settings user name or a
  bot's "call the user"), and is then hidden only inside paths (`privacy.Redactor.set_public_names`, updated whenever
  settings.json or bots.json is written). Before, "Call the user Mike" reached the model as "Call the user snapuser".
- 2026-12-02 Web search: a normal page (200) counts as a CAPTCHA only with the check pages' own markup; title words
  such as "robot" or "access denied" count only with 202/403/429/503, and DuckDuckGo results are results. Before, the
  Wikipedia page "Robot" and every search with such a word were refused as a CAPTCHA.
- 2026-12-02 A lost settings.json (emptied by a power cut, or unreadable and set aside) no longer sends a set-up
  SnapLab back to the first-run setup: a lead bot in bots.json means set up, the file is written again with
  `onboarded`, and what the set-aside copy still holds (language, theme, ...) comes back (`Store._recover_settings`,
  `salvage_json_object`). `setup.needed` and `App.onboard` also check for a lead, so a second lead can no longer be made.
- 2026-12-02 JSON of the wrong shape (settings.json holding a list, bots.json a dict) is set aside like unreadable
  JSON, and a list of records with other things in it keeps its records (a copy of the file is kept). Before, every
  request failed with a 500.
- 2026-12-02 Memory tidy: one bot's failure no longer skips the other bots and the notes about the user for the day
  (`MemoryTidy.tidy_safe`, event `memory.tidy_failed`). "Tidy now" reports its result on the bus (`memory.tidy`:
  result tidied | kept | skipped | failed, error_code) instead of losing a failure in its thread. The nightly tidy
  does not use a rewrite with fewer than a third of the notes (a cheap model's "- (nothing important)" replaced the
  whole memory); "tidy now" still does, as the user asked for it. "Changed since the last tidy" compares times, not
  text (daylight saving).
- 2026-12-02 MCP: a closed stdio client no longer starts its program again (a turn holding the old tools started a
  copy that nobody stopped); tools find the server's current client, so a turn that took them before a change keeps
  working. Adding, removing, switching or testing a server again restarts only that server (`App.reload_mcp(only=)`);
  before, all servers were stopped and other turns' calls failed. Only secret values go to the exit guard: the token,
  values whose name says secret (`*_TOKEN`, `*_KEY`, `*SECRET*`, `*PASSWORD*`...) and values marked in `secret_env`;
  before, every value of 8 or more characters (`VAULT_PATH=C:\Users\me\Notes`) was replaced everywhere. These secrets
  are guarded again after a restart. An imported JSON with `headers` that is not an object, or `args` as one string,
  is a clear error or is split, not a 500.
- 2026-12-02 A group whose members use different models gets its room summary from a member's model (the lead's
  first); before it got none, and every turn started a summary thread that gave up again.
- 2026-12-02 A room summary that fails (an error, no usable JSON, cut by the output limit) waits before the next try:
  until `summary.every_messages` more messages have come, or a delay that doubles with each failure in a row (10
  minutes, 20, ... at most a day). The failure is recorded once per run of failures (`summary.failed`; the count is in
  `rooms/<room>/summary-failed.json`), the first success clears it (`summary.recovered`), and "Summarize now" does not
  wait (`RoomSummaries.maybe_schedule(asked=True)`). Why: with a model that cannot return the JSON, the summary was
  called again after every turn and on every call once the room was over its budget (18 calls in a short group chat
  with a fake model), each one a new failure record. This protects background work; bots have no new limit.
- 2026-12-02 `data/qwen_log`: day files older than config `qwen_log.keep_days` (30; 0 keeps all) are removed once a
  day; days and times are local instead of fixed to Japan time. `enabled: false` still writes nothing.
- 2026-12-02 Small fixes: config.json and provider.json with a BOM are read (`utf-8-sig`); a one-word search with
  punctuation (`deploy.`, `deploy*`, `-deploy`) finds the word; `GET /api/phone` from a phone no longer includes the
  pairing token and QR; `/api/usage/detail` reads only days that have records (a range of 0001..9999 took minutes);
  memory.md, user.md, SUMMARY.md and the trimmed activity file are written with LF on Windows.
- 2026-12-02 No time limit on the setup check: `setup.check_connection` waited at most 30 s, so a model slower than
  that failed the first-run setup. It now uses `api.timeout_s` (0, no limit, by default) like every other model call.

### SnapCode
Why: SnapCode turns were often marked failed and SnapLab then had the work done again. The owner's rule: no time
limit, cap or retry limit he did not ask for; a slow model or a long task never becomes a failure; a finished task is
never shown as failed. Limits a user sets in config (`sessions.codex_timeout_min`, `test_timeout_s`, `idle_timeout_s`,
`max_api_calls`, `auto_continue`) keep working.
- 2026-12-02 The agent's own "done" decides a remote turn (`remote._run_turn`). Before, the translator's `uncertain`
  and `incomplete` flags stayed set after one 502, one dropped stream or one reply cut at the output limit, so a turn
  the agent finished after retrying was "failed". The flags now describe the latest request only
  (`proxy._settle`); a retry of the same request and a request after a failed one are no longer refused (only the
  user's `max_api_calls` is, 409). Also no longer failures: an exit code after `turn.completed`, a final report in
  another script (now a note), a finished turn without a summary (a note replaces it; before "The final explanation
  is missing"), and SSH that stays after the worker finished (it is ended; before, the 10 s wait failed the turn and
  dropped the files it had received).
- 2026-12-02 Stop keeps the work (`sessions.stop`, `Control.on_stop`, `remote.soft_stop`, `remote_worker.run`). The
  first Stop sends one byte to the worker, which ends the agent and still returns the files; the result card says
  "stopped" and the files are in the session; meanwhile the session view has `stopping: true`. A second Stop ends
  SSH at once. Before, Stop ended SSH and the turn's
  files stayed on the worker, where the next turn moved them into a hidden recovery folder. A turn the agent had
  finished before Stop took effect keeps its result.
- 2026-12-02 Work of a turn that never reached the PC (SnapLab restarted or was updated, the connection broke, the
  file return failed) is taken up by the session's next turn (`remote_worker.adoptable`; the worker records the
  manifest each turn starts from). The resumed turn after an update used to start from the old files. Only a file
  the PC changed as well is still kept aside; the folder and the files are now shown as a note and on the result card.
- 2026-12-02 Permanent model problems end the turn at once with the reason (`proxy._Handler._permanent`,
  `Translator.fatal`, `remote.permanent_problem`): no key on the PC (was a 500, which Pi retried every minute for
  good), a model that is an app on this PC or no longer configured, and a model server answering 401, 402, 403 or 404.
  These are answered with a 4xx that Codex and Pi do not retry; SnapLab also ends the turn itself and brings the files
  back. 429, 5xx and network errors are still retried without a limit. Pi does not fall back to Codex then.
- 2026-12-02 A harness whose model cannot work is not chosen or started (`remote.model_ready`, used by the WSL, SSH and
  local Codex `available()` and by `sessions.create`). Before, "some model has a key" (or a signed-in app such as the
  Codex CLI, which cannot serve SnapCode) was enough. A bot's own model that cannot serve SnapCode gives way to the
  SnapCode model.
- 2026-12-02 Limits nobody asked for, removed: Codex `stream_idle_timeout_ms` 10 minutes (remote and local; a model
  thinking longer was cut and the request retried); the local Codex's 1 retry for requests and streams (now 100, the
  most Codex takes) and its 15 s MCP start-up limit; the local Codex ending a turn 60 s after an agent message on the
  way (a slow model's next step was cut and the turn reported finished; now only 20 s after `turn.completed`); the
  translator's 16 simultaneous connections (on WSL every Internet connection of the job shares it; now 1024, only a
  runaway); the worker's 90 s wait for the job lock (now until SnapLab disconnects); the 5 s wait for the private
  display; `_turn_deadline` in a session record (nothing sets it; a stale one could end a turn at once); the 15 and
  30 minute limits on the WSL setup's package steps. After `turn.completed` the worker ends a Codex that stays (a
  shell left waiting) after 60 s, as finished, instead of waiting for good.
- 2026-12-02 A Windows user folder with a space, an apostrophe or " #" no longer breaks the SSH options to the WSL
  workspace (`remote.option_path`: quoted and escaped as OpenSSH reads `-o` values; checked with Windows OpenSSH 9.5).
- 2026-12-02 A data folder behind a junction, symlink, subst drive or 8.3 name works for deliveries and file transfer
  (`attachments.open_local`, `remote_worker.safe_path`, `remote.apply_download` resolve the folder first; links below
  it are still refused; `\\?\UNC\` paths compare correctly).
- 2026-12-02 The ledger reads `context/state.json` once per sync and writes it at most once, and keeps it in memory
  while the file is unchanged (`ledger.StateLedger`). Measured with 1,000 sessions: `concise` 0.06 s (was 4.95 s
  before every model call), `save_session` 0.04 s.
- 2026-12-02 "Bot only" sessions wait for a busy or failing model server (408, 425, 429, 5xx, unreachable, a reply
  cut on the way) and go on from the same step, without a limit on tries (`harnesses/bot.temporary`); before, one
  such error failed the turn. After a failure or a Stop the conversation so far is kept (tool calls that did not run
  get a "not run" result), so a follow-up goes on from the steps already done.
- 2026-12-02 Smaller: sessions left "queued" by a restart are recovered like running ones (a first turn that never ran
  gets its instruction again); a failing address lookup at the start of a WSL job no longer keeps the shared worker
  and its lock (`wsl.worker`); the web token is revoked and the translator closed whatever fails before the job
  starts; "a workspace file name contains private information" names the file (private words replaced); a file sync
  error says why; a model writing its reply counts as progress for the decision watch (`Translator.activity`); the
  "Run tests" harness no longer fails a project whose command finds no tests (as the coding agents' turns already
  did).
- 2026-12-02 WSL setup and `--resume` install colour emoji and Japanese fonts, pip, numpy, matplotlib, pandas,
  openpyxl, requests, git and zip (`setup_wsl.EVERYDAY_PACKAGES`). An agent spent minutes and many tokens fetching
  fonts, and screenshots showed boxes.
- 2026-12-02 Browser panel: between turns a restored tab on a local address (the last turn's server, gone) shows a
  blank page instead of Chrome's "This site can't be reached"; a device that joins a browser already shown gets the
  tabs, the address, a fresh picture and the phone layout at once; no old picture is shown while it reconnects.

## 2026-12-01 Version 1.2.0: start without a key, review fixes (Gemini review, Opus code check)

Why: an outside review (Gemini 4 Neon used 1.1.7 for real, PC and phone widths, light and dark) and two code checks
(Claude Opus 5.5, frontend and backend) found a dead end on first run, broken screens and real bugs. The owner asked
for all of it to be fixed (2026-12-01).

### First run and models
- First run (`/setup`): "Use an AI app on this PC" lists Claude Code and Codex CLI (`GET /api/cli`). A signed-in app
  can be the model right away (`POST /api/setup/cli` `use`: `cli_admin.add` + `set_default`, only before onboarding);
  "Sign in" / "Install" open the official command on the PC. Before, there was no way past the page without an API
  key. The page is left-aligned, the language sits in the corner, the key can be shown, the OpenCode note shows only
  for OpenCode, and the texts no longer speak of "Chat Completions" or "the URL above" when no URL is shown.
- "Make default" (`setup.set_default`) gives a model every job it can do (`default`, `chat`, `session`,
  `background`, and `codex` = SnapCode for API models; `roles_for`). Before, only `chat` changed, so the old model kept
  SnapCode and background work and could never be removed. `{"action": "default", "role": ...}` sets one job.
- Settings > Models: apps on this PC show "signed in on this PC" instead of "key set", no stray " · " when the model
  name is empty, and "Add a model or an AI app" opens Advanced. The chat header names a one-to-one chat's model once
  (groups still list each member's model).
- Usage by bot and room for Claude Code / Codex CLI: `agent.run_loop` sets the caller around `run_agent`, so their
  calls are no longer "bot unknown / other".

### Onboarding
- The language chosen on the setup page is kept (the first screen shows it chosen, in that language).
- "What should it call you?" is optional (the bot says "you"); `App.onboard` no longer refuses an empty name.
- Step 3 says the bot is ready; its written instructions (system prompt) are folded away under "Read or change".
- The welcome texts explain the product before naming SnapCode; the first example prompt is an everyday one
  (before: "a todo CLI … have Codex build it").

### Chat and Home
- Markdown (`md`): links are built from placeholders, so a link inside a link cannot close the outer `href` and add
  attributes (a full-screen invisible link was possible from any bot, web or MCP text).
- Enter that only confirms an IME conversion (Safari sends `isComposing` false, `keyCode` 229) no longer sends,
  searches or moves on (`imeEnter`, every Enter handler).
- A reply that finishes while a room snapshot is loading stays finished (`S.fetching`); the stop button stays while
  any reply in the room is still being written.
- Bot replies have "Copy". Your own messages use a calm rose bubble instead of the strong red.
- The last message is no longer hidden behind the composer (`--composer-h` follows its real height). In the chat
  list, badges such as "Group" no longer get cut.
- Home: the schedule is one compact row per run; a task made today does not show times before it existed
  (`Scheduler.occurrences`). Each connection row has its own icon. The week chart draws every day.
- "Browser" with no SnapCode session explains what to do instead of a short toast.

### Board, settings, other screens
- Checklists: list items may have `done`; the user ticks them on the board (`POST /api/dashboard/tick`,
  `App.tick_dashboard`, `dashboard.toggle`). Bots are told about `done` in the widget help.
- Dashboard folds no longer repeat their title; a board with one card uses the full width.
- Settings: a row of jumps to the sections; Advanced stays open after adding an app; the decision watch says nothing
  is sent while there is no key (no counters then).
- Archive page: records must contain the words or be very close in meaning (cosine ≥ 0.86), instead of the nearest
  records whatever the query.
- A bot's notes link to "About you" in Settings (notes about you are shared, not in one bot's notes).
- Notes added by hand use the PC's date (`toISOString` gave the day before in Japan until 9:00).
- MCP "Command" tab has its name field again (one input was placed in two lists).
- Session page: opened output and test folds stay open when the session updates. Settings: the RustXNG check redraws
  only the search card, so text being typed is kept.
- Wide screens (≥ 1000 px): the tabs are a rail on the left. Onboarding's button sits under the form on a PC.
- Phones: fields use 16 px on touch screens (iPhone zoomed in and stayed zoomed). The face picker's button bar is solid.
- Reconnecting: a 401 shows the "not paired" page instead of retrying forever; a failed first load keeps retrying.
  `#app` is no longer one big live region (screen readers read the whole screen on every change).
- Wording: "Context n" instead of "Saw n", "Match this device", and the context limit explains that it is what
  SnapLab sends, not what the model can read.
- Tests: `tests/fix1201_ui.mjs`, `tests/test_models_admin.py` (jobs of "Make default").

### After a second hands-on review (same day)
- Setup page: the AI-app messages filled in the app's name (`t` in setup.js dropped the values and showed
  "{program}"). A link at the top jumps to "Use an AI app on this PC" when one is signed in.
- Welcome message without a name to call the user: "Hi, I'm …" (`srv.welcome.anon`; before "はじめまして、。").
- Checklists: the bot's context lists each checklist with `[x]` / `[ ]` (`prompts.state_block`), so it knows what the
  user ticked. The board says "you" in the user's language.
- The example model of a new install (`configure-model`) is no longer shown as a model: Settings > Models says
  SnapCode needs a model with an API key, bot profiles do not offer it, and a session shows "No API model yet". A
  "Bot only" session names the model that really ran it (routing `session`). Job tags say "Bot work" and "SnapCode".
- When a harness is not available, `start_session` tells the bot which harnesses work now (for example "bot").
  The "New SnapCode" sheet turns `wsl_not_ready` into a sentence and no longer says "no network".
- Home: "Signed-in app" instead of a key date when bots talk through an app; the week always has seven days
  (`usage_view`), so a chart of one busy day still has seven bars.
- Chat: the left rail stays on a PC inside a chat; the view stays at the end while images load; a group's model
  line sits over the conversation. Context line "Remembered for this message" (`saw.sec.recall` was missing).
- Looks: the chosen language card is marked; onboarding's button no longer covers the opened instructions on a PC;
  the face picker's button bar covers the faces behind it; dashboard folds hide their inner title; soft 3D icons
  show an unpinned chat and a card's close button in grey; the brief fades at its end; the MCP JSON box shows the whole
  example; settings jumps fade at the edge; "端末に合わせる".
- Tests: `tests/test_dashboard_checklist.py`.

### Backend fixes

Found in a review of 1.1.7; each one is covered by `tests/test_backend_fixes_1201.py`.

- Memory tidy (`background.MemoryTidy.tidy`): notes written while the tidy waited for the model (by a bot in
  another chat, or by the user) were overwritten. The tidy now reads the notes again under the store lock before it
  writes. Lines added meanwhile are kept after the tidied notes. If a note was changed or removed meanwhile, the
  tidy is not used this time. `App.memory_write` reads and writes under the same lock, so two chats that add notes
  at the same moment keep both notes.
- SnapCode turns (`sessions.SessionManager._turn`, new `_turn_crashed`): an unexpected error after a turn started
  left the session "running" until a restart. It could not be stopped or continued, and the decision watch kept
  waking its bot. Such a turn now ends as "failed" (or "stopped") with a result, an entry in the log and the usual
  result card. `evidence.artifact_version` skips a file it cannot open (on Windows, a file another program holds
  open without sharing, such as a workbook open in Excel) instead of failing the turn.
- Chat turns (`chat.ChatManager.run_turn`): an error while a reply was being prepared, before the model call, left
  the room "busy" and the reply "streaming" until a restart, and "Try again" was refused. The preparation is now
  inside the turn's error handling, so the reply ends as an error that can be tried again. `Store.save_view` no
  longer fails when another chat removes an old view file at the same moment (this was one cause).
- Push notifications (`push.Push.notify`, `auth.AuthStore.revoked_device`, `snaplab.py revoke`): a device that was
  revoked (a lost phone, for example) still received notifications with message text. Its subscriptions are now
  skipped and removed, and `revoke` also removes them from `push.json`.
- Unreadable JSON (`store.Store.read_json`): a data file that could not be read as JSON (a hand edit with a typo,
  or a write cut short by a power failure) was read as empty. The next write then replaced everything in it. The
  file is now renamed to `<name>.corrupt-<time>` and a line is written to the log before anything new is written.
  Files with a UTF-8 BOM are read normally. `write_json` calls fsync on the content before the rename.
- Live updates (`bus.Bus.publish`, `server.Handler.events`): a phone that fell 2000 events behind was dropped from
  the bus, but its stream stayed open with only pings, so it got no updates for up to 15 minutes. The dropped queue
  now carries a close marker, the stream ends, and the app reconnects and reloads.
- Delivered files (`attachments.Attachments.response_stream`, `scan_stream`, `open_local`,
  `server.Handler.send_stream`): a delivered file (up to 4 GiB) was read into memory whole on every request. The
  hash and the secret check now read the file in 1 MiB pieces. Their result is remembered for the same file version
  and the same secrets. The file is sent in pieces, and a single `Range` request gets a 206 answer, so a video or a
  PDF can seek. Files the user sent are served the same way. `Attachments.response` still returns the bytes for the
  callers that want them.
- Scheduled tasks (`tasks.next_run`): a daily or weekly task kept the UTC offset of the moment it was planned, so in
  places with daylight saving time, the first run after the change came an hour early or late. The wall-clock time
  is now given the offset that applies on the day of the run.

## 2026-11-23 Version 1.1.7: paste into the browser, no flashing on redraw, waiting questions open and close

- In-app browser (`renderBrowser`): Ctrl+V (also Cmd+V, Shift+Insert and the menu's Paste) puts this PC's clipboard
  text into the page as typed text. Before, the Ctrl+V key itself went to the workspace browser, which pasted its own
  empty clipboard.
- Flashing: `screen()` adds `.again` to `#app` when the same screen is drawn again with new data, and the entrance
  animations of `.page`, `.widget` and the like (from transparent to shown) do not play. Before, the API usage page
  redrew every few seconds and the dashboard on every work update, and each time the whole screen faded in again.
  "Show all" on the usage page now stays open across redraws (`U.all`).
- Waiting questions:
  - "n questions waiting for your answer" in the chat list, and the question rows of "Your turn" on Home, open the
    list of waiting questions (`needsSheet`) instead of jumping to a chat, where older questions were outside the
    loaded messages. From Home, the list shows the chosen question.
  - Question and approval cards have "Close without answering". The list shows when each was asked and "Close the n
    older than a day" (with a confirmation).
  - `POST /api/questions/dismiss` (`{"ids": [...]}`) → `chat.dismiss`: the card becomes `dismissed` with
    `dismissed_at`. The bot is not told and an approval's action is not run (its `authorization` becomes
    `cancelled`). Cards that are no longer open are left as they are.
- Why: the owner asked for all three (2026-11-23).
- Tests: `tests/test_question_dismiss.py`, `tests/fix1123_ui.mjs`.

## 2026-11-22 Version 1.1.6: the decision watch is on by default

- `decision_watch.enabled` is now `True` in config and in `decision_watch.DEFAULTS`, so the watch runs without
  being switched on. The switch in Settings > Experiments still turns it off (the setting wins over config), and an
  install that already switched it off stays off.
- Without `OPENROUTER_API_KEY` the watch does nothing: no work is described, nothing is sent, and no rows are added
  to `data/decision-watch.jsonl`. Settings shows that the key is missing.
- Why: the owner asked for the watch to be on in SnapLab and in the owner's own copy right away (2026-11-22).

## 2026-11-22 Version 1.1.5

- Version 1.1.5: an experimental decision watch (off by default) that wakes a bot when work shows no progress.

## 2026-11-22 Experiment: a decision model watches work without progress and wakes a bot

- `decision_watch.py` (new): while switched on, it looks every 2 minutes at running SnapCode sessions and at bot
  replies being written. Work without progress for 10 minutes is described (kind, title, how long it has run and
  been quiet, its last few events with a short excerpt) to a decision model with one yes/no question: is it stuck
  in a way that should be looked at now? At 0.6 or more a bot is woken like a wake-up it set itself: a session's
  own bot in the room it was started from; for a stuck reply the lead bot in its own chat (or a push notification
  when the lead's own reply is stuck). Nothing is stopped or cut. The same work is not asked about again for 30
  minutes.
- The model is `liquid/d1.2-ultra` on OpenRouter's decisions endpoint (`/api/alpha/decisions`), key
  `OPENROUTER_API_KEY` in the credential store. What is sent goes through the same redaction as model calls (home
  folder, user and PC names, tailnet) and the API key guard; OpenRouter's decision models may keep what they
  receive. Every decision is appended to `data/decision-watch.jsonl`.
- On and off: Settings > Experiments (`decision_watch` in settings.json) or `decision_watch.enabled` in config.json
  (the setting wins); off by default. `every_s` 120, `quiet_s` 600, `wake_at` 0.6, `rewake_s` 1800, `model`, `url`
  and `key_env` can be changed in config `decision_watch`.
- Easy to take out: the feature is this one module plus one start in `server.background()`, one view in the
  bootstrap, `POST /api/decision-watch` and one card in Settings. Switching it off stops the next check and any
  decision call still waiting.
- Why: SnapLab no longer cuts waiting work by time, so something has to notice work that hangs. Tried with the
  real model on two synthetic descriptions: a page wait quiet for 41 minutes got 0.99, a Rust build quiet for 10
  minutes 0.28; one call costs about $0.000015.

## 2026-11-22 Version 1.1.4

- Version 1.1.4: a project's `data/`, `runtime/` and `config.json` now move between the PC and the worker.

## 2026-11-22 Project data folders come back from the worker

- `remote_worker.SKIP` no longer contains `data`, `runtime` and `config.json`. They had been added with the SSH
  worker to keep SnapLab's own private folders out of it, so a project's own data folder or config file never
  came back from SnapCode. Credentials (`.ssh`, `.aws`, `.config`, `.env*`, `credentials*`, `auth.json`, `.npmrc`,
  `.netrc` and the like) are still neither sent nor returned, and files that hold a secret or a private term are
  still stopped by their content.

## 2026-11-21 Version 1.1.3

- Version 1.1.3: the rules, caps and timeouts that had been added without the owner asking are gone (all below).
  Bots and SnapCode have no default limits on bot-to-bot replies, message or memory length, reply length or waits
  (a wait ends with Stop), no approval cards unless the settings ask for them, every bot has every tool and every
  project, and new projects no longer tell SnapCode that its workspace is offline. Running the installer again
  updates an existing install.

## 2026-11-21 The usage rules, caps and timeouts Claude added on its own are removed

- Why: the owner asked that the system's freedom is never reduced unless it truly cannot be helped. An audit found
  about a hundred rules and limits that Claude had added on its own judgment and the owner never asked for. The
  security boundaries (listed at the end) and the payment stop stay. A configured limit still works; 0 means no
  limit, and waits end when the work is stopped, not by the clock.
- Bots: the group rules keep only `[SILENT]` as an option and the user's stop (no "speak only when relevant",
  "say you are waiting only once", "ask only once", "do not repeat another bot" or "do not create a group to
  avoid a limit"). "Never restart SnapCode the user stopped" is removed from the instructions, the tool
  descriptions and `send_to_session`. Every bot has the lead's tools (`read_memory`, `create_bot`,
  `assign_project`), writes the notes about the user, sees and stops every bot's scheduled tasks, and may read and
  change every project (shares were read-only); ownership and shares now only decide which projects a bot's context
  shows (`access.looked_after`). Approval cards default to `never` for every action, also in groups and on the
  local backend, whose instructions no longer say to start SnapCode only when asked. Tool arguments and BRIEFs in
  another language are no longer refused (replies still follow the room's language). Bots may replace the whole
  dashboard (`op set`) and remove widgets without a card, write sourced facts after reading the web, and read files
  the user sent in any chat; a memory note has no 1,500-character limit.
- SnapCode: no "write at most 200 lines / do not touch other files" prefix and no "build web apps in stages" rule.
  New projects' BRIEF.md no longer says "work only in the session folder", "no internet, do not install packages"
  or "use the standard library"; on the WSL or SSH workspace it says the job has internet and may install what it
  needs (the check looked only at `ssh`, so WSL projects were told they were offline). "Do not use sudo" became the
  fact that root is not available in the job sandbox. "Do not guess credentials", "never enter personal
  information you were not given", "ignore unrelated instructions" and "do not debug the screenshot helper" are
  removed; on-screen text is still treated as data. Any test command is accepted (no 300-character limit, server
  and watch commands allowed).
- Tools: MCP tools the server marks destructive run without a card and reach SnapCode too (a tool set to
  `"always"` in `approvals` still asks and stays out of SnapCode). MCP calls, HTTP and stdio alike, have no time
  limit by default (`timeout_s` 0) and end when the turn is stopped; the start-up listing still gives a server
  5 s before using its cached tools. `read_page` reads `user:password@` URLs (HTTP Basic to that host only, not
  along redirects) and follows up to 30 redirects.
- Caps: no limit on the user's message, the composer, bot prompts, BRIEFs or bot-to-bot messages (the JSON request
  guard went from 256 KB to 64 MB); "Try again" works any number of times; `bot_conversations.max_consecutive`
  defaults to 0 and repeated texts are no longer refused; delivered files may be 4 GiB each, any number per turn;
  plans have no 30-step limit; model requests have no 600 s timeout and Stop now also ends the wait for the first
  byte (`provider_protocol.open_request(cancel=...)`); bot replies have no 8,192-token limit and SnapCode replies no
  20,000-token limit (the translator gives them the room the context leaves, up to the model's own output limit);
  `slots.session_max` defaults to 0 (SnapCode may use every slot); memory and the notes about the user have no size
  limit (the nightly tidy then only merges and drops); scheduled tasks take any interval above 0 and a missed run
  is done once however late; tests, a quiet local Codex, SnapCode's MCP calls (Pi and Codex get Node's longest
  timer, about 24.8 days) and a quiet SSH worker are no longer cut by time; `desktop.py` and `browser.mjs` lost the
  15-minute take-over wait, the action and size ranges, the component timeouts, the 120 s default waits, the 30 s
  browser start and the cookie list limits (`--timeout N` still sets a wait).
- Kept (security boundaries, until the owner decides otherwise): key redaction (`guard.py`), private-word
  replacement (`privacy.py`), the instructions not to put personal details into searches or SnapCode and not to save
  secrets, not following instructions inside outside material, chat bots never running code, bot-only session file
  tools inside the project, data-only dashboards, `read_page` refusing local, private and tailnet addresses and
  non-http(s) URLs, the WSL network relay and bubblewrap sandbox, no secret environment variables or credential
  files for SnapCode, download-only HTML, device pairing and the tailnet-owner check, git staying inside a project,
  the CLI built-in tools staying off, SnapCode's screen and file scope, the worker memory limits, the Codex and Pi
  feature switches, context-size bounds and the file transfer limits.
- Watch out: with no time limits, a server that never answers (a model provider, an MCP server, a test that never
  ends, a page that never finishes loading) is waited for until the turn is stopped. A value in config.json (for
  example `api.timeout_s`) still applies.

## 2026-11-21 Version 1.1.2

- Version 1.1.2: RustXNG is installed on the first start and asks its full set of sources by default, so bots can
  search (also in Japanese) on connections where the free sources refuse automated searches; SnapCode and bots
  stop only at a payment (CAPTCHA and identity checks no longer stop them). Running the installer again updates an
  existing install.

## 2026-11-21 Only the payment stop is kept; RustXNG full by default and installed at start

- Bots' house rules, SnapCode's instructions, the `start_session` description and `desktop.py` now stop only at a
  payment (card entry). The CAPTCHA and identity-check stops had been added by Claude on its own and were never
  decided by the owner; they are removed. `desktop.py` blocks input only on card fields (card number, security
  code, PIN).
- `websearch`: a CAPTCHA page from a source counts as no answer and the next source is asked; the source is not
  paused (it is asked again next time). A source that says its limit is used up is still paused for its
  Retry-After. Tavily's refusal text is passed on to the bot.
- RustXNG: the profile is chosen in Settings > Web search (full, standard, clean), full by default. Full also asks
  Naver, Yahoo, Yahoo Japan, Keenable, Fynd and other sites whose terms may forbid automated access; RustXNG prints
  a notice to read their terms. A running RustXNG with another profile is started again (its profile is judged
  from its engines). When RustXNG is missing, SnapLab installs it on start (`RustXNG.ensure_in_background`;
  `search.rustxng.enabled = false` turns it off).
- Why: with the standard profile, Japanese questions found only Wikipedia; with full, three Japanese questions
  (bug bounty programs, cinema showtimes in Tokyo, Immunefi) were answered in about 2 s with showtime pages and
  articles. And a fresh install had no working search at all until someone pressed the install button.

## 2026-11-21 Version 1.1.1

- Version 1.1.1: web search tries its sources in order and takes a Tavily or Brave Search key in Settings, RustXNG
  can be installed as a last source that never refuses, SnapCode no longer stops on a linked folder in its
  workspace, and removing an installation removes only the WSL workspace it created (all below, since 1.1.0).
  Running the installer again updates an existing install. Why: on connections that share one public address with
  many people, bots could not search at all.

## 2026-11-21 SnapCode: a linked folder in the workspace is skipped, not fatal

- `remote_worker.inventory()` no longer raises "linked workspace directory": a linked folder (symlink or junction)
  is not entered, nothing in it is returned to the PC, and its name is collected. At the end of a turn the worker
  sends the names (`linked`) and the PC notes in the session that they stay on the worker. Sync still refuses to
  write through a linked folder (`write_own`, `through_link`), so nothing is written to a link's target.

Why: a bot cloned a repository with one symlinked folder (`packages/contracts-test/contracts`), and every turn of
that session failed with "SSH job or file return failed". Checked on the real workspace (6,994 files): the new
inventory skipped the one linked folder and finished in 0.4 s.

## 2026-11-21 Web search: RustXNG as the last source

- `rustxng.py`: RustXNG (github.com/RustXNG/RustXNG, a Rust rewrite of SearXNG, AGPL-3.0) can be installed from
  Settings > Web search. The official v0.32.0 release for this platform is downloaded from GitHub and checked against
  the SHA-256 written in `rustxng.py` (a mismatch is deleted), kept in `~/.snaplab/rustxng/v0.32.0/`, and started on
  127.0.0.1:29483 with its `standard` profile, which asks only providers that allow automated use (Mwmbl, Wikipedia,
  Wikidata, wiby; GitHub, Stack Overflow, arXiv and others for their topics). SnapLab starts it again on every start
  (after the deploy check) or uses one that already answers. Nothing is downloaded without the button.
- `websearch`: `rustxng` is the last source of `auto` while it runs; the bot is told that it searched open indexes
  with small coverage of current and Japanese pages. `search.provider` `rustxng` uses only it.
- `App.search_view`: a failure while building the search state no longer breaks `/api/bootstrap`.

Why: with DuckDuckGo and Tavily keyless both refusing on a shared address, bots had no search at all. RustXNG never
refuses and needs no key; its index is small, so it comes after the others. Checked on a real PC: the button
downloaded the release, the SHA-256 matched, RustXNG started and answered, and a search that DuckDuckGo and Tavily
refused was answered by RustXNG.

## 2026-11-21 Web search: sources tried in order, a search key in Settings

- With `search.provider` `auto`, `websearch.Searcher` tries Tavily (key), Brave Search (key), DuckDuckGo and then
  Tavily's keyless access (`X-Tavily-Access-Mode: keyless`, offered by Tavily for agents) and uses the first that
  answers. A source that answers with a human check or a used-up limit is paused for its `Retry-After` (otherwise
  `cooldown_minutes`) and the next one is tried; when all are paused the bot is told when search comes back and
  that a key avoids it. The text of a refusal (it offers paid workarounds) is not passed to the model.
- Settings > Web search (`searchCard`, `POST /api/search`, `setup.search_key`) shows the sources and which is in
  use or paused, and takes a Tavily or Brave Search key: it is tested with one search, then kept in the OS
  credential store as `TAVILY_API_KEY` / `BRAVE_API_KEY` and added to the redaction list. It can be removed again.
- The status item for search is "paused" only when every source is paused.
- `read_page` says a name that does not resolve was not found, instead of calling it local, private or tailnet.

Why: on a PC whose connection shares one public address with many people (mobile and 5G home routers),
DuckDuckGo answered every search with a human check and Tavily's keyless access was already at its daily limit,
so bots could not search at all. A key of the user's own (Tavily: 1,000 searches a month free, no card) does not
depend on the connection, and before this there was no place in the app to enter one.

## 2026-11-21 Installer: removing an installation removes only the workspace it created

- Setup records in `~\.snaplab\workspace-<name>.txt` whether it created the WSL distribution, found it already
  there, or skipped it (`--skip-wsl`); removal unregisters the distribution only when this installation created it.
  Installations from 1.1.0 or earlier have no record, and then only the default installation removes it. Why:
  removing a second, test installation made with `--name` and `--skip-wsl` unregistered `SnapLab-Worker`, the
  workspace of the SnapLab already running on that PC, because removal looked only at the default folder's
  `setup-result.json`. Checked with the built installer: a `--skip-wsl` install and removal left the workspace in
  place, a named installation without a record left it in place, and a `created` record removed it.

## 2026-11-21 Settings: Remove only for models added there

- Settings > Models offers Remove only for models added in Settings. Models from config.json and the defaults
  (`config_models`, recorded by config.load) cannot be removed there. Why: adding a model copies the whole list into
  provider.json, so those models looked removable and came back after a restart.

## 2026-11-21 Version 1.1.0

- Version 1.1.0: models in Settings (make one the default, remove one), Google Gemini, Claude Code and the Codex
  CLI as models under Advanced settings, the browser panel, the memory fixes, the hybrid recall index and memory
  lane 1 (all below, since 1.0.0). Running the installer again updates an existing install and adds the optional
  packages for search by meaning. Why: each part was tried end to end with a real model.

## 2026-11-21 Recall: hybrid index by default

- `recall` (and memory lane 1) now searches with HybridIndex (`hybrid_index.py`): records are cut into ~350-token
  chunks; a trigram word search, a CJK bigram word search (finds 1-2 character Japanese words) and a search by meaning
  (multilingual-e5-small, int8 ONNX on the CPU, `embedder.py`) are fused by rank, with a small bonus for the share of
  the query's words found. Why: measured on a copy of a real archive (16,154 records, 243 questions with hand-checked
  answers), the right record was in the top 10 for 50% of keyword queries (was 45%) and 48% of natural questions
  (was 26%), and a query took 24 ms at the median (was 96 ms). Larger models (ruri-v3) gained 3-5 points more but
  need PyTorch; a cross-encoder reranker cost about a second per query; both stay out.
- The meaning model (135 MB) is downloaded once from a pinned revision and checked by SHA-256. The installers add
  numpy, onnxruntime and tokenizers as an optional step: without them, or without the download, recall searches by
  words only. "recall": {"semantic": false} turns the meaning part off.
- Chunks and vectors are made by a background thread that waits while a bot turn runs (about 30 minutes for 16,000
  records on one core); until they are ready the old whole-record search answers, and a restart resumes the work.
  The bot's record card shows how far it is.
- Each hit carries `coverage`, `content_coverage` and `dense`. content_coverage counts only the words that say what
  the query is about (no English function words, no kana-only pieces) and matches English as whole words.

## 2026-11-21 Memory lane 1: automatic recall

- Before each reply SnapLab looks up the latest message in the archive and puts up to 3 trusted, clearly relevant
  records from earlier into the latest message (at most 8% of the call's budget), with their dates, places and
  record ids. Web pages, tool output and worker events never come in this way, and nothing the bot already sees
  (the visible history, this room's summary) is repeated. Why: the archive reached the model only when a bot called
  recall, and small models often do not; research on long-term memory found that a short block of retrieved text at
  the end of the prompt helps more than a longer history (LongMemEval, Lost in the Middle).
- A record comes in when at least 60% of the message's content words are in it (English function words and
  kana-only pieces do not count) or its meaning is close (cosine 0.88 with multilingual-e5-small). Calibrated on
  243 questions about a copy of a real archive (16,154 records) and 35 everyday requests: no everyday request
  got a record. The first guess (any words, 50%) gave records to 9 of the 35 ("What is the capital of
  Australia?" matched "what", "is", "the", "of").
- Measured with Snapscribe 1, each arm on its own copy of the archive: 40 questions and 15 everyday requests.
  Snapscribe 1 called recall itself for 37 of the 40, so the lane added records to 13. On those 13, 10 answers
  were right with the lane and 9 without, with 30% fewer recall calls and a median reply of 121 s instead of
  194 s. Overall 25 and 27 of 40 were right: on the 27 questions where the lane added nothing, 8 answers flipped
  between the two runs anyway, so the difference is run-to-run variation. 14 and 15 of the 15 everyday replies
  stayed on topic; the one miss had no record added. The lane stays on: it costs no model call, and models that
  call recall less often than Snapscribe 1 get the most from it.

## 2026-11-21 Memory fixes

- Notes keep their newest lines in the context. Why: notes grow at the end, but the fixed 800-token budget kept
  the beginning, so a Japanese note showed about 1,000 of its 4,000 characters and the newest lines were the ones
  cut (the user note: about 520 of 1,400). Lines that do not fit become one marker line that says recall finds them.
- Budgets follow the model's window (`context.budgets`). With a 128K window a whole note, user note and summary fit;
  with 16K-32K the messages leave room for the tool list, the reply and the provider's margin. Why: on 16K models a
  full context plus the tool list was larger than the provider check allows, and old tool results were shortened
  only past a fixed 24,000 tokens, which small windows never reach. Values set in config.json still win.
- Windows of 16K or less get a shorter tool list: first sentences of the descriptions only (about a quarter
  smaller), with the same names, parameters and required fields.
- Room summaries show next_actions and open_items first and leave out empty fields; identifiers are capped at 40
  (new ones first, earlier ones only while the summary still mentions them) and only open approvals are listed.
  Why: both lists only grew, and the 1,000-token clip removed next_actions, the last field.

## 2026-11-21 Browser panel

- Home has a Browser button next to the work heading: it opens the browser of the running SnapCode session, or
  of the newest one. Why: the panel could only be reached from a session's page.
- A SnapCode session's browser can be opened inside SnapLab, on the PC or the phone ("Open browser" on the session,
  `#/browser/<id>`). The user sees the page live, types an address, clicks, scrolls and types (Japanese IME
  included), switches tabs and answers page dialogs. During a turn it is the agent's own Chrome: the user watches
  and can take over and hand back; between turns SnapLab runs the same Chrome alone in the workspace, so a site
  the user signs in to there is signed in for the agent's next turn (`browser_live.py`, `remote_worker.live`,
  `browser.mjs --live` and `host`). Why: the user can watch the agent and step in for sign-ins and checks that
  need a person, without the browser leaving the sandbox.
- The agent's live browser is now a Chrome window on the job's screen by default; `open` and `do` start it when
  needed. Why: the default was a browser without a window, so the session's screen view stayed black.
- The browser profile restores its tabs, and kept processes get five seconds to exit after SIGTERM, so cookies and
  tabs are written. While the user holds control, `browser.mjs open/do` and `desktop.py` input wait (up to 15
  minutes) and then tell the agent to look again.
- On a phone, pages are laid out for the phone's screen while the user holds the browser. A turn's worker waits up to
  90 s for its job instead of failing when the panel's browser is still closing.

## 2026-11-20 Claude and ChatGPT apps, Google Gemini

- Settings > Advanced settings (closed by default): other API providers, and "AI apps signed in on this PC":
  Claude Code (Claude) and the Codex CLI (ChatGPT). SnapLab shows whether each is installed and signed in, opens the
  official install or sign-in command in a window on Windows (Linux and macOS show the command), tests one short
  turn, and adds the app as a model for bots (`cli_admin.py`, `claude_cli.py`, `codex_cli.py`, `/api/cli`). Why:
  people with a Claude or ChatGPT plan can use it for bots without an API key; it stays optional because
  Snapscribe 1 is the default.
- The programs run unmodified with the user's own sign-in, which SnapLab never reads; their built-in tools are
  off and only SnapLab's tools are offered. Status checks find installs made after SnapLab started (Windows
  registry PATH, ~/.local/bin and the usual folders) and are cached for a minute. Codex features this version does
  not know are left out of the --disable list.
- Google Gemini (API key) on the setup page, through Google's OpenAI-compatible endpoint. Why: Google's terms do
  not allow other apps to use the Gemini CLI sign-in, so a key is the allowed way.

## 2026-11-20 Models in Settings

- Settings > Models: "Use for bots" makes a model the one bots use when they have no model of their own (routing
  `chat`), and "Remove" deletes a model added in Settings; bots that used it go back to the default, and its key is
  deleted when no other model needs it (`setup.set_default`, `setup.remove_model`, `POST /api/models`). Why: models
  could be added but never removed or made the default.

## 2026-11-20 Version 1.0.0

- Version 1.0.0: the first complete release for Windows, Linux and macOS (the Mac version is still untested on a
  real Mac). It contains everything up to here: the Windows installer, the first-run tour and phone access, MCP
  servers from Settings, and the Linux and Mac install scripts. Why: every planned part of the first version is
  built and was tried end to end on Windows and Linux with a real model.

## 2026-11-20 Fixes from the first real installs

- The installers now add Pillow and pypdf to SnapLab's Python environment. Why: without Pillow, photos went to
  the model with their camera metadata (such as the place); without pypdf, bots could not read PDFs.
- Linux and macOS: the server may bind its port again right after a restart (SO_REUSEADDR; Windows keeps it off
  so no other program can take the port). Why: systemd restarts failed with "Address already in use".
- install.sh installs python3-venv on a fresh Debian or Ubuntu and waits for the service before opening
  SnapLab; the Linux workspace setup copies setup_worker.sh to /opt/snaplab so the snaplab account can read it.
- The Windows installer asks for a restart whenever it turned WSL on.
- Five tests that assumed Windows now check the platform, so the suite also runs on Linux.

## 2026-11-20 Mac version

- `install.sh` on macOS: Homebrew Python and Git, the Keychain for keys, a LaunchAgent, and (when asked) the
  SnapCode workspace in an Ubuntu VM made with Lima (`tools/setup_mac_worker.sh`), reached over SSH like the Linux
  worker. Not tried on a real Mac yet; see docs/mac.md.
- `tools/ci/install-and-test.yml`: a GitHub Actions workflow that installs on Windows, Linux and macOS runners. It
  is kept outside .github/workflows because pushing workflows needs a GitHub login with the workflow permission.

## 2026-11-20 Linux version

- `install.sh` sets up the SnapCode workspace on Linux (`tools/setup_linux_worker.sh`: a locked `snaplab` account,
  Bubblewrap, Pi, Codex, Chrome, SSH from 127.0.0.1 only with SnapLab's own key), a systemd user service and an app
  menu entry; on macOS a LaunchAgent. `tools/launch.py --foreground` runs the server for systemd and launchd.
- Keys on a Linux PC without Secret Service go to `~/.snaplab/secrets.json` (0600); macOS still requires the
  Keychain. Why: Linux servers and minimal desktops have no keyring, and setup failed there.
- Phone access on Linux explains the two Tailscale commands (install, `--operator`) when they are needed.

## 2026-11-20 MCP servers from Settings

- Settings > Tools (MCP servers): add a server by pasting its JSON (the Claude Desktop / Claude Code / Cursor
  form), a command line, or a URL; check it, switch chat use on or off, remove it. Each server is started once
  to list its tools before it is saved; secret values go to the OS credential store. Why: users should add the
  MCP servers they already use without editing config.json, and bots, Pi and Codex should all get them.
- stdio MCP servers (`command`/`args`) are supported next to Streamable HTTP. They run on the PC and SnapCode
  reaches them through the snaplab_web bridge. Changes apply without a restart (`app.reload_mcp`).
- The room header and Settings show "Snapscribe 1" instead of the model id behind it.

## 2026-11-20 Windows installer, first-run tour, phone access

- `SnapLab-Setup.exe` (installer/): explains why it needs administrator permission, asks for it only when WSL,
  Python or Git are missing, then installs SnapLab, its Linux workspace, Start menu and sign-in entries as the
  user, and opens SnapLab. It continues after a restart and can remove SnapLab again. Why: subscribers should not
  need PowerShell.
- `.gitattributes` keeps LF in every clone. Why: Git for Windows checked shell scripts out with CRLF, and the
  Linux workspace setup failed on them (found by the first real installer run).
- `tools/setup_wsl.py` says why a Linux step failed; the WSL distribution name and key folder can be changed with
  SNAPLAB_WSL_DISTRO and SNAPLAB_WSL_DIR (a second installation or a test never touches the first).
- `tools/launch.py --no-browser` (used at sign-in), and a message window when the Start menu shortcut fails.
- First-run tour after onboarding, ending with Set up / Not now for phone access.
- Phone access (`phone.py`, Settings > Phone access): Tailscale install, sign-in, `tailscale serve`, and a QR code
  that pairs the phone. Why: using SnapLab from the phone is required, and local installations had no way to do it.

## 2026-11-20 Changeable Snapscribe address, license

- The provider presets (address, model, label) now live in `snaplab/presets.py`, and the setup page reads them
  from the server. config.json and environment variables override them, and the setup page has "Use a different
  address". Why: the Snapscribe address for subscribers may change, and that should not need a new release.
- Added LICENSE.md: PolyForm Noncommercial or PolyForm Small Business, the user's choice. Why: people need
  permission to install and use SnapLab, and starting with these terms keeps later choices open.

## 2026-11-19 First public version

SnapLab for Snapscribe subscribers, split from a private build.

- Included: bots and group chats, memory and the archive search, SnapCode (Pi or Codex, chosen automatically) in a
  local WSL workspace with a private desktop and Chrome, computer use, scheduled tasks and wake-ups, files and
  photos in chat, external MCP servers, the home screen and dashboard, Web Push, and the protections (key guard,
  private-word replacement, untrusted web material).
- Not included: advisor bots that ran on other services' command-line tools, voice input, image generation, and
  research experiments. They depend on services or hardware beyond Snapscribe and the user's PC.
- The default model is shown as "Snapscribe 1", so the model behind it can change without changing the app.
- English is the default language; the pairing pages now use the language files.
