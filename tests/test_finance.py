import json
from datetime import date

import pytest

from app.db import set_setting
from app.services import finance as F

from .conftest import add_account, add_txn

TODAY = date(2026, 11, 10)


@pytest.fixture
def fin(db):
    set_setting(db, "payroll_match", "synthpayroll")
    set_setting(db, "budget_allocations", json.dumps({"rent": 400, "insurance": 50, "debt": 100,
                                                      "emergency_fund": 25, "upcoming": 25}))
    add_account(db, "chk", "checking", ledger=900, available=900)
    add_account(db, "card1", "card", "credit", ledger=300, available=700, payoff_order=2, name="Card A")
    add_account(db, "card2", "card", "credit", ledger=0, available=500, payoff_order=1, name="Card B")
    add_account(db, "card3", "card", "credit", ledger=200, available=0, limit_override=1000, name="Card C")
    add_account(db, "ef", "emergency_fund", ledger=250, available=250)
    add_account(db, "ign", "ignore", ledger=0, available=0)
    # Previous and current paychecks (synthetic)
    add_txn(db, "p0", "chk", "2026-10-23", 1500, "Income", description="SYNTHPAYROLL DIRECT DEP")
    add_txn(db, "p1", "chk", "2026-11-06", 1500, "Income", description="SYNTHPAYROLL DIRECT DEP")
    db.commit()
    return db


def test_period_without_next_paycheck(fin):
    p = F.current_period(fin, TODAY)
    assert (p.start, p.end, p.paycheck) == (date(2026, 11, 6), date(2026, 11, 20), 1500)


def test_period_with_next_paycheck(fin):
    p = F.current_period(fin, date(2026, 10, 30))
    assert (p.start, p.end) == (date(2026, 10, 23), date(2026, 11, 6))


def test_paycheck_only_on_checking_role(fin):
    add_txn(fin, "fake", "ef", "2026-11-08", 1500, "Income", description="SYNTHPAYROLL")
    assert F.current_period(fin, TODAY).start == date(2026, 11, 6)


def test_no_income_and_no_match_means_no_period(fin):
    set_setting(fin, "payroll_match", "")
    fin.execute("UPDATE transactions SET category='Other' WHERE id IN ('p0','p1')")
    assert F.current_period(fin, TODAY) is None
    assert F.budget(fin, TODAY).period is None


def test_paper_check_deposit_marked_income(fin):
    # Mobile check deposit at a second checking account, no payroll text; owner categorized it Income.
    set_setting(fin, "payroll_match", "")
    add_account(fin, "chk2", "checking", ledger=0, available=0)
    add_txn(fin, "mob", "chk2", "2026-11-09", 1320, "Income", description="MOBILE DEPOSIT")
    p = F.current_period(fin, TODAY)
    assert (p.start, p.paycheck) == (date(2026, 11, 9), 1320)


def test_paycheck_min_ignores_small_income(fin):
    set_setting(fin, "paycheck_min", "200")
    add_txn(fin, "int", "chk", "2026-11-09", 0.42, "Income", description="INTEREST PAID")
    assert F.current_period(fin, TODAY).start == date(2026, 11, 6)


def test_side_income_is_not_a_paycheck(fin):
    add_txn(fin, "side", "chk", "2026-11-09", 300, "Side Income", description="MOBILE DEPOSIT")
    assert F.current_period(fin, TODAY).start == date(2026, 11, 6)


def test_budget_left(fin):
    add_txn(fin, "g", "chk", "2026-11-07", -60, "Groceries")
    add_txn(fin, "r", "chk", "2026-11-07", -400, "Rent")              # excluded
    add_txn(fin, "dp", "chk", "2026-11-07", -100, "Debt Payment")     # excluded
    add_txn(fin, "old", "chk", "2026-11-05", -999, "Groceries")       # previous period
    add_txn(fin, "fee", "chk", "2026-11-08", -35, "Fees & Interest")  # counted
    add_txn(fin, "in", "chk", "2026-11-08", 40, "Other")              # depository inflow never counts
    add_txn(fin, "x", "ign", "2026-11-08", -77, "Groceries")          # ignored account
    b = F.budget(fin, TODAY)
    assert b.living == 1500 - 600
    assert b.spent == 95
    assert b.left == 805
    assert b.days_left == 10


def test_card_payment_counted_once(fin):
    # Checking outflow (Debt Payment) and card inflow (Transfer) are both excluded; the purchase counts once.
    add_txn(fin, "buy", "card1", "2026-11-07", -50, "Eating Out")
    add_txn(fin, "pay_chk", "chk", "2026-11-08", -50, "Debt Payment")
    add_txn(fin, "pay_card", "card1", "2026-11-08", 50, "Transfer")
    assert F.budget(fin, TODAY).spent == 50


def test_card_refund_reduces_spending(fin):
    add_txn(fin, "buy", "card1", "2026-11-07", -80, "Shopping & Personal")
    add_txn(fin, "ref", "card1", "2026-11-08", 30, "Shopping & Personal")
    assert F.budget(fin, TODAY).spent == 50


def test_exclude_from_budget_flag(fin):
    fin.execute("UPDATE accounts SET include_in_budget=0 WHERE id='card1'")
    add_txn(fin, "buy", "card1", "2026-11-07", -80, "Shopping & Personal")
    assert F.budget(fin, TODAY).spent == 0


