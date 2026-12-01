#!/bin/sh
# Prepare the SnapCode workspace on this Linux PC (Debian, Ubuntu or Raspberry Pi OS with systemd; x86-64 or ARM64).
# install.sh runs it with sudo:
#
#     sudo sh tools/setup_linux_worker.sh <SnapLab's public key file>
#
# It creates a separate, locked "snaplab" account for SnapCode jobs, installs the desktop tools, Pi, Codex and Chrome
# for it (tools/setup_worker.sh), and lets SnapLab reach it over SSH from this PC only (127.0.0.1, SnapLab's own key).
# Jobs run inside Bubblewrap in that account, the same isolation as on the WSL worker and on a separate Linux PC.
set -eu
[ "$(id -u)" -eq 0 ] || { echo 'Run this with sudo.' >&2; exit 1; }
key_file=${1:-}
[ -n "$key_file" ] && [ -f "$key_file" ] || { echo 'Give the public key file SnapLab made (install.sh does this).' >&2; exit 1; }
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
command -v apt-get >/dev/null 2>&1 || { echo 'This script supports Debian and Ubuntu (apt). See docs/linux.md for other distributions.' >&2; exit 1; }
[ -d /run/systemd/system ] || { echo 'SnapCode needs systemd (it limits the memory jobs may use).' >&2; exit 1; }
arch=$(dpkg --print-architecture)
case "$arch" in
  amd64|arm64) ;;
  *) echo "This is a 32-bit or uncommon system ($arch). Codex and Google Chrome need 64-bit x86 or ARM," \
          'so SnapCode will miss them. On a Raspberry Pi, install the 64-bit Raspberry Pi OS.' >&2 ;;
esac
export DEBIAN_FRONTEND=noninteractive

# Raspberry Pi kernels start with the memory controller off (cgroup_disable=memory), and then the memory limits for
# SnapCode jobs do nothing. Raspberry Pi's documented switch, cgroup_enable=memory, turns it on from the next start.
if ! grep -qw memory /sys/fs/cgroup/cgroup.controllers 2>/dev/null; then
  boot_cmdline=/boot/firmware/cmdline.txt
  [ -f "$boot_cmdline" ] || boot_cmdline=/boot/cmdline.txt
  if grep -qw 'cgroup_disable=memory' /proc/cmdline && [ -f "$boot_cmdline" ]; then
    if ! grep -qw 'cgroup_enable=memory' "$boot_cmdline"; then
      cp -p "$boot_cmdline" "$boot_cmdline.before-snaplab"
      sed -i '1 s/$/ cgroup_enable=memory/' "$boot_cmdline"
    fi
    echo "Restart this computer once: SnapCode's memory limits start then (cgroup_enable=memory is in $boot_cmdline)."
  else
    echo 'This system has no cgroup memory controller, so SnapCode jobs run without memory limits.' >&2
  fi
fi
echo 'Installing SSH, Bubblewrap, Python and Node.js for the SnapCode account.'
apt-get update
apt-get install -y --no-install-recommends openssh-server openssh-client bubblewrap python3 python-is-python3 \
  nodejs npm curl ca-certificates git iproute2 procps
id snaplab >/dev/null 2>&1 || useradd -m -s /bin/bash snaplab
passwd -l snaplab >/dev/null
home=$(getent passwd snaplab | cut -d: -f6)

# Ubuntu 24.04 can forbid unprivileged user namespaces, which Bubblewrap needs. Allow them for bwrap only.
if ! runuser -u snaplab -- bwrap --ro-bind / / --unshare-user --unshare-pid --dev /dev --proc /proc true 2>/dev/null; then
  if [ -d /etc/apparmor.d ] && command -v apparmor_parser >/dev/null 2>&1; then
    cat > /etc/apparmor.d/snaplab-bwrap <<'EOF'
abi <abi/4.0>,
include <tunables/global>
profile snaplab-bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
}
EOF
    # An older AppArmor (Debian 12) does not know this profile; it is removed again so AppArmor still starts at boot.
    apparmor_parser -r /etc/apparmor.d/snaplab-bwrap || rm -f /etc/apparmor.d/snaplab-bwrap
  fi
  runuser -u snaplab -- bwrap --ro-bind / / --unshare-user --unshare-pid --dev /dev --proc /proc true \
    || { echo 'Bubblewrap cannot create a sandbox on this system, so SnapCode stays off. Unprivileged user namespaces' \
              'must be allowed (sysctl user.max_user_namespaces, and kernel.unprivileged_userns_clone=1 on Debian).' \
              'See docs/linux.md.' >&2; exit 1; }
fi

echo 'Installing the desktop tools, Pi and resource limits for the SnapCode account.'
# setup_worker.sh runs part of itself as the snaplab account, which cannot read the installing user's home folder.
install -d -m 755 /opt/snaplab
install -m 644 "$here/setup_worker.sh" /opt/snaplab/setup_worker.sh
sh /opt/snaplab/setup_worker.sh snaplab
echo 'Installing Codex for the SnapCode account.'
runuser -u snaplab -- sh -c 'export PATH="$HOME/.local/bin:$PATH"; npm install --global --prefix "$HOME/.local" @openai/codex'
# The browser for computer use must not be a snap (snaps do not start inside Bubblewrap; Ubuntu's chromium-browser
# package is one). Google Chrome comes from Google's own repository on x86-64 and ARM64 (Raspberry Pi included) and
# updates with the system; elsewhere the distribution's chromium package is used. Jobs find it as
# /usr/local/bin/chromium, and the sandbox shows /opt/google/chrome read-only.
if [ ! -x /opt/google/chrome/chrome ]; then
  case "$arch" in
    amd64|arm64)
      echo 'Installing Google Chrome for computer use.'
      curl --fail --location --output /tmp/snaplab-chrome.deb \
        "https://dl.google.com/linux/direct/google-chrome-stable_current_$arch.deb"
      apt-get install -y --no-install-recommends /tmp/snaplab-chrome.deb
      rm -f /tmp/snaplab-chrome.deb ;;
    *)
      if [ ! -x /usr/lib/chromium/chromium ] && apt-cache show chromium >/dev/null 2>&1; then
        echo 'Installing Chromium for computer use.'
        apt-get install -y --no-install-recommends chromium || echo 'Chromium could not be installed.' >&2
      fi ;;
  esac
fi
if [ ! -e /usr/local/bin/chromium ]; then
  for browser in /opt/google/chrome/chrome /usr/lib/chromium/chromium; do
    if [ -x "$browser" ]; then ln -s "$browser" /usr/local/bin/chromium; break; fi
  done
fi

# SSH: this key, from this PC only, with remote port forwarding (SnapLab's translator) and nothing else.
install -d -m 700 -o snaplab -g snaplab "$home/.ssh"
# SNAPLAB_SSH_FROM: a Mac's Lima VM sees the connection arrive through Lima's forward, so its script passes '*'.
from=${SNAPLAB_SSH_FROM:-127.0.0.1,::1}
if [ "$from" = '*' ]; then options='restrict,port-forwarding'; else options="from=\"$from\",restrict,port-forwarding"; fi
printf '%s %s\n' "$options" "$(head -n 1 "$key_file")" > "$home/.ssh/authorized_keys"
chown snaplab:snaplab "$home/.ssh/authorized_keys"
chmod 600 "$home/.ssh/authorized_keys"
systemctl enable --now ssh 2>/dev/null || systemctl enable --now sshd
echo 'The SnapCode workspace is ready.'
