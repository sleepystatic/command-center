"""Pay periods, budget left, utilization, payoff target, fees/interest, upcoming costs, weekly summary."""
import math
from dataclasses import dataclass, field
from datetime import date, timedelta

from .. import constants as C
from ..db import get_json_setting, get_setting

EXCL = tuple(sorted(C.EXCLUDED_FROM_SPENDING))
_EXCL_SQL = ",".join("?" * len(EXCL))

# Spending = outflows in non-excluded categories, plus positive card amounts (refunds) in
# non-excluded categories, which offset spending. Positive depository inflows never count, so an
# uncategorized incoming transfer can't silently shrink "spent".
SPEND_SQL = f"""
SELECT COALESCE(-SUM(t.amount), 0) FROM transactions t JOIN accounts a ON a.id=t.account_id
WHERE a.include_in_budget=1 AND COALESCE(a.role,'') != 'ignore'
  AND t.date>=? AND t.date<? AND COALESCE(t.category,'Other') NOT IN ({_EXCL_SQL})
  AND (t.amount<0 OR a.role='card' OR a.type='credit')
"""


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


# ---- Pay periods ------------------------------------------------------------
def paychecks(conn) -> list:
    """Paychecks = positive deposits on checking-role accounts that are categorized Income
    (Teller's map, a merchant rule, or the owner tapping "Income" on a mobile check deposit),
    or that match the optional `payroll_match` text. Deposits below `paycheck_min` are ignored so
    small Income items (interest, cash-back) don't start a new pay period.
    """
    match = (get_setting(conn, "payroll_match", "") or "").strip().lower()
    min_amt = _f(get_setting(conn, "paycheck_min", "0"))
    sql = """SELECT t.date, t.amount FROM transactions t JOIN accounts a ON a.id=t.account_id
             WHERE a.role='checking' AND t.amount>0 AND t.amount>=?
               AND (t.category='Income'"""
    args: list = [min_amt]
    if match:
        sql += " OR lower(COALESCE(t.counterparty,'')) LIKE ? OR lower(COALESCE(t.description,'')) LIKE ?"
        args += [f"%{match}%", f"%{match}%"]
    return conn.execute(sql + ") ORDER BY t.date", args).fetchall()


@dataclass
class Period:
    start: date
    end: date  # exclusive
    paycheck: float


def current_period(conn, today: date) -> Period | None:
    all_pcs = paychecks(conn)
    pcs = [p for p in all_pcs if p["date"] <= today.isoformat()]
    if not pcs:
        return None
    # Two deposits on the same day (split direct deposit) count as one paycheck.
    last_date = pcs[-1]["date"]
    amount = sum(p["amount"] for p in pcs if p["date"] == last_date)
    start = date.fromisoformat(last_date)
    nxt = [p for p in all_pcs if p["date"] > last_date]
    end = date.fromisoformat(nxt[0]["date"]) if nxt else start + timedelta(days=C.PAY_PERIOD_DAYS)
    return Period(start, end, round(amount, 2))


def allocations(conn) -> dict:
    raw = get_json_setting(conn, "budget_allocations", {})
    return {k: _f(raw.get(k)) for k, _ in C.ALLOCATION_KEYS}


def spent_between(conn, start: date, end: date) -> float:
    v = conn.execute(SPEND_SQL, (start.isoformat(), end.isoformat(), *EXCL)).fetchone()[0]
    return round(v or 0, 2)


def category_totals(conn, start: date, end: date) -> list[tuple[str, float]]:
    rows = conn.execute(
        f"""SELECT COALESCE(t.category,'Other') AS cat, -SUM(t.amount) AS total
            FROM transactions t JOIN accounts a ON a.id=t.account_id
            WHERE a.include_in_budget=1 AND COALESCE(a.role,'') != 'ignore'
              AND t.date>=? AND t.date<? AND COALESCE(t.category,'Other') NOT IN ({_EXCL_SQL})
              AND (t.amount<0 OR a.role='card' OR a.type='credit')
            GROUP BY cat ORDER BY total DESC""",
        (start.isoformat(), end.isoformat(), *EXCL),
    ).fetchall()
    return [(r["cat"], round(r["total"], 2)) for r in rows]


def card_purchases(conn, start: date, end: date):
    return conn.execute(
        """SELECT t.id, t.date, t.description, t.counterparty, t.amount, a.name AS account_name
           FROM transactions t JOIN accounts a ON a.id=t.account_id
           WHERE (a.role='card') AND t.amount<0 AND t.date>=? AND t.date<?
             AND COALESCE(t.category,'') != ?
           ORDER BY t.date DESC""",
        (start.isoformat(), end.isoformat(), C.FEES),
    ).fetchall()


@dataclass
class Budget:
    period: Period | None
    allocations: dict = field(default_factory=dict)
    living: float = 0.0
    spent: float = 0.0
    left: float = 0.0
    days_left: int = 0
    card_alerts: list = field(default_factory=list)
    categories: list = field(default_factory=list)


