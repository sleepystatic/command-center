"""Plaid client and item sync (Trial plan / sandbox).

Verified against plaid.com/docs on 2026-11-05:
- Auth: client_id + secret in the JSON body of every POST.
- Amounts: positive = money OUT of the account -> negated here (our convention: negative = money leaving).
- /transactions/sync returns added / modified / removed with a cursor. A pending transaction that posts
  arrives as `removed` (pending id) + `added` (new id with pending_transaction_id), so there is no
  double counting; a manual category on the pending row is carried over to the posted one.
- On TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION the whole pagination loop restarts from the first cursor.
Logging rule: counts and error codes only. Never amounts, merchants, tokens or bodies.
"""
import logging

import requests
from flask import current_app

from .. import constants as C
from ..crypto import decrypt_str
from . import banks, categorize

log = logging.getLogger("cc.plaid")


class PlaidError(Exception):
    """Carries Plaid's error_code only (safe to log/store)."""

    def __init__(self, code: str, http_status: int | None = None):
        super().__init__(code)
        self.code = code
        self.http_status = http_status

    @property
    def reconnect(self) -> bool:
        return self.code in C.PLAID_RECONNECT_CODES

    @property
    def not_ready(self) -> bool:
        return self.code in C.PLAID_NOT_READY_CODES


class PlaidClient:
    def __init__(self, client_id: str, secret: str, env: str, *, session=None, timeout=30):
        self.base = C.PLAID_HOSTS[env]
        self.env = env
        self._auth = {"client_id": client_id, "secret": secret}
        self.s = session or requests.Session()
        self.timeout = timeout

    @classmethod
    def from_config(cls, session=None):
        cfg = current_app.config["CC"]
        if not (cfg.PLAID_CLIENT_ID and cfg.PLAID_SECRET):
            raise PlaidError("not_configured")
        return cls(cfg.PLAID_CLIENT_ID, cfg.PLAID_SECRET, cfg.PLAID_ENV, session=session)

    def _post(self, path: str, body: dict) -> dict:
        try:
            r = self.s.post(self.base + path, json={**self._auth, **body}, timeout=self.timeout)
        except requests.RequestException as e:
            raise PlaidError(f"network.{type(e).__name__}") from None
        if r.status_code >= 400:
            code = f"http.{r.status_code}"
            try:
                code = str(r.json()["error_code"])[:80]
            except Exception:
                pass
            raise PlaidError(code, r.status_code)
        return r.json()

    def link_token_create(self, access_token: str | None = None) -> str:
        body = {"client_name": "Command Center", "language": "en", "country_codes": ["US"],
                "user": {"client_user_id": "owner"}}
        if access_token:  # update mode: repair an existing connection
            body["access_token"] = access_token
        else:
            body.update(products=list(C.PLAID_PRODUCTS), optional_products=list(C.PLAID_OPTIONAL_PRODUCTS),
                        transactions={"days_requested": C.PLAID_DAYS_REQUESTED})
        return self._post("/link/token/create", body)["link_token"]

    def exchange_public_token(self, public_token: str) -> tuple[str, str]:
        r = self._post("/item/public_token/exchange", {"public_token": public_token})
        return r["access_token"], r["item_id"]

    def accounts(self, access_token: str) -> list[dict]:
        return self._post("/accounts/get", {"access_token": access_token})["accounts"]

    def transactions_sync(self, access_token: str, cursor: str | None) -> dict:
        body = {"access_token": access_token, "count": C.PLAID_SYNC_PAGE}
        if cursor:
            body["cursor"] = cursor
        return self._post("/transactions/sync", body)

    def liabilities(self, access_token: str) -> dict:
        return self._post("/liabilities/get", {"access_token": access_token})["liabilities"]

    def item_remove(self, access_token: str) -> None:
        self._post("/item/remove", {"access_token": access_token})


# ---- Normalization ----------------------------------------------------------
def _f(v):
    try:
        return None if v is None else round(float(v), 2)
    except (TypeError, ValueError):
        return None


def normalize_account(a: dict, institution: str | None) -> dict:
    bal = a.get("balances") or {}
    return {"id": a["account_id"], "name": a.get("name") or a.get("official_name"), "type": a.get("type"),
            "subtype": a.get("subtype"), "last_four": a.get("mask"), "institution": institution,
            "ledger": _f(bal.get("current")), "available": _f(bal.get("available")),
            "credit_limit": _f(bal.get("limit"))}


