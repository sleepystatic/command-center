# Command Center

Private, single-user dashboard on a Raspberry Pi: **Finances** (Teller), **Daily Gmail brief** (rule-based), **Tasks**.
Reachable only over your tailnet via Tailscale Serve. Spec: `docs/HANDOFF.md`. Rules: `CLAUDE.md`.

**Setup, go-live and acceptance checks: [`docs/PI_SETUP.md`](docs/PI_SETUP.md)** (Windows 11 + WSL, step by step).

> Steps marked 🔐 involve secrets. Run them **yourself, in your own terminal**, never inside a Claude session.

## What was verified, and what's checked at go-live

Teller details were verified against teller.io/docs on 2026-11-03:
- auth (HTTP Basic token + mTLS outside sandbox)
- endpoints and `count`
- category list
- error codes (404 `enrollment.disconnected*` and 403 → reconnect; 410 → closed account skipped)
- Connect script URL
- the nonce + ED25519 signature scheme

Still checked once at go-live (PI_SETUP phase H):

| What | Why | Fix if wrong |
|---|---|---|
| Teller Connect frame origins | Not documented. CSP may block one. | Send the browser console error; the origin goes in `TELLER_CONNECT_*` in `app/constants.py` |
| Amount sign, card and checking | Teller documents amounts only as "signed" | Flip `TELLER_INVERT_CREDIT_SIGN` / `TELLER_INVERT_DEPOSITORY_SIGN`, then Sync now |
| Signing-key format | The dashboard key format isn't documented; PEM, base64 DER and raw base64 are all accepted | Clear `TELLER_SIGNING_KEY` to connect, then report the error |
| Google OAuth app **In production** | Testing mode ⇒ refresh token dies after 7 days | Publish the app |

## Development (WSL on the Windows laptop)

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt
```

```bash
pytest -q
```

Local run against the Teller **sandbox**, with a throwaway DB. First generate keys:

```bash
cp .env.example .env && flask --app wsgi gen-keys
```

Paste both keys into `.env` and set `CC_DB_PATH=./dev.db`, `TELLER_APP_ID=<your app id>` and `TELLER_ENV=sandbox`. Then:

```bash
flask --app wsgi init-db && flask --app wsgi set-password && flask --app wsgi setup-totp
```

```bash
flask --app wsgi run --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` in the Windows browser (mirrored networking). Sandbox Connect uses Teller's test credentials (`username` / `password`).

## How paychecks are detected

A paycheck is a deposit to a **checking**-role account categorized **Income** and at least the "Minimum paycheck amount" set in Settings. For paper checks deposited by phone at BMO or Chase, set the deposit's category to **Income** once on Transactions. Sync never overwrites a manual category. Mark other checks **Side Income**. The optional "deposit text" setting also counts matching deposits as paychecks.

## Operations

- **Health check:** run `sudo cc-flask doctor --online`. It prints PASS/WARN/FAIL lines with no secrets or personal data, so the output is safe to share. The full acceptance report comes from `sudo bash /opt/commandcenter/deploy/acceptance.sh`.

- **Deploy from the laptop:** `PI=<you>@commandcenter deploy/deploy.sh` (from WSL). It runs the tests, rsyncs code without secrets or data, pip-installs, runs `init-db` (idempotent) and restarts.
- **Logs:**
  ```bash
  journalctl -n 50 -u commandcenter -u 'cc-job@*'
  ```
  Logs contain counts and error codes only.
- **Jobs:** sync at 06:00 and 18:00, brief at 06:30, backup at 03:00 (Pacific). All are `Persistent=true`, so they catch up after downtime.
- **USB backups:** mount a drive at `/mnt/cc-backup` and set `CC_BACKUP_USB_DIR=/mnt/cc-backup`. The newest 14 encrypted backups are copied there.
- **Restore after SD failure:** reflash, then run docs/PI_SETUP.md phases B–E with the **same `CC_ENCRYPTION_KEY`** (keep it in your password manager). Copy the `.db.enc` file in, then:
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
