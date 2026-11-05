import re
import secrets
from datetime import timedelta

from flask import (Blueprint, abort, current_app, flash, jsonify, render_template, request,
                   session, url_for)

from .. import constants as C
from ..db import get_db, log_job
from ..security import widen_csp
from ..services import categorize, now_iso, today_local
from ..services import finance as fin
from ..services import banks, plaid, teller
from ..crypto import decrypt_str
from . import f_choice, f_date, f_float, f_int, f_str, safe_next

bp = Blueprint("finance", __name__, url_prefix="/finance")


@bp.get("/")
def index():
    conn, today = get_db(), today_local()
    return render_template(
        "finance/index.html",
        budget=fin.budget(conn, today),
        util=fin.utilization(conn),
        ef=fin.emergency_fund(conn),
        fees=fin.fees_this_month(conn, today),
        upcoming=fin.upcoming_costs(conn, today),
        enrollments=conn.execute("SELECT id, institution, status, last_sync_at, last_error FROM enrollments").fetchall(),
    )


@bp.post("/sync")
def sync_now():
    conn, started = get_db(), now_iso()
    try:
        ok, msg = banks.sync_all(conn)
    except Exception as e:
        ok, msg = False, f"error={type(e).__name__}"
    log_job(conn, "sync", started, now_iso(), ok, msg)
    flash("Sync complete." if ok else f"Sync finished with errors ({msg.split('errors=')[-1]}).",
          "ok" if ok else "error")
    return safe_next("finance.index")


# ---- Transactions -----------------------------------------------------------
@bp.get("/transactions")
def transactions():
    conn = get_db()
    days = request.args.get("days", 30, type=int)
    days = days if days in (7, 14, 30, 60, 90) else 30
    sql = """SELECT t.*, a.name AS account_name, a.last_four FROM transactions t
             JOIN accounts a ON a.id=t.account_id WHERE t.date>=?"""
    args = [(today_local() - timedelta(days=days)).isoformat()]
    acct, cat = request.args.get("account"), request.args.get("category")
    if acct:
        sql += " AND t.account_id=?"
        args.append(acct)
    if cat in C.CATEGORIES:
        sql += " AND t.category=?"
        args.append(cat)
    rows = conn.execute(sql + " ORDER BY t.date DESC, t.id LIMIT 500", args).fetchall()
    return render_template("finance/transactions.html", rows=rows, days=days, account=acct, category=cat,
                           accounts=conn.execute("SELECT id, name, last_four FROM accounts ORDER BY name").fetchall())


@bp.post("/transactions/<txn_id>/category")
def set_category(txn_id):
    conn = get_db()
    t = conn.execute("SELECT * FROM transactions WHERE id=?", (txn_id,)).fetchone()
    if not t:
        abort(404)
    cat = f_choice("category", C.CATEGORIES)
    conn.execute("UPDATE transactions SET category=?, category_source='manual' WHERE id=?", (cat, txn_id))
    if request.form.get("make_rule"):
        pattern = f_str("pattern", 100).lower() or (t["counterparty"] or t["description"] or "").strip().lower()
        if len(pattern) >= 3:
            conn.execute("INSERT INTO merchant_rules(pattern, category) VALUES (?,?) "
                         "ON CONFLICT(pattern) DO UPDATE SET category=excluded.category", (pattern, cat))
            conn.commit()
            n = categorize.recategorize_matching(conn, pattern)
            flash(f"Rule saved; {n} other transactions updated.", "ok")
    conn.commit()
    return safe_next("finance.transactions")


# ---- Accounts ---------------------------------------------------------------
@bp.get("/accounts")
def accounts():
    rows = get_db().execute("SELECT * FROM accounts ORDER BY institution, name").fetchall()
    return render_template("finance/accounts.html", rows=rows)


