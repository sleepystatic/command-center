# Command Center

Private, single-user dashboard on a Raspberry Pi: **Finances** (Teller), **Daily Gmail brief** (rule-based), **Tasks**.
Reachable only over your tailnet via Tailscale Serve. Spec: `docs/HANDOFF.md`. Rules: `CLAUDE.md`.

> Steps marked 🔐 involve secrets. Run them **yourself, in your own terminal**, never inside a Claude session.
> Items marked **VERIFY** couldn't be checked from the build session (teller.io was outside its network allowlist).

---

## 0. Before you start — things to verify

| What | Where | How |
|---|---|---|
| Teller API base, Basic-auth scheme, `/accounts`, `/balances`, `/transactions?count=` | `app/constants.py` → `TELLER_*` | teller.io/docs/api |
| Teller Connect script URL and frame origins (CSP on `/finance/connect`) | `TELLER_CONNECT_*` in `app/constants.py` | teller.io/docs/guides/connect. If Connect is blocked, the browser console shows the CSP violation and the origin to add. |
| Teller `details.category` values | `TELLER_CATEGORY_MAP` | Teller transaction docs |
| Disconnected-enrollment error code | `TELLER_DISCONNECT_CODE_PREFIXES` | Teller error docs |
| Credit-account amount sign | `TELLER_INVERT_CREDIT_SIGN` | Go-live step 6 below |
| Developer tier is free for personal use | — | teller.io pricing |
| Banks supported (BMO, Farmers & Merchants) | — | `curl -s https://api.teller.io/institutions \| python3 -c "import sys,json;[print(i['id'],i['name']) for i in json.load(sys.stdin) if any(k in i['name'].lower() for k in ('bmo','farmers','capital one','wells','chase'))]"` |
| Google OAuth app in **Production** (Testing ⇒ refresh token dies after 7 days) | Google Cloud console | Section 4 |
| `tailscale serve --bg 8000` syntax, Tailnet Lock steps | — | tailscale.com/kb |

---

## 1. Dev laptop

```bash
git clone <this repo> && cd command-center
```

```bash
python3.11 -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt
```

```bash
pytest -q
```

Local run against the Teller **sandbox**, with a throwaway DB:

```bash
cp .env.example .env && flask --app wsgi gen-keys   # paste both values into .env
```

Then in `.env` set `CC_DB_PATH=./dev.db`, `TELLER_APP_ID=<your app id>`, `TELLER_ENV=sandbox`.

```bash
flask --app wsgi init-db && flask --app wsgi set-password && flask --app wsgi setup-totp
```

```bash
flask --app wsgi run --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`. Chromium and Firefox accept the `Secure` cookie on 127.0.0.1. Sandbox Connect uses Teller's test credentials (`username` / `password`).

---

## 2. Pi base setup

1. **Flash** Raspberry Pi OS Lite (64-bit, Bookworm) with Raspberry Pi Imager. In the advanced options, set a non-default username, paste your SSH **public** key, and disable password auth. Use a high-endurance SD card.
2. **Tailscale** on the Pi, the laptop and the phone:
   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh
   ```
   ```bash
   sudo tailscale up
   ```
   In the admin console: **disable key expiry for the Pi node only** (so the dashboard doesn't drop off the tailnet), and enable **Tailnet Lock** (`tailscale lock init …`, VERIFY current steps on tailscale.com/kb).
3. From the laptop, **SSH in over Tailscale** (`ssh <user>@<pi-tailscale-name>`), clone/copy this repo to the Pi, then:
   ```bash
   sudo bash deploy/harden.sh
   ```
   This sets up ufw (inbound only on `tailscale0`), key-only SSH with no root login, unattended-upgrades, and disables Bluetooth/Avahi. It also caps journald at 50 MB and checks time sync, which TOTP needs. It refuses to run if your SSH session isn't on the tailnet, so you can't lock yourself out.
4. Install:
   ```bash
   sudo bash deploy/install.sh
   ```

## 3. First run 🔐

```bash
sudo cc-flask gen-keys
```

```bash
sudoedit /etc/commandcenter/env
```

Fill in the two keys and the rest (see `.env.example`). Sessions are 12 h idle / 7 days max.

```bash
sudo cc-flask init-db
```

```bash
sudo cc-flask set-password
```

```bash
sudo cc-flask setup-totp
```

Scan the QR code, enter one code to confirm, then **close that terminal** (scroll-back holds the QR).

```bash
sudo systemctl start commandcenter cc-sync.timer cc-brief.timer cc-backup.timer
```

```bash
sudo tailscale serve --bg 8000
```

```bash
tailscale serve status && tailscale funnel status
```

Serve should show `https://<pi>.<tailnet>.ts.net → http://127.0.0.1:8000`. **Funnel must show nothing.** Never run `tailscale funnel`.

Open `https://<pi>.<tailnet>.ts.net` on your phone (with Tailscale connected) and sign in.

## 4. Gmail 🔐

1. In Google Cloud console, create a project, then enable **Gmail API**.
2. On the OAuth consent screen, choose User type **External** and add yourself. **Publish app → In production.** You'll see an "unverified app" warning when you consent; that's expected for a personal app. In *Testing* mode, refresh tokens expire after 7 days and the brief silently stops (VERIFY current policy).
3. Under Credentials, create an OAuth client ID of type **Desktop app** and download the JSON.
4. Copy it to the Pi:
   ```bash
   sudo install -m 600 -o commandcenter -g commandcenter client_secret.json /etc/commandcenter/google_client.json
   ```
   Set `GOOGLE_CLIENT_SECRETS_PATH=/etc/commandcenter/google_client.json` in the env file, then delete the downloaded copy.
