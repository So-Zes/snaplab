# SnapLab on a Raspberry Pi

A Raspberry Pi 5 can run SnapLab day and night: it is small, quiet and uses a few watts. Your phone is the screen;
the Pi keeps the bots, their memory and the SnapCode workspace. It uses the same installer as any Linux PC
([linux.md](linux.md)); this page covers what is different on a Pi and walks through it step by step.

## What you need

| | Recommended | Notes |
|---|---|---|
| Board | Raspberry Pi 5 with **8 GB** or 16 GB | 4 GB works for chat and lighter SnapCode work (one browser job at a time). 2 GB: chat only, skip the SnapCode workspace. |
| Storage | An **NVMe SSD** (for example on the Raspberry Pi M.2 HAT+), 128 GB or more | SnapLab writes all the time: conversations, the archive and its search index, SnapCode's job folders. SD cards are slow for this and wear out. A good A2 SD card is fine for trying it out. The workspace needs about 4 GB. |
| Power | The official 27 W USB-C power supply | A weaker supply causes random restarts, especially with an SSD attached. |
| Cooling | The Active Cooler, or a case with a fan | SnapCode keeps all four cores busy for minutes; a hot Pi slows itself down. |
| Network | Ethernet | Wi-Fi works; a cable is steadier for something that stays on. |
| System | **Raspberry Pi OS Lite (64-bit)** | The current release (Debian 13 "trixie") or the previous one (Debian 12 "bookworm"). Ubuntu Server 24.04 for Raspberry Pi also works. The 32-bit system does not: Codex and Chrome need 64-bit. |