@bp.post("/accounts/<acct_id>")
def update_account(acct_id):
    conn = get_db()
    if not conn.execute("SELECT 1 FROM accounts WHERE id=?", (acct_id,)).fetchone():
        abort(404)
    conn.execute(
        """UPDATE accounts SET role=?, include_in_budget=?, payoff_order=?, apr=?, min_payment=?,
           due_day=?, limit_override=? WHERE id=?""",
        (f_choice("role", C.ACCOUNT_ROLES), 1 if request.form.get("include_in_budget") else 0,
         f_int("payoff_order", lo=1, hi=99), f_float("apr"), f_float("min_payment"),
         f_int("due_day", lo=1, hi=31), f_float("limit_override"), acct_id),
    )
    conn.commit()
    flash("Account saved.", "ok")
    return safe_next("finance.accounts")


# ---- Credit -----------------------------------------------------------------
@bp.get("/credit")
def credit():
    conn = get_db()
    return render_template("finance/credit.html", util=fin.utilization(conn),
                           scores=conn.execute("SELECT * FROM credit_scores ORDER BY date DESC LIMIT 24").fetchall())


@bp.post("/credit/score")
def add_score():
    conn = get_db()
    d = f_date("date") or today_local()
    conn.execute("INSERT INTO credit_scores(date, score, source) VALUES (?,?,?)",
                 (d.isoformat(), f_int("score", lo=300, hi=900, required=True), f_str("source", 60) or None))
    conn.commit()
    return safe_next("finance.credit")


@bp.post("/credit/score/<int:score_id>/delete")
def delete_score(score_id):
    conn = get_db()
    conn.execute("DELETE FROM credit_scores WHERE id=?", (score_id,))
    conn.commit()
    return safe_next("finance.credit")


# ---- Bills ------------------------------------------------------------------
@bp.get("/bills")
def bills():
    return render_template("finance/bills.html",
                           rows=get_db().execute("SELECT * FROM bills ORDER BY due_day, name").fetchall())


def _bill_fields():
    cat = request.form.get("category") or None
    if cat and cat not in C.CATEGORIES:
        abort(400)
    return (f_str("name", 80, required=True), f_float("amount", 0), f_int("due_day", lo=1, hi=31, required=True),
            cat, f_int("remind_days", 2, lo=0, hi=28), 1 if request.form.get("active", "1") == "1" else 0)


@bp.post("/bills")
def add_bill():
    conn = get_db()
    conn.execute("INSERT INTO bills(name, amount, due_day, category, remind_days, active) VALUES (?,?,?,?,?,?)",
                 _bill_fields())
    conn.commit()
    return safe_next("finance.bills")


@bp.post("/bills/<int:bill_id>")
def update_bill(bill_id):
    conn = get_db()
    conn.execute("UPDATE bills SET name=?, amount=?, due_day=?, category=?, remind_days=?, active=? WHERE id=?",
                 (*_bill_fields(), bill_id))
    conn.commit()
    return safe_next("finance.bills")


@bp.post("/bills/<int:bill_id>/delete")
def delete_bill(bill_id):
    conn = get_db()
    conn.execute("DELETE FROM bills WHERE id=?", (bill_id,))
    conn.commit()
    return safe_next("finance.bills")


# ---- Upcoming costs ---------------------------------------------------------
@bp.get("/upcoming")
def upcoming():
    conn = get_db()
    return render_template("finance/upcoming.html", rows=fin.upcoming_costs(conn, today_local()),
                           paid=conn.execute("SELECT * FROM upcoming_costs WHERE status='paid' "
                                             "ORDER BY due_date DESC LIMIT 20").fetchall())


@bp.post("/upcoming")
def add_upcoming():
    conn = get_db()
    conn.execute("INSERT INTO upcoming_costs(name, due_date, amount_needed, saved) VALUES (?,?,?,?)",
                 (f_str("name", 80, required=True), f_date("due_date", required=True).isoformat(),
                  f_float("amount_needed", required=True), f_float("saved", 0)))
    conn.commit()
    return safe_next("finance.upcoming")


