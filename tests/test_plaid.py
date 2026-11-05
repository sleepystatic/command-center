"""Plaid sync against SYNTHETIC fixtures shaped like Plaid's documented responses."""
import copy
import logging

import pytest

from app import constants as C
from app.crypto import decrypt_str
from app.db import connect
from app.services import banks
from app.services import categorize as cat
from app.services import finance as F
from app.services import plaid as P

ITEM = "item_synth1"


def acct(aid, name, type_, subtype, current, available=None, limit=None, mask="0001"):
    return {"account_id": aid, "name": name, "official_name": None, "type": type_, "subtype": subtype, "mask": mask,
            "balances": {"current": current, "available": available, "limit": limit, "iso_currency_code": "USD"}}


ACCOUNTS = [
    acct("a_chk", "Synth Checking", "depository", "checking", 1000.0, 950.0),
    acct("a_sav", "Synth Savings", "depository", "savings", 300.0, 300.0),
    acct("a_card", "Synth Card", "credit", "credit card", 410.0, 590.0, 1000.0),
    acct("a_loan", "Synth Loan", "loan", "student", 9000.0),
]


def txn(tid, aid, amount, pfc, name="SYNTH", merchant=None, pending=False, pending_id=None, d="2026-11-03"):
    primary = pfc.split("_")[0] if pfc else None
    return {"transaction_id": tid, "account_id": aid, "amount": amount, "date": d, "name": name,
            "merchant_name": merchant, "pending": pending, "pending_transaction_id": pending_id,
            "personal_finance_category": {"primary": primary, "detailed": pfc} if pfc else None}


class Resp:
    def __init__(self, status, body):
        self.status_code, self._b = status, body

    def json(self):
        return self._b


class FakePlaid:
    """Routes POSTs by path. `pages` is the list of /transactions/sync responses to hand out in order."""

    def __init__(self, pages=None, errors=None, liabilities=None):
        self.pages = list(pages or [])
        self.errors = dict(errors or {})  # path -> list of error codes to raise once each
        self.liab = liabilities
        self.calls = []

    def post(self, url, json=None, timeout=None):
        path = url.split("plaid.com", 1)[1]
        self.calls.append((path, copy.deepcopy(json)))
        errs = self.errors.get(path)
        if errs:
            return Resp(400, {"error_code": errs.pop(0), "error_message": "SYNTH secret detail"})
        if path == "/accounts/get":
            return Resp(200, {"accounts": copy.deepcopy(ACCOUNTS), "item": {"item_id": ITEM}})
        if path == "/transactions/sync":
            return Resp(200, self.pages.pop(0) if self.pages else
                        {"added": [], "modified": [], "removed": [], "next_cursor": "c-end", "has_more": False})
        if path == "/liabilities/get":
            if self.liab is None:
                return Resp(400, {"error_code": "PRODUCTS_NOT_SUPPORTED"})
            return Resp(200, {"liabilities": self.liab})
        if path == "/link/token/create":
            return Resp(200, {"link_token": "link-sandbox-synth"})
        if path == "/item/public_token/exchange":
            return Resp(200, {"access_token": "access-sandbox-synthtoken", "item_id": "item_new1"})
        if path == "/item/remove":
            return Resp(200, {"request_id": "r"})
        return Resp(404, {"error_code": "NOT_FOUND"})


def page(added=(), modified=(), removed=(), cursor="c1", more=False):
    return {"added": list(added), "modified": list(modified), "removed": [{"transaction_id": r} for r in removed],
            "next_cursor": cursor, "has_more": more}


@pytest.fixture
def papp(app, monkeypatch):
    cfg = app.config["CC"]
    app.config["CC"] = cfg.__class__(**{**cfg.__dict__, "PLAID_CLIENT_ID": "cid_synth", "PLAID_SECRET": "sec_synth"})
    fake = FakePlaid()
    monkeypatch.setattr(P.PlaidClient, "from_config",
                        classmethod(lambda cls, session=None: cls("cid_synth", "sec_synth", "sandbox", session=fake)))
    app.fake = fake
    with app.app_context():
        conn = connect(cfg.DB_PATH)
        banks.save_enrollment(conn, ITEM, "Synth Bank", "access-sandbox-synth", "plaid")
        conn.close()
    return app


