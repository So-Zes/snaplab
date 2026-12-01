# Telegram

Talk to your SnapLab bots from Telegram, alone or in a Telegram group, as you would in the SnapLab app.

SnapLab asks Telegram for new messages from your PC ("long polling"). Nothing on the PC is opened to the internet:
no port, no webhook, no public address. It works behind a home router and with Tailscale. While the PC is off,
messages wait at Telegram (for up to 24 hours) and arrive when SnapLab is back.

Your messages and the bots' replies pass through Telegram's servers, as any Telegram chat does. API keys and
other secrets SnapLab keeps are removed from everything sent there.

## Set it up (three steps, a few minutes)

Open **Settings > Telegram** in SnapLab (on the PC or the phone; the first-run tour offers it too with **Use
Telegram**). The page walks through three steps and moves on by itself.

### 1. Make your bot in Telegram

1. Press **Open BotFather in Telegram**. BotFather is Telegram's official bot for making bots (it has a blue check
   mark); on a phone the Telegram app opens.
2. Send it the three lines the page shows, one at a time, each with its **Copy** button: `/newbot`, a name (the page
   suggests one, any name works) and a username that ends in `bot` (the page suggests one such as
   `taro42_snaplab_bot`; if BotFather says it is taken, change the number).

### 2. Paste the token

BotFather answers with a **token**: numbers, a colon and a long row of letters (`123456789:AAH...`). Copy its whole
message and paste it into the field, or press **Paste** (when the browser allows it). SnapLab finds the token in the
message and checks it with Telegram at once; the page then shows your bot's @username. If the token is wrong, the
reason stays under the field until you change it. Anyone with the token can act as your bot, so do not share it.

The token is kept in the PC's credential store (Windows Credential Manager, macOS Keychain or the Linux secret
service) and is never shown again. To use another bot later, choose **Use another bot**; **Disconnect** removes the
token.

### 3. Connect your own Telegram

Only Telegram accounts you connect can talk to SnapLab; anyone else gets a short polite reply and nothing more.

- On a phone: press **Open my bot in Telegram** and tap **Start** in Telegram.
- On a PC: scan the QR code with the phone's camera, open it in Telegram and tap **Start** (or **Open it in Telegram
  on this PC**). "Another way" shows the `/start <code>` line to send to your bot.

The page notices the Start by itself and shows "Connected as <your name>". Your private chat with the bot now talks
to your lead bot. A code works once, for 15 minutes; the page makes a new one when it is needed. To connect another
person later, use **Link a Telegram account** on the same page. **Unlink** removes an account; a linked person can
also send `/unlink`.

**Important:** SnapLab has one user. Everyone you link acts as you: they can talk in your rooms, switch to any room,
see what the bots answer there and answer your question and approval cards. Link only people you trust with your
SnapLab.

## Using it

Write to your bot as you would in the app. Photos, files, voice notes, videos, locations and contacts are passed on
(Telegram lets bots download files of up to 20 MB). Messages you write in Telegram show a small **Telegram** mark in
the app.

- While a bot writes, Telegram shows "typing…"; the reply arrives when it is finished. Long replies come as several
  messages. Bots are told that you are on Telegram, so they keep replies short.
- Files and pictures your bots deliver (also SnapCode results) arrive as photos and documents (up to 50 MB; a larger
  file is announced and stays in the app).
- Question and approval cards come with buttons. Tap an answer, or reply to the card message to answer in your own
  words. A card answered in the app (or in another chat) shows the answer in Telegram too.

Commands (Telegram also shows them in its menu):

| Command | What it does |
|---|---|
| `/rooms` | Choose the room this chat talks to (buttons) |
| `/room <name>` | Switch to a room by its name, for example `/room Team` |
| `/bots` | Talk to one bot on its own |
| `/new` | Start this chat afresh (earlier messages stay in SnapLab; the app can undo it) |
| `/stop` | Stop the bots in this room (writing "stop" works too) |
| `/retry` | Try a failed reply again |
| `/help` | Show the commands |
| `/unlink` | Stop using this Telegram account with SnapLab |

## Groups

1. Add your bot to a Telegram group (group info > Add members > your bot's username).
2. A linked person writes in the group. SnapLab connects the group to a new SnapLab group room with every bot, and
   says so. `/rooms` or `/room <name>` in the group connects it to another room instead; Settings > Telegram lists
   connected chats and can change their room or disconnect a group.
3. The bots answer by SnapLab's group rules: `@Name` asks one bot first, and each bot may stay quiet. Replies start
   with the bot's name.

**Privacy mode:** by default Telegram shows a bot in a group only commands, replies to the bot's messages and
messages that mention it (`@your_bot`). To let SnapLab read every message in the group, send `/setprivacy` to
@BotFather, choose your bot and choose **Disable**, then remove the bot from the group and add it again.

Only linked people's messages reach SnapLab; other members are ignored. **Everyone in the group can read the bots'
replies**, so think about what you ask in a group that has other people in it.

## Options (Settings > Telegram)

- **Use Telegram**: switch the channel off and on without removing the token. While it is off nothing is read or
  sent. What the bots wrote meanwhile stays in the app and is not sent all at once later; what people wrote to the
  bot meanwhile waits at Telegram (for up to 24 hours) and is read when you switch it on again.
- **Also send what I write in the app** (off by default): without it, Telegram shows the bots' replies and what was
  written in Telegram, not what you typed in the app.
- **Notifications in Telegram** (off by default): the notifications SnapLab sends to the installed app (a bot asks
  you something, work is ready, work failed) also arrive in your private chat with the bot, except for the room that
  chat already shows.

## When something is wrong

The Telegram page shows the state next to your bot:

- **Trying again**: Telegram cannot be reached (no internet, Telegram down). SnapLab keeps trying, waiting a little
  longer each time (up to a minute), and never gives up. Nothing is lost: messages wait at Telegram (for up to 24
  hours) and replies wait in SnapLab until they can be sent.
- **Token refused**: the token was revoked or changed in @BotFather. Get the current one with `/token` in
  @BotFather and paste it with **Use another bot**.
- **Used elsewhere**: another program reads this bot's messages (two programs cannot both use one bot). Stop the
  other one, or make a second bot for SnapLab.

Restarts and updates are safe: SnapLab remembers which Telegram messages it has handled and which replies it has
sent, so a restart neither repeats nor drops a message.

## For developers

`snaplab/telegram.py` (settings, state, links), `telegram_in.py` (polling, commands, files in),
`telegram_out.py` (replies, files, cards out), `telegram_format.py` (Markdown to Telegram HTML, splitting) and
`telegram_api.py` (the Bot API client, standard library only). Optional `config.json` values:

```json
"telegram": {"poll_timeout_s": 25, "retry_min_s": 1, "retry_max_s": 60, "spacing_s": 1, "group_spacing_s": 3}
```

`telegram.api_base` points SnapLab at another Bot API server (https, or http on this PC); the tests use a fake one
(`tests/fake_telegram.py`).

## Later: Telegram's managed bots

Telegram has [managed bots](https://core.telegram.org/api/bots/managed-bots): a user creates a bot that they own, and
a manager bot (one with "can manage bots" switched on in BotFather) is told about it and can fetch its token, so
neither BotFather nor copying a token would be needed. For SnapLab that needs one central manager bot that every
installation relies on to hand the token to the user's own PC; each SnapLab is the user's own and has no such
service. It is a possible future option and is not built (2026-12-01).
