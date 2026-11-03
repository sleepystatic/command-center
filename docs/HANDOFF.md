# Command Center — Claude Code Handoff

**Status:** Architecture approved by the owner. v1 built in session 1 (Steps 1–4 + deploy files). Steps 5–6 are run from the owner's laptop / Pi.
Standing rules: see `CLAUDE.md` (Section 0 of the original handoff).

---

## 1. Project Summary

Command Center is a private, single-user, self-hosted web dashboard running on the owner's Raspberry Pi. Version 1 has three modules:

- **Finances:** bank transactions and balances synced via the Teller API, auto-categorized, with a per-paycheck budget, credit utilization tracking, bills, and irregular-cost planning.
- **Daily Gmail brief:** a rule-based summary of the last 24 hours of email (no LLM in v1), built from headers and snippets only.
- **Tasks and priorities:** a task system with priority tiers, quick-add syntax, recurring tasks, and a ranked "Today" view. Bills automatically generate tasks.

**Stack:** Python 3.11, Flask (app factory + blueprints), Jinja server-rendered templates, minimal vanilla JS, SQLite (WAL mode), gunicorn (2 workers), systemd service + timers, Tailscale Serve for HTTPS.

**Target hardware:** Raspberry Pi 3B (1 GB RAM, SD card), Raspberry Pi OS Lite 64-bit (Bookworm), headless.

### Owner context
- Single owner and only user. Comfortable with Flask. Phone-first UI.
- **$0 budget**: Teller free Developer tier, free Gmail API, Tailscale free personal plan only.
- Task priority ranking (area tiers): **1** stop money leaks (fees, debt, bills) → **2** make more money → **3** keep vehicles running → **4** creative projects.
- Real figures are entered through the Settings UI after deployment. **Do not hardcode or seed any personal figures.** Every budget default is 0 or blank.

## 3. Data Model

See `app/schema.sql` (authoritative). SQLite at `CC_DB_PATH`, mode 600, owned by `commandcenter`. Pragmas: WAL, foreign_keys=ON, busy_timeout=5000. Plain `sqlite3`, no ORM.

Access control layers: network (Tailscale + firewall), app (password + TOTP, default-deny guard), OS (dedicated user, file perms, systemd sandbox).

### Categories (`constants.py`, single source)
Groceries, Gas & Auto, Eating Out, Bills & Subscriptions, Shopping & Personal, Business, Health, Fees & Interest, Rent, Insurance, Debt Payment, Transfer, Income, Side Income, Other.
`EXCLUDED_FROM_SPENDING = {Rent, Insurance, Debt Payment, Transfer, Income, Side Income}`. Fees & Interest counts as spending and is surfaced as "money leaks this month."

### Categorization precedence (first match wins)
1. `category_source='manual'` → never overwritten.
2. Merchant rule: case-insensitive substring on counterparty, falling back to description.
3. Transfer detection: on `card` accounts, positive amount with "payment" in description → Transfer (checking outflow matched by seeded rule → Debt Payment). Other positive card amounts are refunds and keep the mapped category.
4. Teller `details.category` map (see `constants.py`, marked VERIFY).

