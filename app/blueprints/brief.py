import json

from flask import Blueprint, flash, render_template

from ..db import get_db, log_job
from ..services import gmail, now_iso
from . import safe_next

bp = Blueprint("brief", __name__, url_prefix="/brief")

BUCKET_TITLES = {"money": "Money", "business": "Business", "deadlines": "Deadlines", "needs_reply": "Needs reply"}


@bp.get("/")
def index():
    conn = get_db()
    row = conn.execute("SELECT * FROM briefs ORDER BY date DESC LIMIT 1").fetchone()
    content = json.loads(row["content_json"]) if row else None
    authorized = bool(conn.execute("SELECT 1 FROM settings WHERE key='gmail_token_enc' AND value!=''").fetchone())
    return render_template("brief/index.html", row=row, content=content, titles=BUCKET_TITLES,
                           authorized=authorized)


@bp.post("/refresh")
def refresh():
    conn, started = get_db(), now_iso()
    ok, msg = gmail.run_brief(conn)
    log_job(conn, "brief", started, now_iso(), ok, msg)
    flash("Brief refreshed." if ok else f"Brief failed ({msg}).", "ok" if ok else "error")
    return safe_next("brief.index")
