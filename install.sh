#!/bin/sh
# SnapLab for Linux and macOS. Download this file and run:  sh install.sh
# Or from a checkout:  sh install.sh
#
# Settings (environment variables, all optional):
#   SNAPLAB_INSTALL_DIR  where the app goes          (default ~/.snaplab/app)
#   SNAPLAB_DATA         where your data goes        (default ~/.snaplab/data)
#   SNAPLAB_PORT         the local port              (default 18445)
#   SNAPLAB_WORKER       yes / no: set up the SnapCode workspace on Linux (asks when not set)
#   SNAPLAB_LINGER       no: on Linux, run SnapLab only while you are signed in (default: from start-up, always)
#   SNAPLAB_NO_BROWSER   1: do not open the browser at the end (without a screen a one-use link is printed instead)
set -eu
trap 'status=$?; echo "SnapLab setup stopped. Check the message above and run the same command again. Existing settings were kept." >&2; exit $status' 0
install_dir=${SNAPLAB_INSTALL_DIR:-"$HOME/.snaplab/app"}
data_dir=${SNAPLAB_DATA:-"$HOME/.snaplab/data"}
repository=${SNAPLAB_REPOSITORY:-https://github.com/So-Zes/snaplab.git}
port=${SNAPLAB_PORT:-18445}
os=$(uname -s)
# apt: the package lists are updated once before the first install (a fresh system or SD card image has none, or old
# ones whose files are gone from the mirror).
apt_updated=no
apt_install() {
    [ "$apt_updated" = yes ] || { sudo apt-get update && apt_updated=yes; }
    sudo apt-get install -y "$@"
}
echo 'Checking Python 3.11+ and Git. Existing installations are not upgraded.'
python_ok() { command -v python3 >/dev/null 2>&1 && python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)'; }
if ! python_ok || ! command -v git >/dev/null 2>&1; then
    if command -v brew >/dev/null 2>&1; then
        if ! python_ok; then echo 'Installing Python 3.13 with Homebrew.'; brew install python@3.13; fi
        if ! command -v git >/dev/null 2>&1; then echo 'Installing Git with Homebrew.'; brew install git; fi
        if ! python_ok; then PATH="$(brew --prefix python@3.13)/libexec/bin:$PATH"; export PATH; fi
    elif command -v apt-get >/dev/null 2>&1; then
        echo 'Installing Python and Git with apt. Your system may ask for your password (sudo).'
        if ! python_ok; then apt_install python3 python3-venv; fi
        if ! command -v git >/dev/null 2>&1; then apt_install git; fi
    elif [ "$os" = Darwin ]; then
        echo 'Install Homebrew from https://brew.sh (it brings Git), then run this command again.' >&2
        exit 1
    else
        echo 'Install Python 3.11 or newer and Git with your package manager, then run this command again.' >&2
        exit 1
    fi
fi
python_ok || { echo 'Python 3.11 or newer is required. Install it and run this command again.' >&2; exit 1; }
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
installed=$(CDPATH= cd -- "$install_dir" 2>/dev/null && pwd || echo "$install_dir")
# A checkout somewhere else (a developer's) uses its own folder as it is. The installed copy (~/.snaplab/app), run
# again as `sh ~/.snaplab/app/install.sh`, updates itself like a downloaded install.sh does.
if [ -f "$script_dir/tools/launch.py" ] && [ "$script_dir" != "$installed" ]; then install_dir=$script_dir
elif [ ! -e "$install_dir" ]; then
    echo "Downloading SnapLab into $install_dir."
    git clone -- "$repository" "$install_dir"
elif [ -d "$install_dir/.git" ] && [ -z "${SNAPLAB_SETUP_UPDATED:-}" ]; then
    echo "Updating SnapLab in $install_dir."
    # SnapLab's own updater may have left the folder on a release tag; go back to main first. Local changes are never
    # thrown away: git refuses, and the version that is there stays.
    git -C "$install_dir" symbolic-ref -q HEAD >/dev/null || git -C "$install_dir" checkout -q main || true
    if git -C "$install_dir" pull --ff-only; then
        # This file may have changed with the update: go on with the new one.
        if [ "$script_dir" = "$installed" ]; then trap - 0; SNAPLAB_SETUP_UPDATED=1 exec sh "$install_dir/install.sh"; fi
    else
        echo 'Could not update; keeping the version that is there.'
    fi
elif [ ! -f "$install_dir/tools/launch.py" ]; then
    echo 'The installation folder already contains other files. Choose another SNAPLAB_INSTALL_DIR.' >&2; exit 1
fi
# Debian and Ubuntu ship Python without venv/ensurepip; a fresh system also has no package lists yet. SnapLab's
# environment needs it, and so does SearXNG's, which SnapLab makes at its first start (snaplab/searxng.py).
if ! python3 -c 'import ensurepip, venv' 2>/dev/null && command -v apt-get >/dev/null 2>&1; then
    echo 'Installing python3-venv with apt. Your system may ask for your password (sudo).'
    apt_install "python$(python3 -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')-venv" \
        || apt_install python3-venv
fi
# A half-made environment (an earlier run that stopped) is made again.
if [ -d "$install_dir/.venv" ] && ! "$install_dir/.venv/bin/python" -m pip --version >/dev/null 2>&1; then
    rm -rf "$install_dir/.venv"
fi
if [ ! -x "$install_dir/.venv/bin/python" ]; then
    echo "Creating a Python environment in $install_dir/.venv."
    python3 -m venv "$install_dir/.venv" || {
        rm -rf "$install_dir/.venv"
        echo 'Install the python3-venv package for this Python version and run this command again.' >&2; exit 1; }
fi
venv_python="$install_dir/.venv/bin/python"
# Since 1.3 the packages are listed in requirements.txt (the updater installs it again when it changes); pip downloads
# only what is missing. tools/pip_install.py first gets ready what pip cannot fetch ready-made: on an Intel Mac,
# OpenSSL for cryptography, which has had no Intel Mac wheel since version 49.
pip_install() {
    if [ -f "$install_dir/tools/pip_install.py" ]; then "$venv_python" "$install_dir/tools/pip_install.py" "$@"
    else "$venv_python" -m pip install "$@"; fi
}
if [ -f "$install_dir/requirements.txt" ]; then
    echo "Installing the Python packages SnapLab needs (requirements.txt) in $install_dir/.venv."
    pip_install --disable-pip-version-check -q -r "$install_dir/requirements.txt"
elif ! "$venv_python" -c 'import cryptography, keyring, PIL, pypdf' 2>/dev/null; then
    echo "Installing cryptography, keyring, Pillow and pypdf in $install_dir/.venv."
    "$venv_python" -m pip install --disable-pip-version-check cryptography keyring pillow pypdf
fi
# Optional: recall can also search by meaning on this machine. Without these packages it searches by words.
if [ -f "$install_dir/requirements-optional.txt" ]; then
    pip_install --disable-pip-version-check -q -r "$install_dir/requirements-optional.txt" ||
        echo 'Search by meaning stays off; recall still searches by words.'
elif ! "$venv_python" -c 'import numpy, onnxruntime, tokenizers' 2>/dev/null; then
    echo "Installing numpy, onnxruntime and tokenizers in $install_dir/.venv."
    "$venv_python" -m pip install --disable-pip-version-check numpy onnxruntime tokenizers ||
        echo 'Search by meaning stays off; recall still searches by words.'
fi

# Node.js 20 or newer for MCP servers that start with npx (Debian and Ubuntu ship older versions).
node_ok() { command -v node >/dev/null 2>&1 && node -e 'process.exit(+process.versions.node.split(".")[0] >= 20 ? 0 : 1)' 2>/dev/null; }
node_dir="$HOME/.snaplab/node"
[ -x "$node_dir/bin/node" ] && PATH="$node_dir/bin:$PATH" && export PATH
if ! node_ok; then
    if [ "$os" = Darwin ] && command -v brew >/dev/null 2>&1; then
        echo 'Installing Node.js with Homebrew (for MCP servers).'; brew install node || true
    elif command -v apt-get >/dev/null 2>&1; then
        command -v npm >/dev/null 2>&1 || apt_install nodejs npm || true
        if command -v npm >/dev/null 2>&1; then
            echo "Installing Node.js 22 for MCP servers into $node_dir."
            npm install --global --silent --prefix "$node_dir" node@22 && PATH="$node_dir/bin:$PATH" && export PATH || true
        fi
    fi
    node_ok || echo 'Node.js 20 or newer is not available; MCP servers that start with npx will not run until it is installed.'
fi

# The SnapCode workspace on Linux: a separate "snaplab" account reached over SSH from this PC only.
if [ "$os" = Linux ]; then
    answer=${SNAPLAB_WORKER:-}
    if [ -z "$answer" ] && [ -r /dev/tty ]; then
        printf '%s' 'Set up the SnapCode workspace now? It adds a separate "snaplab" account and about 3 GB, and needs sudo. [Y/n] '
        read answer < /dev/tty || answer=y
    fi
    case "$answer" in
        n|N|no|NO) echo 'Skipping the SnapCode workspace. Run this installer again with SNAPLAB_WORKER=yes to add it later.' ;;
        *)
            wdir="$HOME/.snaplab/linux-worker"
            mkdir -p "$wdir"; chmod 700 "$wdir"
            command -v ssh-keygen >/dev/null 2>&1 || apt_install openssh-client
            [ -f "$wdir/identity" ] || ssh-keygen -q -t ed25519 -N '' -C snaplab-worker -f "$wdir/identity"
            if sudo sh "$install_dir/tools/setup_linux_worker.sh" "$wdir/identity.pub"; then
                # No answer here (SSH did not start) is reported by the check below instead of stopping the installer.
                ssh-keyscan -T 10 -t ed25519 127.0.0.1 2>/dev/null > "$wdir/known_hosts" || true
                if ssh -F /dev/null -i "$wdir/identity" -o IdentitiesOnly=yes -o UserKnownHostsFile="$wdir/known_hosts" \
                       -o GlobalKnownHostsFile=/dev/null -o StrictHostKeyChecking=yes -o BatchMode=yes -p 22 snaplab@127.0.0.1 true; then
                    printf '{"ssh_port": 22}\n' > "$wdir/ready.json"
                    echo 'SnapCode workspace: ready.'
                else
                    echo 'SnapCode workspace: SSH to the snaplab account did not work, so SnapCode stays off. Chat works.' >&2
                fi
            else
                echo 'SnapCode workspace: setup did not finish, so SnapCode stays off. Chat works.' >&2
            fi ;;
    esac