@bp.post("/upcoming/<int:cost_id>")
def update_upcoming(cost_id):
    conn = get_db()
    conn.execute("UPDATE upcoming_costs SET name=?, due_date=?, amount_needed=?, saved=?, status=? WHERE id=?",
                 (f_str("name", 80, required=True), f_date("due_date", required=True).isoformat(),
                  f_float("amount_needed", required=True), f_float("saved", 0),
                  f_choice("status", ("saving", "ready", "paid")), cost_id))
    conn.commit()
    return safe_next("finance.upcoming")


@bp.post("/upcoming/<int:cost_id>/delete")
def delete_upcoming(cost_id):
    conn = get_db()
    conn.execute("DELETE FROM upcoming_costs WHERE id=?", (cost_id,))
    conn.commit()
    return safe_next("finance.upcoming")


# ---- Weekly summary ---------------------------------------------------------
@bp.get("/summary")
def summary():
    return render_template("finance/summary.html", text=fin.weekly_summary(get_db(), today_local()))


# ---- Connect a bank (the ONLY pages that load a third-party script) ---------------
ENROLLMENT_RE = re.compile(r"^[A-Za-z0-9_\-]{1,100}$")
PUBLIC_TOKEN_RE = re.compile(r"^public-[a-z]+-[A-Za-z0-9\-]{8,120}$")


def _enrollment_or_400(conn, enrollment_id, provider):
    if not ENROLLMENT_RE.match(enrollment_id or ""):
        abort(400)
    enr = conn.execute("SELECT * FROM enrollments WHERE id=? AND provider=?", (enrollment_id, provider)).fetchone()
    if not enr:
        abort(404)
    return enr


@bp.get("/connect")
def connect():
    cfg = current_app.config["CC"]
    enrollment_id = request.args.get("enrollment_id", "")
    if cfg.BANK_PROVIDER == "plaid":
        return _connect_plaid(cfg, enrollment_id)
    return _connect_teller(cfg, enrollment_id)


def _connect_plaid(cfg, enrollment_id):
    conn, link_token, error = get_db(), None, None
    if not (cfg.PLAID_CLIENT_ID and cfg.PLAID_SECRET):
        error = "Plaid keys are not configured (PLAID_CLIENT_ID / PLAID_SECRET)."
    else:
        access = None
        if enrollment_id:
            access = decrypt_str(_enrollment_or_400(conn, enrollment_id, "plaid")["access_token_enc"])
        try:
            link_token = plaid.PlaidClient.from_config().link_token_create(access)
        except plaid.PlaidError as e:
            error = f"Plaid refused to start ({e.code})."
    # Per-response nonce: no 'unsafe-inline' scripts. Plaid's injected UI needs inline style
    # ATTRIBUTES (style-src-attr), which cannot run code; allowed on this page only.
    nonce = secrets.token_urlsafe(18)
    n = f"'nonce-{nonce}'"
    widen_csp(default_src=[C.PLAID_CDN_ORIGIN], script_src=[n, C.PLAID_LINK_SCRIPT], style_src=[n],
              style_src_elem=["'self'", n], style_src_attr=["'unsafe-inline'"], frame_src=[C.PLAID_CDN_ORIGIN],
              connect_src=[C.PLAID_HOSTS[cfg.PLAID_ENV] + "/"])
    return render_template("finance/connect_plaid.html", link_token=link_token, error=error, nonce=nonce,
                           enrollment_id=enrollment_id, script_url=C.PLAID_LINK_SCRIPT)


def _connect_teller(cfg, enrollment_id):
    if enrollment_id and not ENROLLMENT_RE.match(enrollment_id):
        abort(400)
    # Server-generated, single-use nonce bound to this session (token-reuse protection).
    nonce = secrets.token_urlsafe(24)
    session["teller_nonce"] = nonce
    widen_csp(script_src=C.TELLER_CONNECT_SCRIPT_ORIGINS,
              frame_src=C.TELLER_CONNECT_FRAME_ORIGINS,
              connect_src=C.TELLER_CONNECT_API_ORIGINS)
    return render_template("finance/connect.html", app_id=cfg.TELLER_APP_ID, env=cfg.TELLER_ENV,
                           enrollment_id=enrollment_id, script_url=C.TELLER_CONNECT_SCRIPT, nonce=nonce)