def sync(app, pages=None, errors=None, liabilities=None):
    app.fake.pages = list(pages or [])
    app.fake.errors = dict(errors or {})
    app.fake.liab = liabilities
    with app.app_context():
        conn = connect(app.config["CC"].DB_PATH)
        enr = conn.execute("SELECT * FROM enrollments WHERE id=?", (ITEM,)).fetchone()
        return conn, P.sync_item(conn, enr)


# ---- Client ------------------------------------------------------------------------
def test_auth_in_body_and_link_token_modes():
    s = FakePlaid()
    c = P.PlaidClient("cid_synth", "sec_synth", "sandbox", session=s)
    assert c.link_token_create() == "link-sandbox-synth"
    path, body = s.calls[-1]
    assert body["client_id"] == "cid_synth" and body["secret"] == "sec_synth"
    assert body["products"] == ["transactions"] and body["optional_products"] == ["liabilities"]
    assert body["transactions"] == {"days_requested": 730} and "access_token" not in body
    c.link_token_create("access-sandbox-x")  # update mode
    body = s.calls[-1][1]
    assert body["access_token"] == "access-sandbox-x" and "products" not in body
    assert C.PLAID_HOSTS["production"] == "https://production.plaid.com"


def test_error_carries_code_only():
    c = P.PlaidClient("c", "s", "sandbox", session=FakePlaid(errors={"/accounts/get": ["ITEM_LOGIN_REQUIRED"]}))
    with pytest.raises(P.PlaidError) as e:
        c.accounts("x")
    assert e.value.code == "ITEM_LOGIN_REQUIRED" and e.value.reconnect and "SYNTH" not in str(e.value)


# ---- Sync ---------------------------------------------------------------------------
def test_sync_accounts_roles_limits_and_signs(papp):
    conn, counts = sync(papp, [page(added=[
        txn("t1", "a_chk", 42.10, "FOOD_AND_DRINK_GROCERIES", merchant="Synth Grocer"),
        txn("t2", "a_chk", -1500.0, "INCOME_SALARY", name="SYNTH PAYROLL"),
        txn("t3", "a_card", 18.00, "FOOD_AND_DRINK_RESTAURANT", merchant="Synth Cafe"),
        txn("t4", "a_card", -12.00, "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE", name="REFUND SYNTH"),
        txn("t5", "a_chk", 9.99, "ENTERTAINMENT_TV_AND_MOVIES", pending=True),
        txn("tx", "a_unknown", 5, "OTHER_OTHER"),
    ])])
    assert counts == {"accounts": 4, "new_posted": 4, "pending": 1}
    roles = dict(conn.execute("SELECT id, role FROM accounts").fetchall())
    assert roles == {"a_chk": "checking", "a_sav": "savings", "a_card": "card", "a_loan": "ignore"}
    card = conn.execute("SELECT * FROM accounts WHERE id='a_card'").fetchone()
    assert (card["ledger"], card["available"], card["credit_limit"], card["last_four"]) == (410.0, 590.0, 1000.0, "0001")
    rows = {r["id"]: r for r in conn.execute("SELECT * FROM transactions")}
    assert rows["t1"]["amount"] == -42.10 and rows["t1"]["category"] == "Groceries"
    assert rows["t1"]["counterparty"] == "Synth Grocer"
    assert rows["t2"]["amount"] == 1500.0 and rows["t2"]["category"] == "Income"
    assert rows["t3"]["amount"] == -18.0 and rows["t3"]["category"] == "Eating Out"
    assert rows["t4"]["amount"] == 12.0 and rows["t4"]["category"] == "Shopping & Personal"  # refund offsets
    assert rows["t5"]["status"] == "pending"
    assert "tx" not in rows  # transaction for an account we don't have is skipped
    assert conn.execute("SELECT sync_cursor FROM enrollments").fetchone()[0] == "c1"