def test_card_purchase_alert(fin):
    add_txn(fin, "buy", "card1", "2026-11-07", -80, "Shopping & Personal")
    add_txn(fin, "int", "card1", "2026-11-07", -12, "Fees & Interest")
    alerts = F.budget(fin, TODAY).card_alerts
    assert [a["id"] for a in alerts] == ["buy"]


def test_utilization(fin):
    u = F.utilization(fin)
    # limits: card1 300+700=1000, card2 0+500=500, card3 override 1000
    assert u.limit == 2500 and u.balance == 500
    assert u.overall == pytest.approx(0.2)
    assert u.to_30 == 0 and u.to_10 == 250
    # payoff target: lowest payoff_order with balance > 0 (card2 is #1 but $0)
    assert u.payoff_target.id == "card1"
    c3 = next(c for c in u.cards if c.id == "card3")
    assert c3.limit == 1000 and c3.util == pytest.approx(0.2)


def test_emergency_fund(fin):
    set_setting(fin, "ef_goal", "1000")
    ef = F.emergency_fund(fin)
    assert ef["balance"] == 250 and ef["pct"] == pytest.approx(0.25)


@pytest.mark.parametrize("needed,saved,due,expected", [
    (600, 0, date(2026, 12, 22), 200.0),   # 42 days -> 3 periods
    (600, 0, date(2026, 12, 23), 150.0),   # 43 days -> ceil(3.07) = 4 periods
    (600, 600, date(2026, 12, 22), 0.0),
    (600, 700, date(2026, 12, 22), 0.0),   # over-saved never negative
    (100, 0, date(2026, 11, 10), 100.0),   # due today -> 1 period
    (100, 0, date(2026, 11, 1), 100.0),    # overdue -> 1 period
])
def test_upcoming_per_paycheck(needed, saved, due, expected):
    assert F.per_paycheck(needed, saved, due, TODAY) == expected


def test_upcoming_per_paycheck_spec_example():
    assert F.per_paycheck(600, 100, date(2026, 12, 8), TODAY) == 250.0  # 28 days -> 2 periods


def test_fees_this_month(fin):
    add_txn(fin, "f1", "chk", "2026-11-02", -35, "Fees & Interest")
    add_txn(fin, "f2", "card1", "2026-11-03", -12.5, "Fees & Interest")
    add_txn(fin, "f0", "chk", "2026-10-30", -35, "Fees & Interest")
    assert F.fees_this_month(fin, TODAY) == 47.5


def test_weekly_summary_has_no_merchants_or_accounts(fin):
    add_txn(fin, "g", "chk", "2026-11-07", -60, "Groceries", counterparty="SYNTH SECRET MERCHANT")
    text = F.weekly_summary(fin, TODAY)
    assert "Groceries: $60.00" in text
    assert "SYNTH SECRET MERCHANT" not in text and "Card A" not in text and "chk" not in text
    assert "Credit utilization: 20%" in text
    assert "Budget left" in text and "Fees & interest" in text


def test_default_allocations_are_zero(db):
    assert all(v == 0 for v in F.allocations(db).values())


def test_finance_pages_render(auth_client, fin):
    add_txn(fin, "buy", "card1", "2026-11-07", -80, "Shopping & Personal", counterparty="<b>Synth</b>")
    for url in ("/finance/", "/finance/transactions", "/finance/transactions?category=Groceries&days=7",
                "/finance/accounts", "/finance/credit", "/finance/bills", "/finance/upcoming", "/finance/summary",
                "/finance/connect", "/settings/"):
        r = auth_client.get(url)
        assert r.status_code == 200, url
        assert "<b>Synth</b>" not in r.get_data(as_text=True)


def test_finance_forms(auth_client, fin):
    c = auth_client
    assert c.post("/finance/bills", {"name": "Synthetic Phone", "amount": "45", "due_day": "15",
                                     "remind_days": "2", "category": "Bills & Subscriptions"}).status_code == 302
    assert c.post("/finance/upcoming", {"name": "Synthetic Tires", "due_date": "2027-01-15",
                                        "amount_needed": "400", "saved": "50"}).status_code == 302
    assert c.post("/finance/credit/score", {"score": "700"}).status_code == 302
    assert c.post("/finance/credit/score", {"score": "1200"}).status_code == 400
    assert c.post("/finance/accounts/card1", {"role": "card", "include_in_budget": "1", "payoff_order": "1",
                                              "apr": "29.99", "due_day": "12"}).status_code == 302
    assert c.post("/finance/accounts/card1", {"role": "admin"}).status_code == 400
    assert c.post("/settings/budget", {"payroll_match": "synthpayroll", "alloc_rent": "1,200.00",
                                       "ef_goal": "$1000"}).status_code == 302
    assert c.post("/finance/transactions/p1/category", {"category": "Side Income"}).status_code == 302
    row = fin.execute("SELECT category, category_source FROM transactions WHERE id='p1'").fetchone()
    assert tuple(row) == ("Side Income", "manual")
    assert c.post("/finance/transactions/p1/category", {"category": "Bogus"}).status_code == 400
