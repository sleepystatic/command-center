"""Sync against recorded SYNTHETIC fixtures shaped like Teller responses."""
import copy

import pytest

from app import constants as C
from app.config import load_config
from app import create_app
from app.crypto import decrypt_str
from app.db import connect, init_schema, seed_defaults
from app.services import teller as T

from .conftest import make_env

ENR = "enr_synth1"
CHK = {"id": "acc_chk1", "enrollment_id": ENR, "name": "Synthetic Checking", "type": "depository",
       "subtype": "checking", "last_four": "0001", "institution": {"id": "synth", "name": "Synth Bank"}}
CARD = {"id": "acc_card1", "enrollment_id": ENR, "name": "Synthetic Card", "type": "credit",
        "subtype": "credit_card", "last_four": "0002", "institution": {"id": "synth", "name": "Synth Bank"}}


def txn(tid, acct, amount, status="posted", desc="SYNTH", cat="general", cp=None, d="2026-11-05"):
    return {"id": tid, "account_id": acct, "amount": amount, "date": d, "description": desc, "status": status,
            "details": {"category": cat, "counterparty": {"name": cp, "type": "organization"}}}


FIXTURE = {
    "/accounts": [CHK, CARD],
    "/accounts/acc_chk1/balances": {"ledger": "1000.00", "available": "950.00"},
    "/accounts/acc_card1/balances": {"ledger": "300.00", "available": "700.00"},
    "/accounts/acc_chk1/transactions": [
        txn("t_chk_1", "acc_chk1", "-42.10", cat="groceries", cp="SYNTH GROCER"),
        txn("t_chk_2", "acc_chk1", "-250.00", desc="SYNTH BANK CARD PAYMENT", cat="general"),
        txn("t_chk_p", "acc_chk1", "-9.99", status="pending", cat="software"),
    ],
    "/accounts/acc_card1/transactions": [
        # Teller credit sign is unverified; fixture models "positive = purchase" and the flag inverts it.
        txn("t_card_1", "acc_card1", "18.00", cat="dining", cp="SYNTH CAFE"),
        txn("t_card_2", "acc_card1", "-250.00", desc="ONLINE PAYMENT THANK YOU"),
        txn("t_card_p", "acc_card1", "5.00", status="pending", cat="fuel"),
    ],
}


class FakeResp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, fixture, error=None):
        self.fixture, self.error, self.calls = fixture, error, []
        self.auth = self.cert = None

    def get(self, url, params=None, timeout=None):
        path = url.removeprefix(C.TELLER_API_BASE)
        self.calls.append((path, params))
        if self.error:
            return FakeResp(*self.error)
        return FakeResp(200, copy.deepcopy(self.fixture[path]))


@pytest.fixture
def tapp(tmp_path):
    cfg = load_config(make_env(tmp_path, TELLER_INVERT_CREDIT_SIGN="true"), load_dotenv_file=False)
    app = create_app(cfg)
    with app.app_context():
        conn = connect(cfg.DB_PATH)
        init_schema(conn)
        seed_defaults(conn)
        T.save_enrollment(conn, ENR, "Synth Bank", "test_token_synthetic")
        conn.close()
    return app


def run_sync(app, fixture=FIXTURE, error=None):
    with app.app_context():
        conn = connect(app.config["CC"].DB_PATH)
        sess = FakeSession(fixture, error)
        enr = conn.execute("SELECT * FROM enrollments WHERE id=?", (ENR,)).fetchone()
        counts = T.sync_enrollment(conn, enr, T.TellerClient("test_token_synthetic", cert=None, session=sess))
        return conn, counts, sess


def test_client_auth_scheme():
    s = FakeSession(FIXTURE)
    T.TellerClient("tok_synth", cert=("c.pem", "k.pem"), session=s)
    assert s.auth == ("tok_synth", "") and s.cert == ("c.pem", "k.pem")


def test_token_encrypted_at_rest(tapp):
    with tapp.app_context():
        conn = connect(tapp.config["CC"].DB_PATH)
        enc = conn.execute("SELECT access_token_enc FROM enrollments").fetchone()[0]
        assert b"test_token_synthetic" not in bytes(enc)
        assert decrypt_str(bytes(enc)) == "test_token_synthetic"


