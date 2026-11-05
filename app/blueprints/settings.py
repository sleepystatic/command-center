import json

from flask import Blueprint, abort, flash, render_template, request

from .. import constants as C
from ..db import get_db, get_json_setting, get_setting, set_setting
from ..services import banks
from . import f_float, f_int, f_str, safe_next

bp = Blueprint("settings", __name__, url_prefix="/settings")

BRIEF_LIST_KEYS = tuple(C.DEFAULT_BRIEF_RULES)


@bp.get("/")
def index():
    conn = get_db()
    return render_template(
        "settings.html",
        alloc=get_json_setting(conn, "budget_allocations", {}),
        payroll_match=get_setting(conn, "payroll_match", ""),
        paycheck_min=get_setting(conn, "paycheck_min", "0"),
        ef_goal=get_setting(conn, "ef_goal", "0"),
        areas=conn.execute("SELECT * FROM areas ORDER BY tier, sort, name").fetchall(),
        rules=conn.execute("SELECT * FROM merchant_rules ORDER BY pattern").fetchall(),
        brief_rules={**C.DEFAULT_BRIEF_RULES, **get_json_setting(conn, "brief_rules", {})},
        enrollments=conn.execute("SELECT id, institution, status, last_sync_at FROM enrollments").fetchall(),
        log=conn.execute("SELECT * FROM sync_log ORDER BY id DESC LIMIT 15").fetchall(),
    )


@bp.post("/budget")
def budget():
    conn = get_db()
    alloc = {k: f_float(f"alloc_{k}", 0) for k, _ in C.ALLOCATION_KEYS}
    set_setting(conn, "budget_allocations", json.dumps(alloc))
    set_setting(conn, "payroll_match", f_str("payroll_match", 60))
    set_setting(conn, "paycheck_min", str(f_float("paycheck_min", 0)))
    set_setting(conn, "ef_goal", str(f_float("ef_goal", 0)))
    conn.commit()
    flash("Budget saved.", "ok")
    return safe_next("settings.index")


@bp.post("/areas")
def add_area():
    conn = get_db()
    conn.execute("INSERT OR IGNORE INTO areas(name, tier, sort) VALUES (?,?,?)",
                 (f_str("name", 40, required=True), f_int("tier", lo=1, hi=4, required=True), f_int("sort", 99)))
    conn.commit()
    return safe_next("settings.index")


@bp.post("/areas/<int:area_id>")
def update_area(area_id):
    conn = get_db()
    conn.execute("UPDATE areas SET name=?, tier=?, sort=? WHERE id=?",
                 (f_str("name", 40, required=True), f_int("tier", lo=1, hi=4, required=True),
                  f_int("sort", 0), area_id))
    conn.commit()
    return safe_next("settings.index")


@bp.post("/areas/<int:area_id>/delete")
def delete_area(area_id):
    conn = get_db()
    conn.execute("DELETE FROM areas WHERE id=?", (area_id,))
    conn.commit()
    return safe_next("settings.index")


@bp.post("/rules/<int:rule_id>/delete")
def delete_rule(rule_id):
    conn = get_db()
    conn.execute("DELETE FROM merchant_rules WHERE id=?", (rule_id,))
    conn.commit()
    return safe_next("settings.index")


@bp.post("/brief-rules")
def brief_rules():
    conn = get_db()
    rules = {}
    for k in BRIEF_LIST_KEYS:
        items = [s.strip().lower() for s in request.form.get(k, "").replace("\n", ",").split(",")]
        rules[k] = [s for s in items if s][:100]
    set_setting(conn, "brief_rules", json.dumps(rules))
    conn.commit()
    flash("Brief rules saved.", "ok")
    return safe_next("settings.index")


@bp.post("/enrollments/<enrollment_id>/delete")
def delete_enrollment(enrollment_id):
    conn = get_db()
    if not conn.execute("SELECT 1 FROM enrollments WHERE id=?", (enrollment_id,)).fetchone():
        abort(404)
    banks.remove_enrollment(conn, enrollment_id)  # revokes at Plaid, then cascades accounts + transactions
    flash("Bank connection and its data removed.", "ok")
    return safe_next("settings.index")