def budget(conn, today: date) -> Budget:
    p = current_period(conn, today)
    alloc = allocations(conn)
    if not p:
        return Budget(None, alloc)
    living = round(p.paycheck - sum(alloc.values()), 2)
    spent = spent_between(conn, p.start, p.end)
    return Budget(
        period=p, allocations=alloc, living=living, spent=spent, left=round(living - spent, 2),
        days_left=max((p.end - today).days, 0),
        card_alerts=card_purchases(conn, p.start, p.end),
        categories=category_totals(conn, p.start, p.end),
    )


# ---- Credit -----------------------------------------------------------------
@dataclass
class CardUtil:
    id: str
    name: str
    last_four: str | None
    balance: float
    limit: float | None
    util: float | None
    payoff_order: int | None
    apr: float | None
    min_payment: float | None
    due_day: int | None


@dataclass
class Utilization:
    cards: list
    balance: float
    limit: float
    overall: float | None
    to_30: float
    to_10: float
    payoff_target: CardUtil | None


def card_limit(acct) -> float | None:
    """Owner override, else the provider's reported limit, else ledger + available."""
    if acct["limit_override"]:
        return float(acct["limit_override"])
    if acct["credit_limit"]:
        return float(acct["credit_limit"])
    if acct["ledger"] is None or acct["available"] is None:
        return None
    return round(_f(acct["ledger"]) + _f(acct["available"]), 2)


def utilization(conn) -> Utilization:
    cards = []
    for a in conn.execute("SELECT * FROM accounts WHERE role='card' ORDER BY payoff_order IS NULL, payoff_order, name"):
        bal = max(_f(a["ledger"]), 0.0)
        lim = card_limit(a)
        # Owner-entered values win; otherwise use what the provider reports (Plaid Liabilities).
        cards.append(CardUtil(a["id"], a["name"], a["last_four"], round(bal, 2), lim,
                              (bal / lim) if lim else None, a["payoff_order"],
                              a["apr"] if a["apr"] is not None else a["apr_auto"],
                              a["min_payment"] if a["min_payment"] is not None else a["min_payment_auto"],
                              a["due_day"] or a["due_day_auto"]))
    total_bal = round(sum(c.balance for c in cards), 2)
    total_lim = round(sum(c.limit for c in cards if c.limit), 2)
    target = next((c for c in cards if c.payoff_order is not None and c.balance > 0), None)
    if target is None:
        target = next((c for c in cards if c.balance > 0), None)
    return Utilization(
        cards=cards, balance=total_bal, limit=total_lim,
        overall=(total_bal / total_lim) if total_lim else None,
        to_30=round(max(total_bal - 0.30 * total_lim, 0), 2),
        to_10=round(max(total_bal - 0.10 * total_lim, 0), 2),
        payoff_target=target,
    )


# ---- Other dashboard numbers -----------------------------------------------
def emergency_fund(conn) -> dict:
    bal = conn.execute("SELECT COALESCE(SUM(ledger),0) FROM accounts WHERE role='emergency_fund'").fetchone()[0]
    goal = _f(get_setting(conn, "ef_goal", "0"))
    return {"balance": round(bal, 2), "goal": goal, "pct": (bal / goal) if goal else None}


def fees_this_month(conn, today: date) -> float:
    start = today.replace(day=1)
    v = conn.execute(
        """SELECT COALESCE(-SUM(t.amount),0) FROM transactions t WHERE t.category=? AND t.date>=? AND t.date<=?""",
        (C.FEES, start.isoformat(), today.isoformat()),
    ).fetchone()[0]
    return round(v, 2)


def per_paycheck(amount_needed: float, saved: float, due: date, today: date) -> float:
    remaining = max(_f(amount_needed) - _f(saved), 0)
    periods = max(math.ceil((due - today).days / C.PAY_PERIOD_DAYS), 1)
    return round(remaining / periods, 2)


def upcoming_costs(conn, today: date) -> list[dict]:
    out = []
    for r in conn.execute("SELECT * FROM upcoming_costs WHERE status!='paid' ORDER BY due_date"):
        d = dict(r)
        d["per_paycheck"] = per_paycheck(r["amount_needed"], r["saved"], date.fromisoformat(r["due_date"]), today)
        out.append(d)
    return out


def weekly_summary(conn, today: date) -> str:
    """Plain text: category totals, budget left, utilization %, fees/interest. No merchants/accounts/names."""
    start = today - timedelta(days=6)
    end = today + timedelta(days=1)
    lines = [f"Week {start.isoformat()} to {today.isoformat()}", "", "Spending by category:"]
    cats = category_totals(conn, start, end)
    lines += [f"- {c}: ${t:,.2f}" for c, t in cats] or ["- (none)"]
    lines.append(f"Total: ${sum(t for _, t in cats):,.2f}")
    b = budget(conn, today)
    if b.period:
        lines.append(f"Budget left this paycheck: ${b.left:,.2f} of ${b.living:,.2f} ({b.days_left} days left)")
    u = utilization(conn)
    lines.append("Credit utilization: " + (f"{u.overall * 100:.0f}%" if u.overall is not None else "n/a"))
    lines.append(f"Fees & interest this month: ${fees_this_month(conn, today):,.2f}")
    return "\n".join(lines)