fi

# SnapLab is meant to stay on. Lingering starts this account's services when the computer starts and keeps them
# after the last sign-out: a Raspberry Pi without a screen, a PC after a power cut, the SSH session that ran this
# installer ending. SNAPLAB_LINGER=no keeps the old way (only while signed in); "loginctl disable-linger" undoes it.
linger=no
if [ "$os" = Linux ] && command -v loginctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    me=$(id -un)
    if [ "${SNAPLAB_LINGER:-yes}" = no ]; then
        echo 'Lingering left off (SNAPLAB_LINGER=no): SnapLab runs while you are signed in.'
    elif [ "$(loginctl show-user "$me" --property=Linger --value 2>/dev/null)" = yes ] ||
         loginctl --no-ask-password enable-linger "$me" 2>/dev/null || sudo loginctl enable-linger "$me"; then
        linger=yes
    else
        echo "Lingering could not be turned on, so SnapLab runs only while you are signed in." \
             "Later: sudo loginctl enable-linger $me" >&2
    fi
    # Lingering starts the user manager in the background. A session without its own runtime folder (su, sudo -u)
    # reaches it through /run/user/<uid> once that exists.
    i=0
    while [ "$linger" = yes ] && [ "$i" -lt 10 ]; do
        if [ -z "${XDG_RUNTIME_DIR:-}" ] && [ -d "/run/user/$(id -u)" ]; then
            XDG_RUNTIME_DIR=/run/user/$(id -u); export XDG_RUNTIME_DIR
        fi
        systemctl --user show-environment >/dev/null 2>&1 && break
        i=$((i + 1)); sleep 1
    done
