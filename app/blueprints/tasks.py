from flask import Blueprint, abort, flash, render_template, request

from .. import constants as C
from ..db import get_db
from ..services import tasks as task_svc
from ..services import today_local
from . import f_choice, f_date, f_int, f_str, safe_next

bp = Blueprint("tasks", __name__, url_prefix="/tasks")

VIEWS = ("open",) + C.TASK_STATUSES


def _areas(conn):
    return conn.execute("SELECT * FROM areas ORDER BY tier, sort, name").fetchall()


@bp.get("/")
def index():
    conn = get_db()
    view = request.args.get("view", "open")
    if view not in VIEWS:
        view = "open"
    area_id = request.args.get("area", type=int)
    return render_template("tasks/index.html", tasks=task_svc.list_tasks(conn, view, area_id),
                           view=view, area_id=area_id, areas=_areas(conn), views=VIEWS,
                           today_date=today_local())


@bp.post("/add")
def add():
    conn = get_db()
    text = f_str("text", 500, required=True)
    areas = [(a["id"], a["name"]) for a in _areas(conn)]
    p = task_svc.parse_quick_add(text, areas, today_local())
    if not p.title:
        flash("Task needs a title.", "error")
        return safe_next("tasks.index")
    task_svc.create_task(conn, p.title, area_id=p.area_id, priority=p.priority, due_date=p.due_date, recur=p.recur)
    conn.commit()
    flash("Added." + (" Note: " + "; ".join(p.warnings) if p.warnings else ""),
          "warn" if p.warnings else "ok")
    return safe_next("tasks.index")


def _task_or_404(conn, task_id):
    t = conn.execute(task_svc.TASK_SELECT + " WHERE t.id=?", (task_id,)).fetchone()
    if not t:
        abort(404)
    return t


@bp.get("/<int:task_id>")
def edit(task_id):
    conn = get_db()
    return render_template("tasks/edit.html", t=_task_or_404(conn, task_id), areas=_areas(conn))


@bp.post("/<int:task_id>")
def update(task_id):
    conn = get_db()
    _task_or_404(conn, task_id)
    area_id = f_int("area_id")
    if area_id and not conn.execute("SELECT 1 FROM areas WHERE id=?", (area_id,)).fetchone():
        abort(400)
    recur = request.form.get("recur") or None
    if recur and recur not in C.TASK_RECUR:
        abort(400)
    due = f_date("due_date")
    conn.execute(
        "UPDATE tasks SET title=?, notes=?, area_id=?, priority=?, status=?, due_date=?, recur=?, recur_day=? "
        "WHERE id=?",
        (f_str("title", 300, required=True), f_str("notes", 4000) or None, area_id,
         f_int("priority", lo=1, hi=4), f_choice("status", C.TASK_STATUSES),
         due.isoformat() if due else None, recur, due.day if (recur == "monthly" and due) else None, task_id),
    )
    conn.commit()
    return safe_next("tasks.index")


@bp.post("/<int:task_id>/done")
def done(task_id):
    conn = get_db()
    _task_or_404(conn, task_id)
    if task_svc.complete_task(conn, task_id, today_local()):
        flash("Done. Next occurrence created.", "ok")
    return safe_next("tasks.index")


@bp.post("/<int:task_id>/status")
def set_status(task_id):
    conn = get_db()
    _task_or_404(conn, task_id)
    status = f_choice("status", C.TASK_STATUSES)
    if status == "done":
        task_svc.complete_task(conn, task_id, today_local())
    else:
        conn.execute("UPDATE tasks SET status=?, completed_at=NULL WHERE id=?", (status, task_id))
        conn.commit()
    return safe_next("tasks.index")


@bp.post("/<int:task_id>/delete")
def delete(task_id):
    conn = get_db()
    conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
    conn.commit()
    return safe_next("tasks.index")

