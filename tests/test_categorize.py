from app import constants as C
from app.services import categorize as cat

RULES = [("synthetic grocer", "Groceries"), ("card payment", "Debt Payment")]


def t(amount, desc="SYNTHETIC", cp=None, tc=None, src="auto"):
    return {"amount": amount, "description": desc, "counterparty": cp, "provider_category": tc, "category_source": src}


def test_manual_never_overwritten():
    assert cat.resolve(t(-5, cp="Synthetic Grocer", src="manual"), False, RULES) is None


def test_rule_beats_teller_map():
    assert cat.resolve(t(-5, cp="SYNTHETIC GROCER #12", tc="dining"), False, RULES) == ("Groceries", "rule")


def test_rule_falls_back_to_description():
    assert cat.resolve(t(-5, desc="POS synthetic grocer 99", cp=None), False, RULES) == ("Groceries", "rule")


def test_rule_beats_transfer_detection():
    # A rule is precedence 2; transfer detection is 3.
    rules = [("payment thank you", "Income")]
    assert cat.resolve(t(100, desc="PAYMENT THANK YOU"), True, rules) == ("Income", "rule")


def test_card_payment_is_transfer_on_card():
    assert cat.resolve(t(250, desc="ONLINE PAYMENT - THANK YOU"), True, []) == (C.TRANSFER, "auto")


def test_card_payment_checking_side_is_debt_payment():
    r = cat.resolve(t(-250, desc="SYNTHETIC BANK CARD PAYMENT"), False, RULES)
    assert r == (C.DEBT_PAYMENT, "rule")


def test_card_refund_keeps_mapped_category():
    assert cat.resolve(t(20, desc="REFUND SYNTHETIC STORE", tc="shopping"), True, []) == ("Shopping & Personal", "auto")


def test_positive_payment_on_checking_not_transfer():
    # Transfer detection applies only to card accounts.
    assert cat.resolve(t(500, desc="ZELLE PAYMENT FROM SYNTH", tc="income"), False, []) == ("Income", "auto")


def test_teller_map_and_unknown():
    assert cat.map_provider("fuel") == "Gas & Auto"
    assert cat.map_provider("DINING") == "Eating Out"
    assert cat.map_provider("something_new") == C.OTHER
    assert cat.map_provider(None) == C.OTHER


def test_all_mapped_categories_exist():
    assert set(C.TELLER_CATEGORY_MAP.values()) <= set(C.CATEGORIES)
    assert C.EXCLUDED_FROM_SPENDING <= set(C.CATEGORIES)
    assert {c for _, c in C.DEFAULT_MERCHANT_RULES} <= set(C.CATEGORIES)


def test_longest_rule_wins(db):
    db.execute("INSERT INTO merchant_rules(pattern, category) VALUES ('synth', 'Other'), ('synth cafe', 'Eating Out')")
    db.commit()
    rules = cat.load_rules(db)
    assert cat.match_rule(rules, "SYNTH CAFE 1", None) == "Eating Out"


def test_recategorize_matching_skips_manual(db):
    from .conftest import add_account, add_txn
    add_account(db, "acc_chk", "checking")
    add_txn(db, "t1", "acc_chk", "2026-11-01", -10, "Other", counterparty="Synthetic Diner")
    add_txn(db, "t2", "acc_chk", "2026-11-01", -10, "Health", counterparty="Synthetic Diner", source="manual")
    db.execute("INSERT INTO merchant_rules(pattern, category) VALUES ('synthetic diner', 'Eating Out')")
    db.commit()
    assert cat.recategorize_matching(db, "synthetic diner") == 1
    rows = dict(db.execute("SELECT id, category FROM transactions").fetchall())
    assert rows == {"t1": "Eating Out", "t2": "Health"}
