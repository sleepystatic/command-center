# Command Center

Private, single-user dashboard on a Raspberry Pi: **Finances** (Plaid), **Daily Gmail brief** (rule-based), **Tasks**.
Reachable only over your tailnet via Tailscale Serve. Spec: `docs/HANDOFF.md`. Rules: `CLAUDE.md`.

**Setup, go-live and acceptance checks: [`docs/PI_SETUP.md`](docs/PI_SETUP.md)** (Windows 11 + WSL, step by step).

> Steps marked 🔐 involve secrets. Run them **yourself, in your own terminal**, never inside a Claude session.

## Bank data: Plaid (Trial plan)

Teller's public sign-up appeared closed in November 2026, so bank data comes from **Plaid's free Trial plan**. It gives real bank data for up to **10 bank logins, for life**; removing one doesn't free its slot. The Teller code is kept and selectable with `BANK_PROVIDER=teller`.

Verified against plaid.com/docs on 2026-11-05:
- **Auth:** `client_id` + `secret` in the request body.
- **Sign:** positive amount = money out, so the app negates every amount. No sign flags are needed.
- **Sync:** `/transactions/sync` with a cursor. Pending→posted arrives as removed + added with `pending_transaction_id`, so nothing is double-counted, and a manual category on the pending row carries over. On `TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION` the whole page loop restarts.
- **Errors:** `ITEM_LOGIN_REQUIRED` and similar → the bank shows a **Reconnect** button (Link update mode, which uses no new slot). `PRODUCT_NOT_READY` is not an error.
- **Liabilities** (optional product): card APR, minimum payment and due day fill `*_auto` columns. The owner's own entries always win.
- **OAuth banks** (Chase, Capital One, Wells Fargo): on the Trial plan, no compliance registration or Security Questionnaire is needed. On web, Link opens the bank login in a popup or new tab; no redirect URI is configured.
- **Link CSP:** the Plaid script is allowed by a per-response **nonce** plus its exact URL; no `'unsafe-inline'` scripts. Plaid's UI also needs `style-src-attr 'unsafe-inline'` (inline style *attributes*, which can't run code) on `/finance/connect` only; **this exception is pending owner approval** (CLAUDE.md rule 5). One harmless console error from a Plaid style probe is expected.

| Check at go-live | Why | Fix |
|---|---|---|
| `sudo cc-flask doctor --online` → `plaid keys accepted` | Wrong secret or environment | Use the **Production** secret with `PLAID_ENV=production` |
| Google OAuth app **In production** | Testing mode ⇒ refresh token dies after 7 days | Publish the app |

## Development (WSL on the Windows laptop)

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt
```

```bash
pytest -q
```

Local run against the Plaid **sandbox** (fake banks), with a throwaway DB. First generate keys:

```bash
cp .env.example .env && python3 -m app.keygen
```

Paste both keys into `.env` and set `CC_DB_PATH=./dev.db`, `PLAID_CLIENT_ID`, `PLAID_SECRET` (the **Sandbox** secret) and `PLAID_ENV=sandbox`. Then:

```bash
flask --app wsgi init-db && flask --app wsgi set-password && flask --app wsgi setup-totp
```

```bash
flask --app wsgi run --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` in the Windows browser (mirrored networking). Plaid sandbox login: `user_good` / `pass_good` (code `1234` if asked).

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
