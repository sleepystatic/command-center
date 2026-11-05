"""Teller client (mTLS + HTTP Basic) and account/balance/transaction sync.

Logging rule: only enrollment counts and error codes. Never amounts, merchants, tokens or bodies.
"""
from datetime import date

import requests
from flask import current_app

from .. import constants as C
from ..crypto import decrypt_str
from . import banks, categorize

class TellerError(Exception):
    """Carries an error code only (safe to log/store)."""

    def __init__(self, code: str, http_status: int | None = None):
        super().__init__(code)
        self.code = code
        self.http_status = http_status

    @property
    def disconnected(self) -> bool:
        return (any(self.code.startswith(p) for p in C.TELLER_DISCONNECT_CODE_PREFIXES)
                or self.http_status in C.TELLER_RECONNECT_HTTP)

    @property
    def account_gone(self) -> bool:
        return self.http_status in C.TELLER_ACCOUNT_GONE_HTTP


class TellerClient:
    def __init__(self, access_token: str, *, cert: tuple[str, str] | None, session=None, timeout=30):
        self.s = session or requests.Session()
        self.s.auth = (access_token, "")  # HTTP Basic: token as username, empty password
        if cert:
            self.s.cert = cert
        self.timeout = timeout

    @classmethod
    def from_config(cls, access_token: str, session=None):
        cfg = current_app.config["CC"]
        cert = (cfg.TELLER_CERT_PATH, cfg.TELLER_KEY_PATH) if cfg.TELLER_CERT_PATH else None
        return cls(access_token, cert=cert, session=session)

    def _get(self, path: str, params=None):
        try:
            r = self.s.get(C.TELLER_API_BASE + path, params=params, timeout=self.timeout)
        except requests.RequestException as e:
            raise TellerError(f"network.{type(e).__name__}") from None
        if r.status_code >= 400:
            code = f"http.{r.status_code}"
            try:
                code = str(r.json()["error"]["code"])[:80]
            except Exception:
                pass
            raise TellerError(code, r.status_code)
        return r.json()

    def accounts(self):
        return self._get("/accounts")

    def balances(self, account_id: str):
        return self._get(f"/accounts/{account_id}/balances")

    def transactions(self, account_id: str, count: int = C.TELLER_TXN_COUNT):
        return self._get(f"/accounts/{account_id}/transactions", params={"count": count})


# ---- Normalization ----------------------------------------------------------
def _f(v) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def normalize_amount(raw, account_type: str, invert_credit: bool, invert_depository: bool = False) -> float:
    """Return amount with negative = money leaving the owner.

    Teller documents amounts only as "signed", not which sign means a debit, so each account type
    has a flag (TELLER_INVERT_CREDIT_SIGN / TELLER_INVERT_DEPOSITORY_SIGN) checked at go-live
    against one known purchase.
    """
    amt = float(raw)
    if (account_type == "credit" and invert_credit) or (account_type != "credit" and invert_depository):
        amt = -amt
    return round(amt, 2)


def normalize_account(acct: dict) -> dict:
    return {"id": acct["id"], "name": acct.get("name"), "type": acct.get("type"), "subtype": acct.get("subtype"),
            "last_four": acct.get("last_four"), "institution": (acct.get("institution") or {}).get("name")}


def _txn_row(t: dict, account_type: str, invert: tuple[bool, bool]) -> dict:
    details = t.get("details") or {}
    cp = details.get("counterparty") or {}
    return {
        "id": t["id"],
        "date": t.get("date") or date.today().isoformat(),
        "description": t.get("description"),
        "counterparty": cp.get("name"),
        "amount": normalize_amount(t["amount"], account_type, *invert),
        "provider_category": details.get("category"),
        "status": "pending" if t.get("status") == "pending" else "posted",
    }


