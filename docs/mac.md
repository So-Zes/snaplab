# SnapLab on a Mac

```sh
curl -fsSL https://raw.githubusercontent.com/So-Zes/snaplab/main/install.sh -o install.sh
sh install.sh
```

Needs Python 3.11 or newer and Git, or [Homebrew](https://brew.sh) to install them: the script installs Python 3.13 and
Git with Homebrew if they are missing. It downloads
SnapLab into `~/.snaplab/app`, creates its Python environment, asks whether to set up the SnapCode workspace,
registers a LaunchAgent (`com.snaplab.app`, starts when you log in) and opens SnapLab in the browser. Paste your
Snapscribe API key, name your first bot, and follow the short tour. API keys go to the macOS Keychain.

## Intel Macs

PyPI has had no ready-made cryptography for Intel Macs since version 49 (June 2026; SnapLab uses it for phone
notifications). On an Intel Mac the installer therefore builds it once, which takes about 10 to 20 minutes on an older
Mac: `tools/pip_install.py` downloads OpenSSL 3.5 (a pinned release whose SHA-256 is checked), builds it as static
libraries into `~/.snaplab/app/.venv/openssl-<version>`, and pip builds the newest cryptography against it; Rust is
fetched by cryptography's build tool. Nothing is installed outside SnapLab's folder, and neither Homebrew nor `sudo` is
needed, only Apple's Command Line Tools (`xcode-select --install`; Git needs them too). The old version with an Intel
wheel, 48.0.1, is not used: it has known advisories. The updater does the same when a new version changes
`requirements.txt`. Everything else SnapLab and SearXNG install has Intel Mac wheels.

Richard found this on a MacBook Pro (Intel, macOS 13.7.8, python.org's Python 3.13) with SnapLab 1.3.2 and built the
first working cryptography wheel by hand; 1.3.3 does his steps by itself.

## Root certificates (python.org's Python)

python.org's Python for macOS has no root certificates until its `Install Certificates.command` (in
`/Applications/Python 3.x/`) runs, so its HTTPS requests fail with `CERTIFICATE_VERIFY_FAILED`. Since 1.3.3 SnapLab
notices this and uses the same certificate bundle (certifi's, from pip) for itself (`snaplab/tls.py`); certificates are
still checked. Running the command is still a good idea for other Python programs.

## Updates

SnapLab updates itself from the official releases (Settings > Updates: ask first, the default, automatically, or off; see the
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

On a real Mac: Richard ran 1.3.2 on an Intel MacBook Pro (macOS 13.7.8, python.org's Python 3.13, no Homebrew) on
2026-12-02. The installer stopped at cryptography; with a cryptography 51.0.0 wheel he built against OpenSSL 3.5.10,
SnapLab answered `/healthz`, the first setup page opened after pairing, and the tests he ran passed. The SnapCode
workspace (Lima), search by meaning, starting at login and a real model call were not tried there. 1.3.3's automatic
build follows his steps (the same OpenSSL release and options) but has not run on a real Mac yet; its decisions were
checked against PyPI for an Intel Mac and Apple silicon. Also checked: the shell scripts' syntax, the parts shared with
Linux (Ubuntu 24.04), and the Mac-specific choices in unit tests. `tools/ci/install-and-test.yml` installs SnapLab on
GitHub's Apple silicon and Intel macOS runners once it is turned on (it needs a GitHub login with the "workflow"
permission).