fi

# Running this again updates a SnapLab that is running: it stops here, and the service (or the launcher at the end)
# starts the new version. deploy.json tells the new version to write the replies the restart cut off again and to tell
# cut-off SnapCode sessions to go on (snaplab/deploy.py); data/stop is the same request as `snaplab.py stop`.
answers() { "$venv_python" -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$port/healthz', timeout=2)" 2>/dev/null; }
if answers && [ -d "$data_dir" ]; then
    echo 'Stopping the running SnapLab so the new version starts.'
    "$venv_python" -c 'import json, sys, time; open(sys.argv[1], "w").write(json.dumps({"hold": False, "resume": True, "written": time.time(), "by": "setup"}))' "$data_dir/deploy.json"
    : > "$data_dir/stop"
    i=0
    while answers && [ "$i" -lt 60 ]; do i=$((i + 1)); sleep 1; done
fi

# Start with the session (systemd user service on Linux, a LaunchAgent on macOS) and an app menu entry.
if [ "$os" = Linux ] && command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
    unit_dir="$HOME/.config/systemd/user"
    mkdir -p "$unit_dir"
    cat > "$unit_dir/snaplab.service" <<EOF
[Unit]
Description=SnapLab
After=network-online.target

[Service]
Environment=PATH=$node_dir/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart="$venv_python" "$install_dir/tools/launch.py" --data "$data_dir" --port $port --foreground
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
EOF
    systemctl --user daemon-reload
    systemctl --user enable snaplab.service >/dev/null 2>&1 || true
    systemctl --user restart snaplab.service || true
    if [ "$linger" = yes ]; then
        echo 'SnapLab starts with this computer and keeps running when you sign out (systemd user service "snaplab").'
    else
        echo 'SnapLab starts by itself when you sign in (systemd user service "snaplab").'
    fi
fi
if [ "$os" = Linux ]; then
    apps="$HOME/.local/share/applications"
    mkdir -p "$apps"
    cat > "$apps/snaplab.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=SnapLab
Comment=Open SnapLab in the browser
Exec="$venv_python" "$install_dir/tools/launch.py" --data "$data_dir" --port $port
Icon=$install_dir/web/icons/icon-512.png
Terminal=false
Categories=Utility;Network;
EOF
fi
# The SnapCode workspace on a Mac: a small Ubuntu VM made with Lima (tools/setup_mac_worker.sh).
if [ "$os" = Darwin ]; then
    answer=${SNAPLAB_WORKER:-}
    if [ -z "$answer" ] && [ -r /dev/tty ]; then
        printf '%s' 'Set up the SnapCode workspace now? It installs Lima and a small Ubuntu VM (about 6 GB of disk). [Y/n] '
        read answer < /dev/tty || answer=y
    fi
    case "$answer" in
        n|N|no|NO) echo 'Skipping the SnapCode workspace. Run this installer again with SNAPLAB_WORKER=yes to add it later.' ;;
        *) sh "$install_dir/tools/setup_mac_worker.sh" || echo 'SnapCode workspace: setup did not finish, so SnapCode stays off. Chat works.' >&2 ;;
    esac