def test_card_payment_counted_once_via_plaid_categories(papp):
    conn, _ = sync(papp, [page(added=[
        txn("buy", "a_card", 50.0, "FOOD_AND_DRINK_RESTAURANT", d="2026-11-02"),
        txn("pay_chk", "a_chk", 50.0, "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", name="SYNTH ONLINE PMT"),
        txn("pay_card", "a_card", -50.0, "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", name="SYNTH THANK YOU"),
    ])])
    cats = dict(conn.execute("SELECT id, category FROM transactions").fetchall())
    assert cats == {"buy": "Eating Out", "pay_chk": "Debt Payment", "pay_card": "Transfer"}
    from datetime import date
    assert F.spent_between(conn, date(2026, 11, 1), date(2026, 11, 10)) == 50.0


def test_pending_posts_without_double_count_and_keeps_manual_category(papp):
    conn, _ = sync(papp, [page(added=[txn("p1", "a_chk", 30.0, "GENERAL_MERCHANDISE_OTHER", pending=True)])])
    conn.execute("UPDATE transactions SET category='Business', category_source='manual' WHERE id='p1'")
    conn.commit()
    conn, counts = sync(papp, [page(added=[txn("posted1", "a_chk", 31.5, "GENERAL_MERCHANDISE_OTHER",
                                               pending_id="p1")], removed=["p1"], cursor="c2")])
    rows = conn.execute("SELECT id, amount, category, category_source, status FROM transactions").fetchall()
    assert [tuple(r) for r in rows] == [("posted1", -31.5, "Business", "manual", "posted")]
    assert counts["new_posted"] == 1
    # the second call sent the saved cursor
    sync_calls = [b for p, b in papp.fake.calls if p == "/transactions/sync"]
    assert sync_calls[-1]["cursor"] == "c1" and "cursor" not in sync_calls[0]


def test_modified_updates_fields_not_manual_category(papp):
    conn, _ = sync(papp, [page(added=[txn("m1", "a_chk", 10.0, "FOOD_AND_DRINK_COFFEE")])])
    conn.execute("UPDATE transactions SET category='Business', category_source='manual' WHERE id='m1'")
    conn.commit()
    conn, _ = sync(papp, [page(modified=[txn("m1", "a_chk", 12.0, "FOOD_AND_DRINK_COFFEE", name="SYNTH NEW")],
                               cursor="c2")])
    r = conn.execute("SELECT * FROM transactions WHERE id='m1'").fetchone()
    assert (r["amount"], r["description"], r["category"]) == (-12.0, "SYNTH NEW", "Business")


def test_pagination_and_restart_on_mutation(papp):
    pages = [
        page(added=[txn("a1", "a_chk", 1.0, "OTHER_OTHER")], cursor="p2", more=True),
        # second page fails once -> whole loop restarts from the ORIGINAL cursor
        page(added=[txn("a1", "a_chk", 1.0, "OTHER_OTHER")], cursor="p2", more=True),
        page(added=[txn("a2", "a_chk", 2.0, "OTHER_OTHER")], cursor="p3", more=False),
    ]
    papp.fake.errors = {}
    conn, counts = None, None

    class Flaky(FakePlaid):
        n = 0

        def post(self, url, json=None, timeout=None):
            if url.endswith("/transactions/sync"):
                Flaky.n += 1
                if Flaky.n == 2:
                    return Resp(400, {"error_code": "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"})
            return super().post(url, json, timeout)

    flaky = Flaky(pages=pages)
    with papp.app_context():
        conn = connect(papp.config["CC"].DB_PATH)
        enr = conn.execute("SELECT * FROM enrollments").fetchone()
        counts = P.sync_item(conn, enr, P.PlaidClient("c", "s", "sandbox", session=flaky))
    assert "error" not in counts
    assert {r[0] for r in conn.execute("SELECT id FROM transactions")} == {"a1", "a2"}
    cursors = [b.get("cursor") for p, b in flaky.calls if p == "/transactions/sync"]
    # page 1 (no cursor), page 2 failed (not recorded), then a full restart from the ORIGINAL cursor
    assert cursors == [None, None, "p2"] and Flaky.n == 4
    assert conn.execute("SELECT sync_cursor FROM enrollments").fetchone()[0] == "p3"


