# Command Center — standing rules for Claude Code

Full spec: `docs/HANDOFF.md`. These rules are non-negotiable. The owner's financial data and email
analysis stay on hardware he controls. Claude Code runs through a cloud model, so **you are treated
as an outside party to the owner's real data.**

## Data handling — never violate
1. Never put real personal or financial data in the repo, tests, fixtures, commit messages, or chat. All fixtures are synthetic.
2. Never run a command that prints secrets or real data: no `cat` of env files, certificates, tokens, or backups; no queries against the production database; no `flask` commands that dump data.
3. Steps that involve secrets are run **by the owner in his own separate terminal**, not in a Claude session: `set-password`, `setup-totp`, placing Teller certificates, `gmail-auth`, and filling in the env file. Claude writes the commands and instructions; the owner runs them.
4. After go-live, Claude's access to the Pi is limited to: deploying code, `systemctl status`, and `journalctl -n 50` for app units. The app must never log amounts, merchants, balances, email senders/subjects, or tokens, so these logs stay safe to read.
5. No telemetry, analytics, external fonts, CDNs, or error-reporting services. The only third-party script allowed anywhere is Teller Connect, and only on `/finance/connect`.
6. Never use Gmail, Credit Karma or Drive connectors for this project. Notion may be read (owner-approved) only for task/area structure and business-lead info; never read the owner's Notion finance pages, and never copy Notion content into the repo.

## Network — never violate
7. The app binds to `127.0.0.1` only. Never `0.0.0.0`.
8. No router port forwarding. Never enable Tailscale Funnel. Remote access is Tailscale Serve (tailnet-only) and nothing else.
9. Inbound firewall: deny everything except traffic on the `tailscale0` interface.

## Code — never violate
10. Authentication is default-deny: a global `before_request` guard blocks every endpoint except an explicit allowlist (`auth.login`, `static`). Never add per-route opt-in auth instead.
11. All email-derived and bank-derived strings are untrusted. Render with Jinja autoescape only. Never use `|safe` or `Markup` on them.
12. Every state-changing request is POST with a CSRF token (Flask-WTF). No state changes on GET.
13. Access tokens (Teller, Google) and the TOTP secret are stored encrypted with Fernet. Never store them in plaintext anywhere, including logs.

## Conventions
- Python 3.11 (Bookworm). Plain `sqlite3`, no ORM. Config is read **only** in `app/config.py`; categories **only** in `app/constants.py`.
- Business logic lives in `app/services/*`; blueprints stay thin.
- Run tests: `pip install -r requirements-dev.txt && pytest -q`. `deploy/deploy.sh` refuses to ship on failing tests.
- No personal figures are hardcoded or seeded. Every budget default is 0 or blank.
- Teller details were verified against teller.io/docs on 2026-11-03 (see `app/constants.py`). Still checked at go-live: Connect frame origins (CSP) and the amount sign per account type (`TELLER_INVERT_*_SIGN`).
- Dev laptop is Windows 11: develop and deploy from WSL2 (Ubuntu); see `docs/PI_SETUP.md`.