fi
if [ "$os" = Darwin ]; then
    agents="$HOME/Library/LaunchAgents"
    mkdir -p "$agents"
    cat > "$agents/com.snaplab.app.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.snaplab.app</string>
  <key>ProgramArguments</key><array>
    <string>$venv_python</string><string>$install_dir/tools/launch.py</string>
    <string>--data</string><string>$data_dir</string><string>--port</string><string>$port</string><string>--foreground</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
</dict></plist>
EOF
    launchctl bootout "gui/$(id -u)/com.snaplab.app" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$agents/com.snaplab.app.plist" 2>/dev/null || true
    echo 'SnapLab starts by itself when you log in (LaunchAgent com.snaplab.app).'
fi

# The service just (re)started SnapLab: wait until it answers, so the launcher below opens it instead of starting a
# second copy on the same port.
if [ -f "$HOME/.config/systemd/user/snaplab.service" ] || [ -f "$HOME/Library/LaunchAgents/com.snaplab.app.plist" ]; then
    i=0
    until "$venv_python" -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$port/healthz', timeout=1)" 2>/dev/null; do
        i=$((i + 1)); [ "$i" -ge 40 ] && break; sleep 1
    done
fi
browser=""
if [ "${SNAPLAB_NO_BROWSER:-}" = 1 ]; then browser="--no-browser"
# No screen here (a Raspberry Pi reached over SSH): print the one-use link and how to reach it instead.
elif [ "$os" = Linux ] && [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then browser="--print-link"
fi
"$venv_python" "$install_dir/tools/launch.py" --data "$data_dir" --port "$port" $browser
trap - 0