def test_login_required_sets_reconnect_and_rolls_back(papp):
    conn, counts = sync(papp, [page(added=[txn("z1", "a_chk", 1.0, "OTHER_OTHER")])],
                        errors={"/transactions/sync": ["ITEM_LOGIN_REQUIRED"]})
    e = conn.execute("SELECT * FROM enrollments").fetchone()
    assert (e["status"], e["last_error"], e["sync_cursor"]) == ("reconnect", "ITEM_LOGIN_REQUIRED", None)
    assert counts["error"] == "ITEM_LOGIN_REQUIRED"
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0


def test_other_error_keeps_ok_status(papp):
    conn, counts = sync(papp, errors={"/accounts/get": ["INTERNAL_SERVER_ERROR"]})
    e = conn.execute("SELECT * FROM enrollments").fetchone()
    assert (e["status"], e["last_error"]) == ("ok", "INTERNAL_SERVER_ERROR")


def test_product_not_ready_is_not_an_error(papp):
    conn, counts = sync(papp, errors={"/transactions/sync": ["PRODUCT_NOT_READY"]})
    assert "error" not in counts and counts["accounts"] == 4
    assert conn.execute("SELECT status, last_error FROM enrollments").fetchone()[:] == ("ok", None)


def test_liabilities_fill_auto_fields_owner_wins(papp):
    liab = {"credit": [{"account_id": "a_card", "minimum_payment_amount": 35.0, "next_payment_due_date": "2026-11-21",
                        "aprs": [{"apr_type": "cash_apr", "apr_percentage": 29.99},
                                 {"apr_type": "purchase_apr", "apr_percentage": 24.49}]}]}
    conn, _ = sync(papp, liabilities=liab)
    a = conn.execute("SELECT * FROM accounts WHERE id='a_card'").fetchone()
    assert (a["apr_auto"], a["min_payment_auto"], a["due_day_auto"]) == (24.49, 35.0, 21)
    assert a["apr"] is None  # owner field untouched
    with papp.app_context():
        card = next(c for c in F.utilization(conn).cards if c.id == "a_card")
    assert (card.apr, card.min_payment, card.due_day, card.limit) == (24.49, 35.0, 21, 1000.0)
    conn.execute("UPDATE accounts SET apr=19.9, due_day=5 WHERE id='a_card'")
    conn.commit()
    card = next(c for c in F.utilization(conn).cards if c.id == "a_card")
    assert (card.apr, card.due_day) == (19.9, 5)


def test_liabilities_unsupported_is_ignored(papp):
    conn, counts = sync(papp, liabilities=None)
    assert "error" not in counts


def test_logs_have_no_amounts_or_merchants(papp, caplog):
    with caplog.at_level(logging.INFO):
        sync(papp, [page(added=[txn("l1", "a_chk", 77.77, "OTHER_OTHER", merchant="SYNTH SECRET SHOP")])])
        with papp.app_context():
            conn = connect(papp.config["CC"].DB_PATH)
            banks.sync_all(conn)
    assert "77.77" not in caplog.text and "SYNTH SECRET" not in caplog.text and "access-" not in caplog.text


# ---- Routes ---------------------------------------------------------------------------
def test_connect_page_and_new_connection(papp, auth_client, db):
    html = auth_client.get("/finance/connect").get_data(as_text=True)
    assert 'data-link-token="link-sandbox-synth"' in html
    r = auth_client.post("/finance/connect/complete",
                         json={"publicToken": "public-sandbox-1234abcd-5678", "institution": "<b>Synth</b>"})
    assert r.status_code == 200 and r.get_json()["ok"]
    e = db.execute("SELECT * FROM enrollments WHERE id='item_new1'").fetchone()
    assert e["provider"] == "plaid" and e["institution"] == "<b>Synth</b>"
    assert b"access-sandbox-synthtoken" not in bytes(e["access_token_enc"])
    with papp.app_context():
        assert decrypt_str(bytes(e["access_token_enc"])) == "access-sandbox-synthtoken"
    assert "&lt;b&gt;Synth" in auth_client.get("/finance/").get_data(as_text=True)


@pytest.mark.parametrize("payload", [{}, {"publicToken": "nope"}, {"publicToken": "public-sandbox-<script>"},
                                     {"publicToken": 5}])
