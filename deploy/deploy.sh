#!/usr/bin/env bash
# Ship code from the dev laptop to the Pi over Tailscale. Never ships secrets or data.
#   PI=pi-hostname deploy/deploy.sh          (PI = the Pi's Tailscale MagicDNS name)
set -euo pipefail
cd "$(dirname "$0")/.."
: "${PI:?Set PI to the Pi's Tailscale hostname, e.g. PI=commandcenter deploy/deploy.sh}"

echo "==> Tests"
python -m pytest -q || { echo "Tests failed; not deploying." >&2; exit 1; }

echo "==> Upload to staging"
rsync -az --delete \
  --exclude '.git/' --exclude 'venv/' --exclude '.venv/' --exclude '__pycache__/' --exclude '.pytest_cache/' \
  --exclude 'tests/' --exclude '.env' --exclude '.env.*' --exclude '*.db' --exclude '*.db-*' --exclude '*.db.enc' \
  --exclude '*.pem' --exclude '*.key' --exclude '*.crt' --exclude 'client_secret*.json' --exclude 'credentials*.json' \
  --exclude 'token*.json' --exclude 'backups/' \
  ./ "$PI:cc-stage/"

echo "==> Install on Pi"
ssh -t "$PI" 'set -e
  sudo rsync -a --delete --exclude venv --exclude ".env*" ~/cc-stage/ /opt/commandcenter/
  sudo chown -R root:root /opt/commandcenter && sudo chmod -R go-w /opt/commandcenter
  sudo /opt/commandcenter/venv/bin/pip install -q --only-binary=cryptography -r /opt/commandcenter/requirements.txt
  for u in commandcenter.service cc-job@.service cc-sync.timer cc-brief.timer cc-backup.timer; do
    sudo install -m 644 /opt/commandcenter/deploy/$u /etc/systemd/system/$u; done
  sudo systemctl daemon-reload
  sudo cc-flask init-db
  sudo systemctl restart commandcenter
  sleep 2
  systemctl --no-pager status commandcenter | head -5
  systemctl is-active --quiet commandcenter && echo "Deployed OK."'
