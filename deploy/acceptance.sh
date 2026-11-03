#!/usr/bin/env bash
# Pi-side acceptance checks (Step 5). Run ON THE PI:  sudo bash /opt/commandcenter/deploy/acceptance.sh
# Prints a report with no secrets, amounts, names or email content: safe to paste to Claude.
# The LAN-side nmap/curl checks are run from the laptop (docs/PI_SETUP.md phase I).
set -uo pipefail
[[ $EUID -eq 0 ]] || { echo "Run with sudo." >&2; exit 1; }

pass=0 fail=0
ok()  { echo "PASS $*"; pass=$((pass+1)); }
bad() { echo "FAIL $*"; fail=$((fail+1)); }
hdr() { echo; echo "== $*"; }

hdr "Listeners (anything not loopback/tailscale is a FAIL)"
ss -H -ltnu | awk '{print $1, $5}' | sort -u
if ss -H -ltn | awk '{print $4}' | grep -qE '^(0\.0\.0\.0|\*|\[::\]):8000$|^[0-9.]+:8000$' && \
   ! ss -H -ltn | awk '{print $4}' | grep -qE '^127\.0\.0\.1:8000$'; then bad "app not bound to 127.0.0.1:8000"
elif ss -H -ltn | awk '{print $4}' | grep -qE '^127\.0\.0\.1:8000$'; then ok "app bound to 127.0.0.1:8000 only"
else bad "nothing listening on 127.0.0.1:8000"; fi

hdr "Tailscale"
if tailscale funnel status 2>&1 | grep -qiE 'funnel on|\(Funnel on\)'; then bad "Funnel is ON"; else ok "Funnel off"; fi
tailscale serve status 2>&1 | sed 's/^/  /'
tailscale serve status 2>&1 | grep -q '127.0.0.1:8000' && ok "Serve -> 127.0.0.1:8000" || bad "Serve not pointing at 127.0.0.1:8000"

hdr "Firewall"
ufw status verbose | sed 's/^/  /'
ufw status verbose | grep -q 'Default: deny (incoming)' && ok "ufw default deny incoming" || bad "ufw default not deny"
[[ $(ufw status | grep -cE 'ALLOW' ) -gt 0 && $(ufw status | grep -E 'ALLOW' | grep -vc 'tailscale0') -eq 0 ]] \
  && ok "only tailscale0 allowed in" || bad "ufw allows something other than tailscale0"

hdr "SSH"
sshd -T 2>/dev/null | grep -E '^(passwordauthentication|kbdinteractiveauthentication|permitrootlogin) ' | sed 's/^/  /'
sshd -T 2>/dev/null | grep -q '^passwordauthentication no' && ok "ssh password auth off" || bad "ssh password auth ON"
sshd -T 2>/dev/null | grep -q '^permitrootlogin no' && ok "ssh root login off" || bad "ssh root login allowed"

hdr "Permissions"
for f in /var/lib/commandcenter /var/lib/commandcenter/cc.db /etc/commandcenter /etc/commandcenter/env \
         /etc/commandcenter/teller/cert.pem /etc/commandcenter/teller/key.pem /etc/commandcenter/google_client.json; do
  [[ -e $f ]] && stat -c '  %a %U:%G %n' "$f" || echo "  (missing) $f"
done
chk() { [[ -e $2 ]] && [[ $(stat -c '%a' "$2") == "$1" ]] && ok "$2 is $1" || bad "$2 should be $1"; }
chk 700 /var/lib/commandcenter; chk 600 /var/lib/commandcenter/cc.db; chk 640 /etc/commandcenter/env
[[ -e /etc/commandcenter/teller/key.pem ]] && chk 600 /etc/commandcenter/teller/key.pem
[[ -e /etc/commandcenter/teller/cert.pem ]] && chk 600 /etc/commandcenter/teller/cert.pem
[[ -e /etc/commandcenter/google_client.json ]] && chk 600 /etc/commandcenter/google_client.json
if find /var/lib/commandcenter/backups -name 'cc-*.db.enc' ! -perm 600 | grep -q .; then bad "a backup is not 600"; else ok "backups 600"; fi
runuser -u commandcenter -- test -w /opt/commandcenter/wsgi.py && bad "code writable by service user" || ok "code read-only to service user"

hdr "Services"
systemctl is-active --quiet commandcenter && ok "commandcenter active" || bad "commandcenter not active"
for t in cc-sync cc-brief cc-backup; do systemctl is-enabled --quiet $t.timer && ok "$t.timer enabled" || bad "$t.timer not enabled"; done
systemctl list-timers 'cc-*' --no-pager | sed 's/^/  /'
mem=$(systemctl show commandcenter -p MemoryCurrent --value)
[[ $mem =~ ^[0-9]+$ ]] && { mb=$((mem/1024/1024)); [[ $mb -lt 300 ]] && ok "memory ${mb} MB (< 300)" || bad "memory ${mb} MB"; }
timedatectl show -p NTPSynchronized --value | grep -q yes && ok "clock synchronized" || bad "clock not synchronized"

hdr "Backup -> restore drill"
systemctl start cc-job@backup.service && ok "backup job ran" || bad "backup job failed"
newest=$(ls -1t /var/lib/commandcenter/backups/cc-*.db.enc 2>/dev/null | head -1)
if [[ -n $newest ]]; then
  t=/var/lib/commandcenter/restore-drill.db
  if yes | cc-flask restore "$newest" --to "$t" >/dev/null 2>&1 && [[ -s $t ]]; then ok "restore of $(basename "$newest") works"; else bad "restore failed"; fi
  rm -f "$t"
else bad "no backup file found"; fi

hdr "App doctor"
cc-flask doctor --online | sed 's/^/  /'

hdr "Recent app logs (counts/codes only by design)"
journalctl -n 30 -u commandcenter -u 'cc-job@*' --no-pager -o short-iso | sed 's/^/  /'

echo; echo "RESULT: $pass passed, $fail failed"