def _log_connect(conn, started, counts):
    log_job(conn, "connect", started, now_iso(), "error" not in counts,
            f"accounts={counts.get('accounts', 0)} new_posted={counts.get('new_posted', 0)}"
            + (f" error={counts['error']}" if "error" in counts else ""))


@bp.post("/connect/complete")
def connect_complete():
    data = request.get_json(silent=True) or {}
    if current_app.config["CC"].BANK_PROVIDER == "plaid":
        return _complete_plaid(data)
    return _complete_teller(data)


def _complete_plaid(data):
    conn, started = get_db(), now_iso()
    enrollment_id = data.get("enrollmentId") or ""
    if enrollment_id:  # update mode: same Item, nothing to exchange
        if not isinstance(enrollment_id, str):
            return jsonify(error="invalid_enrollment"), 400
        enr = _enrollment_or_400(conn, enrollment_id, "plaid")
        conn.execute("UPDATE enrollments SET status='ok', last_error=NULL WHERE id=?", (enr["id"],))
        conn.commit()
    else:
        public_token = data.get("publicToken")
        if not (isinstance(public_token, str) and PUBLIC_TOKEN_RE.match(public_token)):
            return jsonify(error="invalid_token"), 400
        institution = str(data.get("institution") or "")[:100]
        try:
            access_token, item_id = plaid.PlaidClient.from_config().exchange_public_token(public_token)
        except plaid.PlaidError as e:
            return jsonify(error="exchange_failed", code=e.code), 400
        if not ENROLLMENT_RE.match(item_id or ""):
            return jsonify(error="invalid_item"), 400
        banks.save_enrollment(conn, item_id, institution, access_token, "plaid")
        enrollment_id = item_id
    enr = conn.execute("SELECT * FROM enrollments WHERE id=?", (enrollment_id,)).fetchone()
    counts = plaid.sync_item(conn, enr)
    _log_connect(conn, started, counts)
    return jsonify(ok=True, redirect=url_for("finance.accounts"))


def _complete_teller(data):
    token = data.get("accessToken")
    enrollment_id = data.get("enrollmentId")
    institution = str(data.get("institution") or "")[:100]
    if not (isinstance(token, str) and 8 <= len(token) <= 200 and re.fullmatch(r"[A-Za-z0-9_\-]+", token)):
        return jsonify(error="invalid_token"), 400
    if not (isinstance(enrollment_id, str) and ENROLLMENT_RE.match(enrollment_id)):
        return jsonify(error="invalid_enrollment"), 400
    cfg = current_app.config["CC"]
    nonce = session.pop("teller_nonce", None)  # single use
    if cfg.TELLER_SIGNING_KEY and not teller.verify_enrollment_signatures(
            cfg.TELLER_SIGNING_KEY, data.get("signatures"), nonce, token, str(data.get("userId") or ""),
            enrollment_id, cfg.TELLER_ENV):
        return jsonify(error="bad_signature"), 400
    client = teller.TellerClient.from_config(token)
    try:
        client.accounts()  # verify the token before storing it
    except teller.TellerError as e:
        return jsonify(error="verify_failed", code=e.code), 400
    conn, started = get_db(), now_iso()
    banks.save_enrollment(conn, enrollment_id, institution, token, "teller")
    enr = conn.execute("SELECT * FROM enrollments WHERE id=?", (enrollment_id,)).fetchone()
    _log_connect(conn, started, teller.sync_enrollment(conn, enr, client))
    return jsonify(ok=True, redirect=url_for("finance.accounts"))
