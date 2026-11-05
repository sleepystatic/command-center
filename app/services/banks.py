"""Provider-neutral bank storage and the sync entry point.

Providers (plaid.py, teller.py) talk to their APIs and hand normalized rows to these helpers.
Logging rule: counts and error codes only. Never amounts, merchants, tokens or bodies.
"""
import logging

from ..crypto import encrypt_str
from . import categorize, now_iso

log = logging.getLogger("cc.banks")


def default_role(acct_type: str | None, subtype: str | None) -> str:
    """First-sync default only; the owner sets the real role on the Accounts page."""
    if acct_type == "credit":
        return "card"
    if acct_type == "depository":
        return "checking" if subtype == "checking" else "savings"
    return "ignore"  # loans, investments, other: never counted in budget or paychecks by default


def save_enrollment(conn, enrollment_id: str, institution: str, access_token: str, provider: str) -> None:
    conn.execute(
        """INSERT INTO enrollments(id, provider, institution, access_token_enc, status) VALUES (?,?,?,?, 'ok')
           ON CONFLICT(id) DO UPDATE SET institution=excluded.institution, provider=excluded.provider,
             access_token_enc=excluded.access_token_enc, status='ok', last_error=NULL""",
        (enrollment_id, provider, institution, encrypt_str(access_token)),
    )
    conn.commit()


def upsert_account(conn, enrollment_id: str, a: dict) -> None:
    """a: id, name, type, subtype, last_four, institution, and optionally ledger/available/credit_limit.
    Owner-set fields (role, payoff order, APR, minimum, due day, limit override, budget flag) are never
    overwritten; role only gets a default on first insert."""
    conn.execute(
        """INSERT INTO accounts(id, enrollment_id, name, type, subtype, last_four, institution, role, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET enrollment_id=excluded.enrollment_id, name=excluded.name,
             type=excluded.type, subtype=excluded.subtype, last_four=excluded.last_four,
             institution=excluded.institution, updated_at=excluded.updated_at""",
        (a["id"], enrollment_id, a.get("name"), a.get("type"), a.get("subtype"), a.get("last_four"),
         a.get("institution"), default_role(a.get("type"), a.get("subtype")), now_iso()),
    )
    if "ledger" in a or "available" in a:
        conn.execute("UPDATE accounts SET ledger=?, available=?, updated_at=? WHERE id=?",
                     (a.get("ledger"), a.get("available"), now_iso(), a["id"]))
    if a.get("credit_limit") is not None:
        conn.execute("UPDATE accounts SET credit_limit=? WHERE id=?", (a["credit_limit"], a["id"]))


def is_card_account(conn, account_id: str) -> bool:
    r = conn.execute("SELECT type, role FROM accounts WHERE id=?", (account_id,)).fetchone()
    return bool(r) and (r["type"] == "credit" or r["role"] == "card")


def insert_transaction(conn, account_id: str, row: dict, is_card: bool, rules, manual: tuple | None = None) -> None:
    """row: id, date, description, counterparty, amount (negative = money leaving), provider_category, status.
    `manual` = (category, 'manual') carried over from a pending row that just posted."""
    cat, src = manual or categorize.resolve(row, is_card, rules)
    conn.execute(
        """INSERT INTO transactions(id, account_id, date, description, counterparty, amount,
              provider_category, category, category_source, status) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (row["id"], account_id, row["date"], row["description"], row["counterparty"], row["amount"],
         row["provider_category"], cat, src, row["status"]),
    )


def update_transaction(conn, row: dict) -> None:
    """Refresh provider fields; never touches category/category_source."""
    conn.execute(
        """UPDATE transactions SET date=?, description=?, counterparty=?, amount=?, provider_category=?, status=?
           WHERE id=?""",
        (row["date"], row["description"], row["counterparty"], row["amount"], row["provider_category"],
         row["status"], row["id"]),
    )


def mark_error(conn, enrollment_id: str, code: str, reconnect: bool) -> None:
    conn.rollback()
    if reconnect:
        conn.execute("UPDATE enrollments SET status='reconnect', last_error=? WHERE id=?", (code[:80], enrollment_id))
    else:
        conn.execute("UPDATE enrollments SET last_error=? WHERE id=?", (code[:80], enrollment_id))
    conn.commit()


def mark_synced(conn, enrollment_id: str) -> None:
    conn.execute("UPDATE enrollments SET last_sync_at=?, last_error=NULL WHERE id=?", (now_iso(), enrollment_id))
    conn.commit()


def sync_enrollment(conn, enr) -> dict:
    from . import plaid, teller
    provider = enr["provider"] if "provider" in enr.keys() else "teller"
    return plaid.sync_item(conn, enr) if provider == "plaid" else teller.sync_enrollment(conn, enr)


def sync_all(conn) -> tuple[bool, str]:
    """Sync every ok enrollment, then bills -> tasks. Returns (ok, safe message)."""
    from . import tasks as task_svc
    from . import today_local

    enrs = conn.execute("SELECT * FROM enrollments WHERE status='ok'").fetchall()
    totals, errors = {"enrollments": 0, "accounts": 0, "new_posted": 0, "pending": 0}, []
    for enr in enrs:
        c = sync_enrollment(conn, enr)
        totals["enrollments"] += 1
        for k in ("accounts", "new_posted", "pending"):
            totals[k] += c.get(k, 0)
        if "error" in c:
            errors.append(c["error"])
    bill_tasks = task_svc.generate_bill_tasks(conn, today_local())
    msg = " ".join(f"{k}={v}" for k, v in totals.items()) + f" bill_tasks={bill_tasks}"
    if errors:
        msg += " errors=" + ",".join(sorted(set(errors)))
    log.info("sync %s", msg)
    return not errors, msg


def remove_enrollment(conn, enrollment_id: str) -> None:
    """Revoke at the provider when possible (best effort), then delete locally (cascades)."""
    enr = conn.execute("SELECT * FROM enrollments WHERE id=?", (enrollment_id,)).fetchone()
    if not enr:
        return
    if enr["provider"] == "plaid":
        from . import plaid
        plaid.remove_item(enr)
    conn.execute("DELETE FROM enrollments WHERE id=?", (enrollment_id,))
    conn.commit()