def test_sync_upserts_and_normalizes(tapp):
    conn, counts, sess = run_sync(tapp)
    assert counts == {"accounts": 2, "new_posted": 4, "pending": 2}
    rows = {r["id"]: r for r in conn.execute("SELECT * FROM transactions")}
    assert rows["t_chk_1"]["amount"] == -42.10 and rows["t_chk_1"]["category"] == "Groceries"
    assert rows["t_chk_1"]["counterparty"] == "SYNTH GROCER"
    # credit sign inverted by flag: purchase becomes negative, payment positive
    assert rows["t_card_1"]["amount"] == -18.00 and rows["t_card_1"]["category"] == "Eating Out"
    assert rows["t_card_2"]["amount"] == 250.00 and rows["t_card_2"]["category"] == "Transfer"
    # checking side of the card payment -> Debt Payment via seeded rule
    assert rows["t_chk_2"]["category"] == "Debt Payment" and rows["t_chk_2"]["category_source"] == "rule"
    acct = conn.execute("SELECT * FROM accounts WHERE id='acc_card1'").fetchone()
    assert (acct["ledger"], acct["available"], acct["role"]) == (300.0, 700.0, "card")
    assert ("/accounts/acc_chk1/transactions", {"count": C.TELLER_TXN_COUNT}) in sess.calls


def test_credit_sign_flag_off(tmp_path):
    cfg = load_config(make_env(tmp_path, TELLER_INVERT_CREDIT_SIGN="false"), load_dotenv_file=False)
    assert T.normalize_amount("18.00", "credit", cfg.TELLER_INVERT_CREDIT_SIGN) == 18.0
    assert T.normalize_amount("18.00", "credit", True) == -18.0
    assert T.normalize_amount("-18.00", "depository", True) == -18.0


def test_resync_preserves_owner_fields_and_manual_category(tapp):
    conn, _, _ = run_sync(tapp)
    conn.execute("UPDATE accounts SET role='ignore', payoff_order=3, apr=24.9, min_payment=35, due_day=12, "
                 "limit_override=1500, include_in_budget=0 WHERE id='acc_card1'")
    conn.execute("UPDATE transactions SET category='Business', category_source='manual' WHERE id='t_card_1'")
    conn.commit()
    conn, counts, _ = run_sync(tapp)
    a = conn.execute("SELECT * FROM accounts WHERE id='acc_card1'").fetchone()
    assert (a["role"], a["payoff_order"], a["apr"], a["min_payment"], a["due_day"], a["limit_override"],
            a["include_in_budget"]) == ("ignore", 3, 24.9, 35, 12, 1500, 0)
    assert conn.execute("SELECT category FROM transactions WHERE id='t_card_1'").fetchone()[0] == "Business"
    assert counts["new_posted"] == 0
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 6


def test_pending_replacement_no_double_count(tapp):
    run_sync(tapp)
    fx = copy.deepcopy(FIXTURE)
    # The pending charge posts under a NEW id; Teller no longer returns the pending one.
    fx["/accounts/acc_chk1/transactions"] = [
        txn("t_chk_1", "acc_chk1", "-42.10", cat="groceries"),
        txn("t_chk_2", "acc_chk1", "-250.00", desc="SYNTH BANK CARD PAYMENT"),
        txn("t_chk_posted_from_pending", "acc_chk1", "-9.99", cat="software"),
    ]
    conn, _, _ = run_sync(tapp, fx)
    ids = {r[0] for r in conn.execute("SELECT id FROM transactions WHERE account_id='acc_chk1'")}
    assert ids == {"t_chk_1", "t_chk_2", "t_chk_posted_from_pending"}
    assert conn.execute("SELECT COUNT(*) FROM transactions WHERE amount=-9.99").fetchone()[0] == 1
    # card pending untouched in other account
    assert conn.execute("SELECT 1 FROM transactions WHERE id='t_card_p'").fetchone()


