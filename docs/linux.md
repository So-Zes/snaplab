# SnapLab on Linux

```sh
curl -fsSL https://raw.githubusercontent.com/So-Zes/snaplab/main/install.sh -o install.sh
sh install.sh
```

The script installs Python 3.11+ and Git if they are missing (apt; it asks for your password), downloads SnapLab
into `~/.snaplab/app`, creates its Python environment, and asks whether to set up the SnapCode workspace. Then it
registers a systemd user service (`snaplab`), turns on lingering so the service runs from start-up (see below), adds
SnapLab to the app menu, and opens SnapLab in the browser. Paste your Snapscribe API key, name your first bot, and
follow the short tour.

Debian, Ubuntu and Raspberry Pi OS, on x86-64 or ARM64. For a Raspberry Pi, see [raspberry-pi.md](raspberry-pi.md).

Settings: `SNAPLAB_WORKER=yes|no` answers the workspace question, `SNAPLAB_LINGER=no` keeps SnapLab to your signed-in
sessions, `SNAPLAB_NO_BROWSER=1` skips the browser, `SNAPLAB_PORT`, `SNAPLAB_DATA` and `SNAPLAB_INSTALL_DIR` move
things.

## Updates

SnapLab updates itself from the official releases (Settings > Updates: ask first, the default, automatically, or off; see the
[README](../README.md#how-updates-reach-you)). It moves `~/.snaplab/app` to the new release tag, installs
`requirements.txt` into its `.venv` when it changed, and restarts the service with `systemctl --user restart
snaplab.service`; the updater itself runs as a separate transient unit (`systemd-run --user`), so stopping the
service does not stop it. If the new version does not start, the previous one is checked out and started again. When
a new version changes the SnapCode workspace's setup scripts, SnapLab runs them only with a password-less `sudo`;
otherwise Settings shows the command to run (`SNAPLAB_WORKER=yes sh ~/.snaplab/app/install.sh`).

Running the install lines again (or `sh ~/.snaplab/app/install.sh`) also updates: it goes back to `main` if the
updater left a release tag checked out, fast-forwards, stops the running SnapLab (its cut-off replies and sessions
continue in the new version) and restarts the service. **From 1.2.2 or earlier**, which cannot update themselves,
run the two install lines at the top once; `sh ~/.snaplab/app/install.sh` of those versions does not update.

## Always on

SnapLab is meant to stay on: the phone is the screen, the PC does the work. A systemd user service normally runs only
while you are signed in, so the installer turns on lingering for your account (`loginctl enable-linger`, with sudo
when needed). Then the service starts when the PC starts, before anyone signs in, and keeps running after you sign
out or close the SSH session that ran the installer. `SNAPLAB_LINGER=no` leaves lingering off;
`loginctl disable-linger` turns it off later.

With a desktop keyring (GNOME Keyring, KWallet), SnapLab may start before the keyring is unlocked at sign-in, and
it can read keys saved there only after that (it reads them on each use). A PC without a Secret Service keeps keys
in a file (below), so SnapLab works right after start-up.

## Without a screen

When the installer finds no display (`DISPLAY` and `WAYLAND_DISPLAY` empty, for example over SSH), it does not try a
browser. It prints a one-use link, valid for 15 minutes, and the SSH command that reaches it from another computer:

```sh
ssh -L 18445:127.0.0.1:18445 you@server          # on the computer with a browser; keep it open
```

Open the printed `http://127.0.0.1:18445/local#...` link there. A new link at any time, on the server:

```sh
~/.snaplab/app/.venv/bin/python ~/.snaplab/app/tools/launch.py --print-link
```

Then set up phone access from that browser (below). `SNAPLAB_NO_BROWSER=1` prints no link (scripts and CI).

## The SnapCode workspace

On Windows SnapCode works in a dedicated WSL distribution. On Linux it works in a separate, locked account named
`snaplab` on the same PC (`tools/setup_linux_worker.sh`, run with sudo by the installer):

- Debian, Ubuntu or Raspberry Pi OS with systemd. The script installs OpenSSH, Bubblewrap, Python, Node.js, the
  desktop tools, Pi, Codex and a browser for that account, and limits the memory its jobs may use.
- The browser is Google Chrome from Google's own repository on x86-64 and ARM64 (it updates with `apt upgrade`),
  reached as `/usr/local/bin/chromium`; each job's sandbox shows `/opt/google/chrome` read-only. Other architectures
  get the distribution's `chromium` package. Snap browsers (Ubuntu's `chromium-browser`) do not start inside
  Bubblewrap and are not used.
- SnapLab reaches the account over SSH with its own key (`~/.snaplab/linux-worker/identity`) and a pinned host key.
  `authorized_keys` accepts that key from 127.0.0.1 only and allows nothing but the port forward SnapLab needs.
- Each job runs inside Bubblewrap in that account, as on the WSL worker. If Ubuntu's AppArmor setting forbids the
  namespaces Bubblewrap needs, the script allows them for `/usr/bin/bwrap` only. If the system's AppArmor is too old
  for that rule, the rule is removed again and the script says that user namespaces must be allowed.
- Memory: the account may use all memory but 1.5 GiB (at least half of it on small boards); one job may use 3 GiB.
  These limits need the cgroup memory controller. Raspberry Pi kernels start with it off; the script adds
  `cgroup_enable=memory` to `/boot/firmware/cmdline.txt` and asks for one restart.
- Other distributions: create a locked `snaplab` account, install the packages listed at the top of
  `tools/setup_worker.sh`, then follow the SSH part of `tools/setup_linux_worker.sh` by hand and write
  `{"ssh_port": 22}` to `~/.snaplab/linux-worker/ready.json`.

Without the workspace SnapLab still chats, remembers, searches the web, runs scheduled tasks and uses MCP servers;
only SnapCode is off.

## Web search (SearXNG)

Without a search key of your own (Settings > Web search), bots end with SearXNG, a metasearch engine that SnapLab
installs on this computer the first time it starts; Settings > Web search shows each step. It goes into
`~/.snaplab/searxng/` and runs as you: SearXNG's source at a pinned commit, checked against that commit, and its
Python packages from PyPI (about 200 MB). It needs a 64-bit system and `python3-venv`, which the installer already
adds. It listens on 127.0.0.1:29484 only and starts with SnapLab.

`~/.snaplab/app/.venv/bin/python ~/.snaplab/app/tools/setup_searxng.py` does the same in the foreground
(`--search "words"` tries one search, `--stop` stops it, `--remove` deletes it). If you already run SearXNG (in Docker
or on another computer), put `"search": {"searxng": {"url": "http://127.0.0.1:8080"}}` in `config.json`; its settings
must allow `format=json`. `"search": {"searxng": {"enabled": false}}` turns it off.

## API keys

Keys go to the Secret Service (GNOME Keyring, KWallet) when one is running. A PC without one (a server, a minimal
desktop, a Raspberry Pi without a desktop) keeps them in `~/.snaplab/secrets.json`, readable only by you (mode
0600), the way command-line tools keep their tokens.

## Phone access

Install Tailscale and let your account manage it once:

```sh
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale set --operator=$USER
```

Then use **Settings > Phone access > Set up** as on Windows: sign in, allow HTTPS once if asked, and scan the QR
code with the phone. On a server without a screen, do this in the browser reached through the SSH port forward above.

## How it was tested

On a fresh Ubuntu 24.04 (a WSL distribution with systemd, standing in for a Linux PC): the installer from GitHub,
the workspace setup, the systemd service, the setup page, chat with the real Snapscribe model, a SnapCode job in the
`snaplab` account, and an MCP server added in Settings. Not tested: a desktop session's app menu and Secret Service,
Tailscale on Linux, and distributions other than Ubuntu.

1.3 (ARM64): on Debian 13 x86-64, Google Chrome started inside a job's Bubblewrap sandbox built by
`remote_worker.isolated_command` (with 1.2.2 the job reported "Chromium is not installed here"). Under qemu-user
emulation on that PC, arm64 Debian 13 and 12 with Raspberry Pi's archive and arm64 Ubuntu 24.04 ran the installer,
the workspace packages and SnapCode's browser helpers; systemd, SSH and Bubblewrap cannot run under that emulation.
See [raspberry-pi.md](raspberry-pi.md) and the changelog for what ran and what did not.