5. From the laptop, open a tunnel:
   ```bash
   ssh -L 8765:localhost:8765 <user>@<pi-tailscale-name>
   ```
   Then, in that same SSH session:
   ```bash
   sudo cc-flask gmail-auth
   ```
   Open the printed URL in your laptop browser and approve **read-only** access. The token is stored Fernet-encrypted.
6. Optional: set `GMAIL_CLAUDE_BRIEF_QUERY` (a Gmail search such as `from:you subject:"Daily brief"`) to show an existing cloud brief on the Brief page.

## 5. Teller 🔐

1. Sign up at teller.io, create an application, and note the **Application ID**. Download the certificate and private key.
2. Copy them to the Pi:
   ```bash
   sudo install -d -m 750 -o root -g commandcenter /etc/commandcenter/teller
   ```
   ```bash
   sudo install -m 600 -o commandcenter -g commandcenter certificate.pem /etc/commandcenter/teller/cert.pem
   ```
   ```bash
   sudo install -m 600 -o commandcenter -g commandcenter private_key.pem /etc/commandcenter/teller/key.pem
   ```
   Set `TELLER_APP_ID`, `TELLER_CERT_PATH`, `TELLER_KEY_PATH`, and `TELLER_ENV=development` (real data, free tier). Then run `sudo systemctl restart commandcenter`.

## 6. Go-live checklist

1. **Money → Connect a bank** on your phone. Connect each bank; the first sync runs automatically.
2. **Accounts**: set each account's role (checking, savings, emergency_fund, card, ignore). For cards, set payoff order, APR, minimum payment and due day.
3. **Credit sign check:** find one card purchase you know about on **Transactions**. It must show as **negative**. If it's positive, flip `TELLER_INVERT_CREDIT_SIGN`, restart, and tap **Sync now**: amounts are re-normalized on re-sync. To also redo the auto-categories (payments versus refunds), go to Settings → Bank connections → Remove, then reconnect that card's bank.
4. **Settings**: payroll match text, set-asides, emergency-fund goal, and Business-bucket client domains/keywords.
5. **Bills** and **Upcoming costs**: enter them.
6. Import Notion tasks:
   ```bash
   sudo install -m 600 -o commandcenter tasks.csv /var/lib/commandcenter/tasks.csv
   ```
   ```bash
   sudo cc-flask import-notion /var/lib/commandcenter/tasks.csv
   ```
   ```bash
   sudo rm /var/lib/commandcenter/tasks.csv
   ```

From this point Claude sessions may only deploy code, run `systemctl status`, and run `journalctl -n 50 -u commandcenter -u 'cc-job@*'`.

## 7. Acceptance checks (Step 5)

From another device on the **home LAN** (not the tailnet), run each of these. Expected: `nmap` reports no open ports, and `curl` fails.

```bash
nmap -p- <pi-lan-ip>
```

```bash
curl -m 5 http://<pi-lan-ip>:8000
```

Over Tailscale, expect only 22 and 443:

```bash
nmap -p 1-65535 <pi-tailscale-ip>
```

On the Pi, `tailscale funnel status` must be empty:

```bash
tailscale funnel status
```

Confirm the app listens on 127.0.0.1:8000 only:

```bash
sudo ss -ltnp | grep 8000
```

Check file permissions. Expected: DB 600, backups 600, env 640, certs 600, code root-owned.

```bash
sudo stat -c '%a %U:%G %n' /var/lib/commandcenter/cc.db /var/lib/commandcenter/backups/* /etc/commandcenter/env /etc/commandcenter/teller/*
```

Confirm the code isn't writable by the service user (no output means OK):

```bash
sudo -u commandcenter test -w /opt/commandcenter/wsgi.py && echo "BAD: code writable"
```

Check memory. Expected: MemoryCurrent under 300 MB.

```bash
systemctl show commandcenter -p MemoryCurrent
```

Backup → restore drill:

```bash
sudo systemctl start cc-job@backup.service && sudo ls -l /var/lib/commandcenter/backups
```

```bash
sudo cc-flask restore /var/lib/commandcenter/backups/cc-YYYYMMDD.db.enc --to /var/lib/commandcenter/restore-test.db
```

```bash
sudo rm /var/lib/commandcenter/restore-test.db
```

Reboot, then confirm the service and timers came back:

```bash
sudo reboot
```

```bash
systemctl is-active commandcenter && systemctl list-timers 'cc-*'
```

## 8. Operations

- **Deploy from the laptop:** `PI=<pi-tailscale-name> deploy/deploy.sh`. It runs the tests, rsyncs code without secrets or data, pip-installs, runs `init-db` (idempotent) and restarts.
- **Logs:**
  ```bash
  journalctl -n 50 -u commandcenter -u 'cc-job@*'
  ```
  Logs contain counts and error codes only.
- **Jobs:** sync at 06:00 and 18:00, brief at 06:30, backup at 03:00 (Pacific). All are `Persistent=true`, so they catch up after downtime.
- **USB backups:** mount a drive at `/mnt/cc-backup` and set `CC_BACKUP_USB_DIR=/mnt/cc-backup`. The newest 14 encrypted backups are copied there.
- **Restore after SD failure:** reflash, then run sections 2–3 with the **same `CC_ENCRYPTION_KEY`** (keep it in your password manager). Copy the `.db.enc` file in, then:
  ```bash
  sudo systemctl stop commandcenter
  ```
  ```bash
  sudo cc-flask restore <file>
  ```
  ```bash
  sudo systemctl start commandcenter
  ```
- **Lost phone:** Settings → **Log out everywhere** (or `sudo cc-flask set-password`, which also logs out every session). Rerun `setup-totp` to rotate the TOTP secret.