def test_pending_that_posts_under_same_id(tapp):
    run_sync(tapp)
    fx = copy.deepcopy(FIXTURE)
    fx["/accounts/acc_chk1/transactions"][2]["status"] = "posted"
    conn, _, _ = run_sync(tapp, fx)
    assert conn.execute("SELECT status FROM transactions WHERE id='t_chk_p'").fetchone()[0] == "posted"


def test_disconnected_sets_reconnect_and_stores_code_only(tapp):
    body = {"error": {"code": "enrollment.disconnected.credentials_invalid", "message": "SYNTH secret detail"}}
    conn, counts, _ = run_sync(tapp, error=(404, body))
    e = conn.execute("SELECT * FROM enrollments").fetchone()
    assert e["status"] == "reconnect"
    assert e["last_error"] == "enrollment.disconnected.credentials_invalid"
    assert "secret" not in e["last_error"]
    assert counts["error"].startswith("enrollment.disconnected")


def test_other_error_keeps_status(tapp):
    conn, counts, _ = run_sync(tapp, error=(500, "not json"))
    e = conn.execute("SELECT * FROM enrollments").fetchone()
    assert e["status"] == "ok" and e["last_error"] == "http.500"


def test_sync_all_skips_reconnect_and_logs_counts_only(tapp, monkeypatch, caplog):
    calls = []
    monkeypatch.setattr(T, "sync_enrollment", lambda conn, enr: calls.append(enr["id"]) or
                        {"accounts": 1, "new_posted": 2, "pending": 0})
    with tapp.app_context():
        conn = connect(tapp.config["CC"].DB_PATH)
        conn.execute("INSERT INTO enrollments(id, access_token_enc, status) VALUES ('enr_dead', ?, 'reconnect')",
                     (b"x",))
        conn.commit()
        with caplog.at_level("INFO"):
            ok, msg = T.sync_all(conn)
    assert ok and calls == [ENR]
    assert msg.startswith("enrollments=1 accounts=1 new_posted=2 pending=0 bill_tasks=")
    assert "SYNTH" not in caplog.text and "test_token" not in caplog.text


def test_connect_complete_verifies_then_saves(auth_client, app, monkeypatch, db):
    monkeypatch.setattr(T.TellerClient, "from_config",
                        classmethod(lambda cls, token, session=None: T.TellerClient(
                            token, cert=None, session=FakeSession({**FIXTURE, "/accounts": [
                                {**CHK, "enrollment_id": "enr_new"}]}))))
    r = auth_client.post("/finance/connect/complete",
                         json={"accessToken": "test_token_new", "enrollmentId": "enr_new", "institution": "Synth"})
    assert r.status_code == 200 and r.get_json()["ok"] is True
    e = db.execute("SELECT * FROM enrollments WHERE id='enr_new'").fetchone()
    assert e and b"test_token_new" not in bytes(e["access_token_enc"])
    assert db.execute("SELECT COUNT(*) FROM accounts WHERE enrollment_id='enr_new'").fetchone()[0] == 1


def test_connect_complete_rejects_bad_token(auth_client, monkeypatch, db):
    monkeypatch.setattr(T.TellerClient, "from_config",
                        classmethod(lambda cls, token, session=None: T.TellerClient(
                            token, cert=None, session=FakeSession({}, error=(401, {"error": {"code": "unauthorized"}})))))
    r = auth_client.post("/finance/connect/complete",
                         json={"accessToken": "test_token_bad", "enrollmentId": "enr_bad"})
    assert r.status_code == 400 and r.get_json()["code"] == "unauthorized"
    assert not db.execute("SELECT 1 FROM enrollments WHERE id='enr_bad'").fetchone()


def test_connect_complete_requires_csrf(auth_client):
    r = auth_client.post("/finance/connect/complete", json={"accessToken": "x" * 10, "enrollmentId": "e"},
                         csrf=False)
    assert r.status_code == 400


@pytest.mark.parametrize("payload", [
    {}, {"accessToken": "short", "enrollmentId": "e"}, {"accessToken": "a" * 20, "enrollmentId": "bad id!"},
    {"accessToken": "<script>xxxxxxx", "enrollmentId": "e"},
])
def test_connect_complete_validates(auth_client, payload):
    assert auth_client.post("/finance/connect/complete", json=payload).status_code == 400
