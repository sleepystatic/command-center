#!/usr/bin/env bash
# Ship code from the dev laptop (WSL on Windows) to the Pi over Tailscale. Never ships secrets or data.
#   PI=user@pi-hostname deploy/deploy.sh     (pi-hostname = the Pi's Tailscale MagicDNS name)
# First run on a fresh Pi only stages the code and runs deploy/install.sh; see docs/PI_SETUP.md.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${PI:?Set PI=you@pi-tailscale-name, e.g. PI=me@commandcenter deploy/deploy.sh}"

echo "==> Tests"
python3 -m pytest -q || { echo "Tests failed; not deploying." >&2; exit 1; }

echo "==> Make sure the Pi has rsync (fresh Pi OS Lite may not)"
ssh "$PI" 'command -v rsync >/dev/null || { sudo apt-get update -q && sudo apt-get install -y -q rsync; }'

echo "==> Upload to staging"
rsync -az --delete \
  --include '.env.example' \
  --exclude '.git/' --exclude 'venv/' --exclude '.venv/' --exclude '__pycache__/' --exclude '.pytest_cache/' \
  --exclude 'tests/' --exclude '.env' --exclude '.env.*' --exclude '*.db' --exclude '*.db-*' --exclude '*.db.enc' \
  --exclude '*.pem' --exclude '*.key' --exclude '*.crt' --exclude 'client_secret*.json' --exclude 'credentials*.json' \
  --exclude 'token*.json' --exclude 'backups/' \
  ./ "$PI:cc-stage/"

echo "==> Install on Pi"
ssh -t "$PI" 'set -e
  if [ ! -x /opt/commandcenter/venv/bin/python ]; then
    echo "First deploy: running install.sh"
    sudo bash ~/cc-stage/deploy/install.sh
    exit 0
  fi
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