You also need your Snapscribe API key, a free [Tailscale](https://tailscale.com) account for phone access, and
another computer with a browser for the first sign-in.

## 1. Put Raspberry Pi OS on the SSD

1. On another computer, install [Raspberry Pi Imager](https://www.raspberrypi.com/software/) and connect the SSD
   (a USB adapter for NVMe drives works) or the SD card.
2. Choose **Raspberry Pi 5**, then **Raspberry Pi OS (other) > Raspberry Pi OS Lite (64-bit)**, then the drive.
3. In the settings Imager offers before writing, set a host name (for example `snaplab`), your user name and
   password, Wi-Fi if you need it, and turn on **SSH**.
4. Write, put the SSD (or card) in the Pi and switch it on. A Raspberry Pi 5 tries the SD card first, then the NVMe
   drive, so take the SD card out when you start from the SSD. NVMe start needs firmware from December 2023 or later;
   if an older Pi does not start from the SSD, start it once from an SD card and run `sudo rpi-eeprom-update -a`.

A disk image or virtual machine from another computer cannot be written to a Pi: those are made for x86-64 PCs and
their boot setup. The Pi gets its own system; only SnapLab's data folder moves (see
[Moving SnapLab from another computer](#moving-snaplab-from-another-computer)).

## 2. Sign in and update

From your computer:

```sh
ssh you@snaplab.local
sudo apt update && sudo apt full-upgrade -y
sudo reboot
```

Sign in again. `dpkg --print-architecture` should print `arm64`.

## 3. Install SnapLab

```sh
curl -fsSL https://raw.githubusercontent.com/So-Zes/snaplab/main/install.sh -o install.sh
sh install.sh
```

Answer **Y** when it asks about the SnapCode workspace. The workspace is the longest part (desktop tools, LibreOffice
Writer, Google Chrome, Node.js, Pi and Codex; allow half an hour or more on a Pi). What the installer does on a Pi
besides what it does on any Linux PC:

- **Google Chrome for ARM64** from Google's own package repository, so it updates with `sudo apt upgrade`. Snap
  browsers cannot run inside SnapCode's sandbox, so Ubuntu's `chromium-browser` (a snap) is not used.
- **Memory limits for SnapCode jobs.** Raspberry Pi kernels start with the memory controller off. The installer adds
  `cgroup_enable=memory` to `/boot/firmware/cmdline.txt` (the old file is kept as `cmdline.txt.before-snaplab`) and
  asks you to restart once. Until then jobs run without their memory limits.
- **Always on.** It turns on *lingering* for your account (`loginctl enable-linger`): SnapLab starts when the Pi
  starts, with nobody signed in, and keeps running after you close SSH. `SNAPLAB_LINGER=no sh install.sh` leaves it
  off; `loginctl disable-linger` turns it off later.
- **No screen.** Without a display it does not try to open a browser. It prints a one-use sign-in link (valid for 15
  minutes) and the SSH command that reaches it.

Then restart once, so the memory limits take effect:

```sh
sudo reboot
```

## 4. Open SnapLab the first time

SnapLab listens only on the Pi itself (127.0.0.1). From your computer, forward its port over SSH and keep this
window open:

```sh
ssh -L 18445:127.0.0.1:18445 you@snaplab.local
```

Open the link the installer printed (`http://127.0.0.1:18445/local#...`) in your computer's browser. If it expired,
make a new one in that SSH window:

```sh
~/.snaplab/app/.venv/bin/python ~/.snaplab/app/tools/launch.py --print-link
```

Paste your Snapscribe API key, name your first bot and follow the short tour. Raspberry Pi OS Lite has no Secret
Service (desktop keyring), so the key is kept in `~/.snaplab/secrets.json`, readable only by your account.

## 5. Phone access

On the Pi:

```sh
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale set --operator=$USER
```

Then, in SnapLab in your computer's browser: **Settings > Phone access > Set up**. Open the Tailscale sign-in link it
shows, allow HTTPS for your tailnet if asked, and a QR code appears. Install Tailscale on the phone, sign in with the
same account, scan the code and tap **Pair**. From now on the phone reaches SnapLab directly; the SSH window is no
longer needed.

## 6. Check that it stays on

Restart the Pi (`sudo reboot`), wait a minute and open SnapLab on the phone without signing in to the Pi. On the Pi:

```sh
systemctl --user status snaplab                 # active (running)
loginctl show-user $USER --property=Linger      # Linger=yes
cat /sys/fs/cgroup/cgroup.controllers           # includes "memory"
```

## Moving SnapLab from another computer

What moves is the data folder: bots, conversations, memory and the archive, projects, scheduled tasks, settings and
delivered files. What does not move:

- **API keys.** They are in the old computer's credential store, not in the data folder. Enter them again.
- **Paired phones.** The Pi has a new address. Set up phone access on the Pi and pair each phone again.
- **The SnapCode workspace.** The Pi has its own. SnapCode sessions from the old computer can be read, but start new
  sessions for new work there.

Steps:

1. Install SnapLab on the Pi as above.
2. On the old computer, stop SnapLab and pack the data folder.

   Windows (PowerShell):
   ```powershell
   cd $HOME\.snaplab\app; .venv\Scripts\python.exe snaplab.py stop
   tar -czf $HOME\snaplab-data.tgz -C $HOME\.snaplab data
   scp $HOME\snaplab-data.tgz you@snaplab.local:
   ```
   Linux: `systemctl --user stop snaplab`, then `tar -czf ~/snaplab-data.tgz -C ~/.snaplab data` and `scp` it the same
   way. Mac: `launchctl bootout gui/$(id -u)/com.snaplab.app`, then the same `tar` and `scp`.
3. On the Pi, put it in place of the empty data folder the installer made, and tell it where it lives now:
   ```sh
   systemctl --user stop snaplab
   mv ~/.snaplab/data ~/.snaplab/data-unused
   tar -xzf ~/snaplab-data.tgz -C ~/.snaplab
   ~/.snaplab/app/.venv/bin/python - <<'EOF'
   import json, pathlib
   p = pathlib.Path.home() / ".snaplab" / "data" / "local-config.json"
   cfg = json.loads(p.read_text(encoding="utf-8"))
   cfg["data_dir"] = str(p.parent)       # the folder's new place
   cfg["listen_port"] = 18445            # the port the Pi's service uses
   cfg["codex"] = {"backend": "none"}    # SnapLab switches to the Pi's own workspace when it starts
   p.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
   EOF
   systemctl --user start snaplab
   ~/.snaplab/app/.venv/bin/python ~/.snaplab/app/tools/launch.py --print-link
   ```
4. Open the new link through the SSH window, enter the API key, then set up phone access again. MCP servers added
   with Windows commands or paths need their Linux command in **Settings > Tools**.

Keep the old computer's copy until the Pi has run for a while. Back up `~/.snaplab/data` regularly: an SSD can fail
too.

## Good to know

- **Memory pages.** Raspberry Pi OS on a Pi 5 uses 16 KB memory pages. Chrome, Node.js, Python and Codex work with
  them (Codex's memory allocator accepts pages up to 64 KB). If a program you add fails with "Unsupported system page
  size", add `kernel=kernel8.img` to `/boot/firmware/config.txt` and restart: the Pi then uses 4 KB pages.
- **Memory.** The SnapCode account may use all memory but 1.5 GiB (on a 4 GB Pi about 2.4 GiB); one job may use up
  to 3 GiB. SnapLab itself, its search by meaning and Tailscale use the rest.
- **Web search.** SearXNG, the bots' last search source, installs itself into `~/.snaplab/searxng/` on the first
  start (a few minutes, about 200 MB of disk; about 150 MB of memory while it runs). It needs the 64-bit Raspberry Pi
  OS; on a 32-bit system Settings says so and bots use the other sources. See
  [linux.md](linux.md#web-search-searxng).
- **Updates.** SnapLab updates itself (Settings > Updates; by default when it is quiet, never in the middle of work), restarts
  the `snaplab` service and goes back to the old version if the new one does not start ([linux.md](linux.md#updates)).
  On a Pi a restart can take a minute or two; SnapLab waits up to 4 minutes for the new version. Running
  `sh ~/.snaplab/app/install.sh` again also updates (from 1.2.2 or earlier, use the `curl` lines of step 3 once).
  `sudo apt upgrade` updates the system and Chrome.
- **Ports and access.** SnapLab is never on your local network or the internet: only on the Pi (127.0.0.1) and, once
  set up, inside your own tailnet.

## How it was tested

There was no Raspberry Pi at hand. On an x86-64 PC, arm64 programs ran under qemu-user emulation in Debian 13 and
Debian 12 with Raspberry Pi's package archive (what Raspberry Pi OS is built from) and in Ubuntu 24.04: the installer
from start to finish (with the whole SnapCode workspace on Debian 13 and Ubuntu), SnapLab answering, Node.js, Pi,
Codex, Python with search by meaning, and Chrome running SnapCode's browser helpers headless and on a virtual
screen. Every installed arm64 program and library is built so a 16 KB page kernel can load it. The details are in
the changelog entry "ARM64 and a Raspberry Pi 5 that stays on" ([CHANGELOG.md](CHANGELOG.md)).

Not tested on real hardware: starting at boot with systemd and lingering, the Bubblewrap sandbox and the job memory
limits on ARM, the `cmdline.txt` switch on a real Pi, 16 KB pages at run time, power and heat.
`tools/ci/install-and-test.yml` has a job for GitHub's ARM64 runner (`ubuntu-24.04-arm`) that installs the whole
workspace and starts Chrome inside a job's sandbox; it runs once the file is enabled as a GitHub workflow.