def test_complete_validates_public_token(papp, auth_client, payload):
    assert auth_client.post("/finance/connect/complete", json=payload).status_code == 400


def test_complete_exchange_failure(papp, auth_client, db):
    papp.fake.errors = {"/item/public_token/exchange": ["INVALID_PUBLIC_TOKEN"]}
    r = auth_client.post("/finance/connect/complete", json={"publicToken": "public-sandbox-1234abcd-5678"})
    assert r.status_code == 400 and r.get_json()["code"] == "INVALID_PUBLIC_TOKEN"
    assert not db.execute("SELECT 1 FROM enrollments WHERE id='item_new1'").fetchone()


def test_reconnect_update_mode(papp, auth_client, db):
    db.execute("UPDATE enrollments SET status='reconnect', last_error='ITEM_LOGIN_REQUIRED'")
    db.commit()
    html = auth_client.get(f"/finance/connect?enrollment_id={ITEM}").get_data(as_text=True)
    assert "Reconnect" in html
    link_calls = [b for p, b in papp.fake.calls if p == "/link/token/create"]
    assert link_calls[-1]["access_token"] == "access-sandbox-synth"
    r = auth_client.post("/finance/connect/complete", json={"publicToken": "public-sandbox-1234abcd-5678",
                                                            "enrollmentId": ITEM})
    assert r.status_code == 200
    assert db.execute("SELECT status FROM enrollments").fetchone()[0] == "ok"
    assert not any(p == "/item/public_token/exchange" for p, _ in papp.fake.calls)
    assert auth_client.get("/finance/connect?enrollment_id=item_missing").status_code == 404


def test_remove_enrollment_revokes_at_plaid(papp, auth_client, db):
    sync(papp, [page(added=[txn("r1", "a_chk", 1.0, "OTHER_OTHER")])])
    assert auth_client.post(f"/settings/enrollments/{ITEM}/delete").status_code == 302
    assert ("/item/remove", ) == tuple(p for p, _ in papp.fake.calls if p == "/item/remove")
    assert db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0  # cascaded


def test_remove_still_deletes_when_plaid_errors(papp, auth_client, db):
    papp.fake.errors = {"/item/remove": ["INTERNAL_SERVER_ERROR"]}
    auth_client.post(f"/settings/enrollments/{ITEM}/delete")
    assert not db.execute("SELECT 1 FROM enrollments").fetchone()


# ---- Category map ---------------------------------------------------------------------
@pytest.mark.parametrize("pfc,expected", [
    ("FOOD_AND_DRINK_GROCERIES", "Groceries"), ("FOOD_AND_DRINK_FAST_FOOD", "Eating Out"),
    ("TRANSPORTATION_GAS", "Gas & Auto"), ("GENERAL_SERVICES_AUTOMOTIVE", "Gas & Auto"),
    ("GENERAL_SERVICES_INSURANCE", "Insurance"), ("RENT_AND_UTILITIES_RENT", "Rent"),
    ("RENT_AND_UTILITIES_TELEPHONE", "Bills & Subscriptions"), ("BANK_FEES_OVERDRAFT_FEES", "Fees & Interest"),
    ("BANK_FEES_INTEREST_CHARGE", "Fees & Interest"), ("INCOME_SALARY", "Income"),
    ("INCOME_GIG_ECONOMY", "Side Income"), ("TRANSFER_IN_DEPOSIT", "Transfer"), ("TRANSFER_OUT_SAVINGS", "Transfer"),
    ("LOAN_PAYMENTS_CAR_PAYMENT", "Debt Payment"), ("MEDICAL_PHARMACIES_AND_SUPPLEMENTS", "Health"),
    ("TRAVEL_FLIGHTS", "Other"), ("SOMETHING_NEW", "Other"), ("GENERAL_MERCHANDISE", "Shopping & Personal"),
])
def test_plaid_category_map(pfc, expected):
    assert cat.map_provider(pfc) == expected


def test_plaid_maps_only_to_known_categories():
    assert set(C.PLAID_DETAILED_MAP.values()) | set(C.PLAID_PRIMARY_MAP.values()) <= set(C.CATEGORIES)
