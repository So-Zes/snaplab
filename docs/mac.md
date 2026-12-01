# SnapLab on a Mac

```sh
curl -fsSL https://raw.githubusercontent.com/So-Zes/snaplab/main/install.sh -o install.sh
sh install.sh
```

Needs [Homebrew](https://brew.sh). The script installs Python 3.13 and Git with Homebrew if they are missing, downloads
SnapLab into `~/.snaplab/app`, creates its Python environment, asks whether to set up the SnapCode workspace,
registers a LaunchAgent (`com.snaplab.app`, starts when you log in) and opens SnapLab in the browser. Paste your
Snapscribe API key, name your first bot, and follow the short tour. API keys go to the macOS Keychain.

## Updates

SnapLab updates itself from the official releases (Settings > Updates: automatically, ask first, or off; see the
[README](../README.md#how-updates-reach-you)). It moves `~/.snaplab/app` to the new release tag, installs
`requirements.txt` into its `.venv` when it changed, and restarts with `launchctl kickstart -k
gui/<uid>/com.snaplab.app`; the updater runs in its own session, so the LaunchAgent stopping does not stop it. If the
new version does not start, the previous one is checked out and started again. When a new version changes the
workspace setup scripts, `tools/setup_mac_worker.sh` runs again in the background. **From 1.2.2 or earlier**, run the
two install lines above once; later versions update by themselves.

## The SnapCode workspace

macOS cannot run SnapCode's Linux tools directly, so `tools/setup_mac_worker.sh` makes a small Ubuntu virtual
machine with [Lima](https://lima-vm.io) (Apple's Virtualization framework, macOS 13 or later; 4 CPUs, 6 GiB memory,
up to 40 GiB disk, no access to the Mac's files). Inside it, `tools/setup_linux_worker.sh` creates the same locked
`snaplab` account as on Linux. SnapLab reaches it through the SSH port Lima forwards to 127.0.0.1, with its own key
and a pinned host key (`~/.snaplab/mac-worker`). On Apple silicon the VM is ARM64, and since 1.3 the workspace gets
Google Chrome for ARM64 there too (before, only x86-64 got a browser).

Stop the VM when you do not need SnapCode: `limactl stop snaplab`. Remove it: `limactl delete snaplab`.

## Web search (SearXNG)

Without a search key of your own, bots end with SearXNG, a metasearch engine that SnapLab installs on the Mac the first
time it starts (about 200 MB in `~/.snaplab/searxng/`, from SearXNG's source at a pinned, checked commit and PyPI).
It runs as you on 127.0.0.1:29484, outside the Lima VM. `tools/setup_searxng.py` does it in the foreground; see
[linux.md](linux.md#web-search-searxng).

## Phone access

Install Tailscale from the Mac App Store or tailscale.com/download and sign in, then use **Settings > Phone access >
Set up**.

## How it was tested

Not on a real Mac yet: no Mac was available. Checked: the shell scripts' syntax, the parts of SnapLab shared with
Linux (tested on Ubuntu 24.04), and the Mac-specific choices in unit tests. `tools/ci/install-and-test.yml` installs
SnapLab on a GitHub macOS runner once it is turned on (it needs a GitHub login with the "workflow" permission).
