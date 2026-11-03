#!/usr/bin/env bash
# One-time install ON THE PI as root, from a checkout of this repo:
#   sudo bash deploy/install.sh
# Creates the service user, directories with strict permissions, the venv, units and timers.
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "Run as root (sudo)." >&2; exit 1; }
SRC="$(cd "$(dirname "$0")/.." && pwd)"
APP=/opt/commandcenter DATA=/var/lib/commandcenter ETC=/etc/commandcenter

echo "==> Packages"
dpkg -s python3-venv rsync >/dev/null 2>&1 || { apt-get update -q && DEBIAN_FRONTEND=noninteractive apt-get install -y -q python3-venv rsync; }
[[ -f $SRC/.env.example ]] || { echo "Missing $SRC/.env.example (bad copy?)" >&2; exit 1; }

echo "==> System user"
id commandcenter >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --no-create-home --shell /usr/sbin/nologin commandcenter

echo "==> Directories"
install -d -m 755 -o root -g root "$APP"
install -d -m 700 -o commandcenter -g commandcenter "$DATA" "$DATA/backups"
install -d -m 750 -o root -g commandcenter "$ETC"

echo "==> Code (root-owned, read-only to the service)"
rsync -a --delete --exclude venv --exclude .git --exclude tests --exclude '.env*' --exclude '*.db*' \
  --exclude '*.pem' --exclude '*.key' --exclude 'client_secret*.json' --exclude backups "$SRC/" "$APP/"
chown -R root:root "$APP"
chmod -R go-w "$APP"

echo "==> venv"
[[ -x $APP/venv/bin/python ]] || python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install -q --upgrade pip
"$APP/venv/bin/pip" install -q --only-binary=cryptography -r "$APP/requirements.txt"

echo "==> Env file (values filled in by the owner)"
if [[ ! -f $ETC/env ]]; then
  install -m 640 -o root -g commandcenter "$SRC/.env.example" "$ETC/env"
  sed -i "s|^CC_DB_PATH=.*|CC_DB_PATH=$DATA/cc.db|; s|^CC_BACKUP_DIR=.*|CC_BACKUP_DIR=$DATA/backups|" "$ETC/env"
  echo "    Created $ETC/env (640 root:commandcenter). Fill it in with: sudoedit $ETC/env"
fi
chown root:commandcenter "$ETC/env"; chmod 640 "$ETC/env"

echo "==> cc-flask helper (runs flask as the service user with the env loaded)"
install -m 755 /dev/stdin /usr/local/bin/cc-flask <<'SH'
#!/bin/sh
# Usage: sudo cc-flask <command>   e.g. sudo cc-flask set-password
[ "$(id -u)" -eq 0 ] || { echo "Use: sudo cc-flask $*" >&2; exit 1; }
exec runuser -u commandcenter -- /usr/bin/env -i HOME=/var/lib/commandcenter PATH=/usr/bin:/bin LANG=C.UTF-8 \
  sh -c 'set -a; . /etc/commandcenter/env; set +a; cd /opt/commandcenter && exec venv/bin/flask --app wsgi "$@"' cc-flask "$@"
SH

echo "==> Units"
for u in commandcenter.service cc-job@.service cc-sync.timer cc-brief.timer cc-backup.timer; do
  install -m 644 "$SRC/deploy/$u" "/etc/systemd/system/$u"
done
systemctl daemon-reload
systemctl enable commandcenter.service cc-sync.timer cc-brief.timer cc-backup.timer

cat <<MSG

Installed. Next steps (README "First run"):
  1. cd $APP && sudo venv/bin/python -m app.keygen   # copy the two values
  2. sudoedit $ETC/env                 # paste keys, fill the rest
  3. sudo cc-flask init-db
  4. sudo cc-flask set-password        # owner, in your own terminal
  5. sudo cc-flask setup-totp          # owner, in your own terminal
  6. sudo systemctl start commandcenter cc-sync.timer cc-brief.timer cc-backup.timer
  7. sudo tailscale serve --bg 8000    # tailnet-only HTTPS; never 'funnel'
MSG