def store_transactions(conn, account: dict, txns: list[dict], invert: tuple[bool, bool], rules) -> dict:
    """Upsert posted by id; replace the pending set for this account. Returns counts."""
    acct_id, acct_type = account["id"], account.get("type")
    is_card = acct_type == "credit" or account.get("role") == "card"
    rows = [_txn_row(t, acct_type, invert) for t in txns]
    posted = [r for r in rows if r["status"] == "posted"]
    pending = [r for r in rows if r["status"] == "pending"]

    conn.execute("DELETE FROM transactions WHERE account_id=? AND status='pending'", (acct_id,))
    new = 0
    for r in posted:
        if conn.execute("SELECT 1 FROM transactions WHERE id=?", (r["id"],)).fetchone():
            banks.update_transaction(conn, r)
            continue
        banks.insert_transaction(conn, acct_id, r, is_card, rules)
        new += 1
    for r in pending:
        if conn.execute("SELECT 1 FROM transactions WHERE id=?", (r["id"],)).fetchone():
            continue  # already posted under the same id
        banks.insert_transaction(conn, acct_id, r, is_card, rules)
    return {"new_posted": new, "pending": len(pending)}


# ---- Connect enrollment signatures ---------------------------------------------
def _load_ed25519_public_key(key: str):
    """Accept the dashboard's Token Signing Key as PEM, base64 DER, or base64 raw 32 bytes."""
    import base64

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.serialization import load_der_public_key, load_pem_public_key

    key = key.strip()
    if key.startswith("-----BEGIN"):
        return load_pem_public_key(key.encode())
    raw = base64.b64decode(key + "=" * (-len(key) % 4), altchars=b"-_" if ("-" in key or "_" in key) else None)
    if len(raw) == 32:
        return Ed25519PublicKey.from_public_bytes(raw)
    return load_der_public_key(raw)


def verify_enrollment_signatures(signing_key: str, signatures, nonce: str, access_token: str, user_id: str,
                                 enrollment_id: str, environment: str) -> bool:
    """Teller signs "nonce.accessToken.userId.enrollmentId.environment" with ED25519.

    Any one valid signature passes (Teller may list several during key rotation). Docs mention a
    SHA-256 digest, so both the message and its SHA-256 digest are tried.
    """
    import base64
    import hashlib

    from cryptography.exceptions import InvalidSignature

    if not (isinstance(signatures, list) and signatures and nonce):
        return False
    try:
        pub = _load_ed25519_public_key(signing_key)
    except Exception:
        return False
    msg = ".".join([nonce, access_token, user_id or "", enrollment_id, environment]).encode()
    candidates = (msg, hashlib.sha256(msg).digest())
    for sig in signatures[:5]:
        if not isinstance(sig, str) or len(sig) > 200:
            continue
        try:
            raw = base64.b64decode(sig + "=" * (-len(sig) % 4), altchars=b"-_" if ("-" in sig or "_" in sig) else None)
        except ValueError:
            continue
        for m in candidates:
            try:
                pub.verify(raw, m)
                return True
            except InvalidSignature:
                pass
    return False


# ---- Sync -------------------------------------------------------------------
def sync_enrollment(conn, enr, client: TellerClient | None = None) -> dict:
    cfg = current_app.config["CC"]
    client = client or TellerClient.from_config(decrypt_str(enr["access_token_enc"]))
    rules = categorize.load_rules(conn)
    counts = {"accounts": 0, "new_posted": 0, "pending": 0}
    try:
        invert = (cfg.TELLER_INVERT_CREDIT_SIGN, cfg.TELLER_INVERT_DEPOSITORY_SIGN)
        for acct in client.accounts():
            if acct.get("enrollment_id") and acct["enrollment_id"] != enr["id"]:
                continue
            banks.upsert_account(conn, enr["id"], normalize_account(acct))
            row = dict(conn.execute("SELECT * FROM accounts WHERE id=?", (acct["id"],)).fetchone())
            try:
                bal = client.balances(acct["id"])
                txns = client.transactions(acct["id"])
            except TellerError as e:
                if e.account_gone:  # closed account: keep history, skip it
                    counts["gone"] = counts.get("gone", 0) + 1
                    continue
                raise
            banks.upsert_account(conn, enr["id"], {**normalize_account(acct), "ledger": _f(bal.get("ledger")),
                                                   "available": _f(bal.get("available"))})
            c = store_transactions(conn, row, txns, invert, rules)
            counts["accounts"] += 1
            counts["new_posted"] += c["new_posted"]
            counts["pending"] += c["pending"]
            conn.commit()
        banks.mark_synced(conn, enr["id"])
    except TellerError as e:
        banks.mark_error(conn, enr["id"], e.code, e.disconnected)
        counts["error"] = e.code
    return counts
