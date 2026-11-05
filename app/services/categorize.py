"""Category resolution: manual > merchant rule > transfer detection > Teller map."""
from .. import constants as C


def load_rules(conn) -> list[tuple[str, str]]:
    # Longest pattern first so specific rules beat generic ones.
    rows = conn.execute("SELECT pattern, category FROM merchant_rules").fetchall()
    return sorted(((r["pattern"].lower(), r["category"]) for r in rows), key=lambda r: -len(r[0]))


def match_rule(rules, counterparty: str | None, description: str | None) -> str | None:
    for field in (counterparty, description):
        text = (field or "").lower()
        if not text:
            continue
        for pattern, cat in rules:
            if pattern and pattern in text:
                return cat
    return None


def map_provider(provider_category: str | None) -> str:
    """Map a provider category to ours. Plaid sends UPPER_SNAKE (PFC detailed or primary);
    Teller sends lowercase words. Unknown -> Other."""
    cat = (provider_category or "").strip()
    if cat in C.PLAID_DETAILED_MAP:
        return C.PLAID_DETAILED_MAP[cat]
    for primary, ours in C.PLAID_PRIMARY_MAP.items():
        if cat == primary or cat.startswith(primary + "_"):
            return ours
    return C.TELLER_CATEGORY_MAP.get(cat.lower(), C.OTHER)


def is_card_payment(txn: dict) -> bool:
    """Positive amount on a card that is a payment to the card (not a refund)."""
    if txn["amount"] <= 0:
        return False
    cat = (txn.get("provider_category") or "").upper()
    return "payment" in (txn.get("description") or "").lower() or cat.startswith(C.PLAID_CARD_PAYMENT_PREFIXES)


def resolve(txn: dict, is_card: bool, rules) -> tuple[str, str] | None:
    """Return (category, source) or None when the row is manual and must not be touched.

    txn keys: amount (normalized: negative = money leaving), description, counterparty,
    provider_category, category_source.
    """
    if txn.get("category_source") == "manual":
        return None
    cat = match_rule(rules, txn.get("counterparty"), txn.get("description"))
    if cat:
        return cat, "rule"
    if is_card and is_card_payment(txn):
        return C.TRANSFER, "auto"
    # Other positive card amounts are refunds: keep the mapped category so they offset spending.
    return map_provider(txn.get("provider_category")), "auto"


def recategorize_matching(conn, pattern: str) -> int:
    """Apply a new merchant rule to existing non-manual rows."""
    rules = load_rules(conn)
    like = f"%{pattern.lower()}%"
    rows = conn.execute(
        """SELECT t.*, (a.role='card' OR a.type='credit') AS is_card FROM transactions t
           JOIN accounts a ON a.id=t.account_id
           WHERE t.category_source!='manual' AND (lower(t.counterparty) LIKE ? OR lower(t.description) LIKE ?)""",
        (like, like),
    ).fetchall()
    n = 0
    for r in rows:
        res = resolve(dict(r), bool(r["is_card"]), rules)
        if res:
            conn.execute("UPDATE transactions SET category=?, category_source=? WHERE id=?", (*res, r["id"]))
            n += 1
    conn.commit()
    return n
