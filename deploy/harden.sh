#!/usr/bin/env bash
# One-time Pi hardening. Run ON THE PI as root, while connected OVER TAILSCALE (not the LAN),
# because inbound traffic is restricted to tailscale0 at the end.
#   sudo bash deploy/harden.sh
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "Run as root (sudo)." >&2; exit 1; }
command -v tailscale >/dev/null || { echo "Install and log in to Tailscale first (see README)." >&2; exit 1; }
ip link show tailscale0 >/dev/null 2>&1 || { echo "tailscale0 interface not found. Is Tailscale up?" >&2; exit 1; }

# Safety: refuse to lock ourselves out if this SSH session isn't coming over the tailnet.
# sudo's env_reset drops SSH_CONNECTION, so fall back to the login record of this terminal.
client_ip="${SSH_CONNECTION%% *}"
if [[ -z $client_ip ]]; then
  client_ip=$(who -m --ips 2>/dev/null | awk '{print $NF}' | tr -d '()')
fi
if [[ "${1:-}" != "--i-am-on-tailscale" ]]; then
  if [[ -z $client_ip ]]; then
    echo "Can't tell where this session comes from. If you're on the Pi's own keyboard/screen or certain you're" >&2
    echo "connected over Tailscale, rerun with: sudo bash $0 --i-am-on-tailscale" >&2
    exit 1
  fi
  if ! python3 -c "import ipaddress,sys; a=ipaddress.ip_address(sys.argv[1]); sys.exit(0 if any(a in ipaddress.ip_network(n) for n in ('100.64.0.0/10','fd7a:115c:a1e0::/48')) else 1)" "$client_ip"; then
    echo "This SSH session comes from $client_ip, not Tailscale. Reconnect with: ssh <you>@<pi-tailscale-name>, then rerun." >&2
    exit 1
  fi
  echo "Session is on Tailscale ($client_ip). Continuing."
fi

echo "==> Packages"
apt-get update -q
DEBIAN_FRONTEND=noninteractive apt-get install -y -q ufw unattended-upgrades rsync python3-venv

echo "==> Firewall: deny all inbound except tailscale0"
ufw --force reset >/dev/null
ufw default deny incoming
ufw default allow outgoing
ufw allow in on tailscale0
ufw --force enable
ufw status verbose

echo "==> sshd: keys only, no root"
install -m 644 /dev/stdin /etc/ssh/sshd_config.d/10-commandcenter.conf <<'CONF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
PubkeyAuthentication yes
X11Forwarding no
CONF
sshd -t
systemctl reload ssh

echo "==> Unattended upgrades"
install -m 644 /dev/stdin /etc/apt/apt.conf.d/20auto-upgrades <<'CONF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
CONF
install -m 644 /dev/stdin /etc/apt/apt.conf.d/52commandcenter-unattended <<'CONF'
Unattended-Upgrade::Origins-Pattern {
        "origin=Debian,codename=${distro_codename},label=Debian";
        "origin=Debian,codename=${distro_codename},label=Debian-Security";
        "origin=Debian,codename=${distro_codename}-security,label=Debian-Security";
        "origin=Raspberry Pi Foundation,codename=${distro_codename}";
        "origin=Tailscale";
};
Unattended-Upgrade::Automatic-Reboot "false";
CONF
systemctl enable --now unattended-upgrades

echo "==> Disable Bluetooth and Avahi"
for svc in bluetooth hciuart avahi-daemon avahi-daemon.socket; do
  systemctl disable --now "$svc" 2>/dev/null || true
  systemctl mask "$svc" 2>/dev/null || true
done
CFG=/boot/firmware/config.txt; [[ -f $CFG ]] || CFG=/boot/config.txt
grep -q '^dtoverlay=disable-bt' "$CFG" || echo 'dtoverlay=disable-bt' >> "$CFG"

echo "==> journald caps"
mkdir -p /etc/systemd/journald.conf.d
install -m 644 /dev/stdin /etc/systemd/journald.conf.d/50-commandcenter.conf <<'CONF'
[Journal]
SystemMaxUse=50M
CONF
systemctl restart systemd-journald

echo "==> Time sync (TOTP depends on it)"
systemctl enable --now systemd-timesyncd
timedatectl set-ntp true
timedatectl set-timezone America/Los_Angeles
timedatectl | grep -E "synchronized|NTP service|Time zone"

echo "==> Funnel must be off"
tailscale funnel status 2>&1 | head -5 || true

echo
echo "Hardening done. Reboot later to apply the Bluetooth overlay: sudo reboot"
