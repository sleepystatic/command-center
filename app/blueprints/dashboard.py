import json

from flask import Blueprint, render_template

from ..db import get_db
from ..services import finance as fin
from ..services import tasks as task_svc
from ..services import today_local

bp = Blueprint("dashboard", __name__)


@bp.get("/")
def index():
    conn, today = get_db(), today_local()
    row = conn.execute("SELECT * FROM briefs ORDER BY date DESC LIMIT 1").fetchone()
    brief_counts = None
    if row:
        c = json.loads(row["content_json"])
        brief_counts = {"date": row["date"], **{k: len(v) for k, v in c.get("buckets", {}).items()}}
    return render_template(
        "dashboard.html",
        today=today,
        tasks=task_svc.today_tasks(conn, today),
        budget=fin.budget(conn, today),
        util=fin.utilization(conn),
        fees=fin.fees_this_month(conn, today),
        reconnect=conn.execute("SELECT id, institution FROM enrollments WHERE status='reconnect'").fetchall(),
        brief=brief_counts,
    )