## 4. Key Flows (summary — the code is authoritative)
- **Login:** lockout (5 fails / 15 min) checked before credentials; scrypt password + TOTP (`valid_window=1`) with replay protection via `totp_last_step`; `session.clear()` then `uid`,`v`,`iat`,`seen`; guard checks version, idle (`CC_SESSION_IDLE_HOURS`, 12) and max age (`CC_SESSION_MAX_DAYS`, 7); "log out everywhere" bumps `session_version`; cookie `__Host-cc`, Secure, HttpOnly, SameSite=Strict. No signup route.
- **Bank sync:** per `ok` enrollment: accounts upsert (never touching owner fields) → balances → transactions (posted upserted by id; pending for that account deleted and re-inserted) → categorize → bills→tasks → `sync_log` (counts/codes only). Disconnected → `status='reconnect'`. Credit sign controlled by `TELLER_INVERT_CREDIT_SIGN`; verify at go-live with one known purchase.
- **Budget per paycheck:** paycheck = positive txn on `checking`-role account matching `payroll_match`; period = paycheck → next paycheck (or +14d); living = paycheck − allocations; spent excludes `EXCLUDED_FROM_SPENDING`; card purchase alert; utilization (limit_override else ledger+available); payoff target = lowest `payoff_order` with balance > 0; EF vs goal; upcoming per paycheck = max(needed−saved,0)/max(ceil(days/14),1). Weekly summary contains category totals, budget left, utilization %, fees/interest only.
- **Gmail brief:** `gmail.readonly`, owner runs `flask gmail-auth` via `ssh -L 8765:localhost:8765`; REST via `AuthorizedSession` (no google-api-python-client); `newer_than:1d`, metadata From/Subject/Date; buckets Money → Business → Deadlines → Needs reply → category counts; optional Claude-brief body (HTML stripped, rendered escaped); prune messages > 14 d, briefs > 30 d.
- **Tasks:** quick-add `!1-4 #area ^today|^tom|^mon..^sun|^YYYY-MM-DD|^+Nd *daily|*weekdays|*weekly|*monthly`; effective priority = task priority → area tier → 4; Today ranking overdue → due today → doing → priority → due → created, top 12; recurrence with month-end clamp; bills → tasks `Pay {name} (~$amount)`, completing sets `last_paid_month`; `flask import-notion <csv>`.
- **Teller Connect:** `/finance/connect` alone gets widened CSP; POST JSON with `X-CSRFToken`; token verified with `GET /accounts` before saving.

## 5. CLI
`init-db`, `set-password` (owner), `setup-totp` (owner), `gmail-auth` (owner), `sync`, `brief`, `backup`, `restore <file>` (owner), `import-notion <csv>` (owner), `gen-keys` (owner).

## 6. Open Items
### Must verify (not reachable from the build session's network)
| Item | Where in code |
|---|---|
| Teller auth scheme, endpoints, Connect script/frame origins, category list, error codes | `app/constants.py` → `TELLER_*` (marked VERIFY) |
| Teller amount sign on credit accounts | `TELLER_INVERT_CREDIT_SIGN` env; owner checks one known purchase |
| Teller Developer tier terms | README |
| Tailscale Serve syntax, Tailnet Lock | README / `deploy/install.sh` |
| Google OAuth app must be "In production" (Testing → 7-day refresh tokens) | README |

### Undecided — don't pick for the owner
- Which bank receives paycheck/bills (recommendation: Capital One 360 Checking + 360 savings as EF). Check Teller support for BMO and F&M first: `curl -s https://api.teller.io/institutions | python3 -c "import sys,json;[print(i['id'],i['name']) for i in json.load(sys.stdin) if any(k in i['name'].lower() for k in ('bmo','farmers'))]"`
- Notion CSV columns: unknown until exported.
- Business-bucket client domains/keywords (editable in Settings).

### Decided
- Session lengths: 12 h idle / 7 d max (confirmed by owner).

### Deferred (v2+)
Local LLM on the owner's PC over Tailscale; phone notifications (ntfy); auto-matching bill payments; full-disk encryption (when off the Pi 3B); automatic credit score (manual monthly; a recurring "Log credit score" task is seeded by `init-db`).

## 7. Settled Decisions (don't relitigate)
Flask + Jinja + SQLite + gunicorn + systemd (not Node/Docker/Postgres/Supabase/Render). Tailscale Serve (not port forwarding/Cloudflare Tunnel). Password + TOTP, single user, no signup, default-deny. Fernet for tokens and backups. Gmail metadata only. Teller (not Plaid/SimpleFIN). No Notion integration for finances. Rule-based brief in v1. Phone-first, light/dark.

## 8. Environment
See `.env.example`. On the Pi: `/etc/commandcenter/env`, `root:commandcenter`, mode 640.

## 9. Deployment
See `README.md` and `deploy/`. Security headers: strict CSP (no `unsafe-inline`), HSTS, nosniff, `Referrer-Policy: no-referrer`, Permissions-Policy, `Cache-Control: no-store` on authenticated responses.

## 10. Acceptance (Step 5, run by owner)
From a **home-LAN** device: `nmap -p- <pi-lan-ip>` shows no open ports; `curl http://<pi-lan-ip>:8000` fails. Over Tailscale only SSH and 443 respond. `tailscale funnel status` empty. Backup → restore round trip to a temp path succeeds. Reboot → service and timers come back.