def normalize_txn(t: dict) -> dict:
    pfc = t.get("personal_finance_category") or {}
    cps = t.get("counterparties") or []
    return {
        "id": t["transaction_id"],
        "account_id": t["account_id"],
        "date": t.get("date"),
        "description": t.get("name") or t.get("original_description"),
        "counterparty": t.get("merchant_name") or (cps[0].get("name") if cps else None),
        "amount": round(-float(t["amount"]), 2),  # Plaid: positive = money out
        "provider_category": pfc.get("detailed") or pfc.get("primary"),
        "status": "pending" if t.get("pending") else "posted",
        "pending_transaction_id": t.get("pending_transaction_id"),
    }


# ---- Sync -------------------------------------------------------------------
def _fetch_updates(client: PlaidClient, access_token: str, cursor: str | None) -> tuple[list, list, list, str]:
    for attempt in range(3):
        added, modified, removed, cur = [], [], [], cursor
        try:
            while True:
                r = client.transactions_sync(access_token, cur)
                added += r.get("added", [])
                modified += r.get("modified", [])
                removed += r.get("removed", [])
                cur = r.get("next_cursor") or cur
                if not r.get("has_more"):
                    return added, modified, removed, cur
        except PlaidError as e:
            if e.code in C.PLAID_RESTART_CODES and attempt < 2:
                continue  # restart the whole loop from the original cursor
            raise
    raise PlaidError("sync_restart_exhausted")


def apply_updates(conn, added, modified, removed, rules) -> dict:
    known = {r["id"] for r in conn.execute("SELECT id FROM accounts")}
    removed_ids = [x["transaction_id"] for x in removed if x.get("transaction_id")]
    carried = {}
    for tid in removed_ids:
        r = conn.execute("SELECT category FROM transactions WHERE id=? AND category_source='manual'", (tid,)).fetchone()
        if r:
            carried[tid] = (r["category"], "manual")
    for tid in removed_ids:
        conn.execute("DELETE FROM transactions WHERE id=?", (tid,))
    new_posted = pending = 0
    for t in added:
        row = normalize_txn(t)
        if row["account_id"] not in known:
            continue
        if conn.execute("SELECT 1 FROM transactions WHERE id=?", (row["id"],)).fetchone():
            banks.update_transaction(conn, row)
            continue
        banks.insert_transaction(conn, row["account_id"], row, banks.is_card_account(conn, row["account_id"]),
                                 rules, carried.get(row["pending_transaction_id"]))
        if row["status"] == "pending":
            pending += 1
        else:
            new_posted += 1
    for t in modified:
        row = normalize_txn(t)
        if row["account_id"] in known:
            banks.update_transaction(conn, row)
    return {"new_posted": new_posted, "pending": pending, "removed": len(removed_ids)}


def apply_liabilities(conn, liabilities: dict) -> None:
    """Provider values go to *_auto columns; the owner's own entries always take precedence on display."""
    for card in liabilities.get("credit") or []:
        purchase = next((a for a in card.get("aprs") or [] if a.get("apr_type") == "purchase_apr"), None)
        due = card.get("next_payment_due_date") or ""
        due_day = int(due[8:10]) if len(due) >= 10 and due[8:10].isdigit() else None
        conn.execute("UPDATE accounts SET apr_auto=?, min_payment_auto=?, due_day_auto=? WHERE id=?",
                     (_f(purchase.get("apr_percentage")) if purchase else None,
                      _f(card.get("minimum_payment_amount")), due_day, card.get("account_id")))


def sync_item(conn, enr, client: PlaidClient | None = None) -> dict:
    counts = {"accounts": 0, "new_posted": 0, "pending": 0}
    try:
        client = client or PlaidClient.from_config()
        access = decrypt_str(enr["access_token_enc"])
        for a in client.accounts(access):
            banks.upsert_account(conn, enr["id"], normalize_account(a, enr["institution"]))
            counts["accounts"] += 1
        rules = categorize.load_rules(conn)
        try:
            added, modified, removed, cursor = _fetch_updates(client, access, enr["sync_cursor"])
        except PlaidError as e:
            if not e.not_ready:
                raise
            added, modified, removed, cursor = [], [], [], enr["sync_cursor"]
            counts["not_ready"] = 1
        c = apply_updates(conn, added, modified, removed, rules)
        counts["new_posted"], counts["pending"] = c["new_posted"], c["pending"]
        try:
            apply_liabilities(conn, client.liabilities(access))
        except PlaidError:
            pass  # optional product: not every bank or account supports it
        conn.execute("UPDATE enrollments SET sync_cursor=? WHERE id=?", (cursor, enr["id"]))
        banks.mark_synced(conn, enr["id"])  # commits data + cursor together
    except PlaidError as e:
        banks.mark_error(conn, enr["id"], e.code, e.reconnect)
        counts["error"] = e.code
    return counts


def remove_item(enr) -> None:
    try:
        PlaidClient.from_config().item_remove(decrypt_str(enr["access_token_enc"]))
    except PlaidError as e:
        log.warning("item remove failed code=%s", e.code)
