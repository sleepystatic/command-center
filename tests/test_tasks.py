from datetime import date

import pytest

from app.services import tasks as T

AREAS = [(1, "Money"), (2, "Static Designs"), (3, "Reselling"), (4, "Vehicles"), (5, "Personal"), (6, "PixelFlip"),
         (7, "Piston Alley")]
WED = date(2026, 11, 4)  # a Wednesday


# ---- Quick-add grammar --------------------------------------------------------
def test_example_from_spec():
    p = T.parse_quick_add("Call client re invoice !1 #static ^fri *weekly", AREAS, WED)
    assert p.title == "Call client re invoice"
    assert p.priority == 1 and p.area_id == 2 and p.recur == "weekly"
    assert p.due_date == date(2026, 11, 6)
    assert not p.warnings


def test_tokens_anywhere():
    p = T.parse_quick_add("!2 ^tom fix #veh brakes", AREAS, WED)
    assert p.title == "fix brakes" and p.priority == 2 and p.area_id == 4
    assert p.due_date == date(2026, 11, 5)


@pytest.mark.parametrize("tok,expected", [
    ("^today", date(2026, 11, 4)),
    ("^wed", date(2026, 11, 4)),         # nearest occurrence including today
    ("^tue", date(2026, 11, 10)),
    ("^mon", date(2026, 11, 9)),
    ("^sun", date(2026, 11, 8)),
    ("^2026-12-25", date(2026, 12, 25)),
    ("^+3d", date(2026, 11, 7)),
    ("^+0d", date(2026, 11, 4)),
])
def test_due_tokens(tok, expected):
    assert T.parse_quick_add(f"x {tok}", AREAS, WED).due_date == expected


def test_bad_tokens_stay_in_title_and_flag():
    p = T.parse_quick_add("buy ^2026-02-30 !9 *yearly", AREAS, WED)
    assert p.due_date is None and p.priority is None and p.recur is None
    assert p.title == "buy ^2026-02-30 !9 *yearly"
    assert any("date" in w for w in p.warnings)


def test_area_ambiguous_and_unknown():
    p = T.parse_quick_add("x #p", AREAS, WED)  # Personal, PixelFlip, PistonAlley
    assert p.area_id is None and "ambiguous" in p.warnings[0]
    p = T.parse_quick_add("x #nope", AREAS, WED)
    assert p.area_id is None and "unknown" in p.warnings[0]


def test_area_spaces_removed_case_insensitive():
    assert T.parse_quick_add("x #STATICDES", AREAS, WED).area_id == 2
    assert T.parse_quick_add("x #pistonalley", AREAS, WED).area_id == 7
    assert T.parse_quick_add("x #pix", AREAS, WED).area_id == 6


def test_empty_title():
    assert T.parse_quick_add("!1 #money", AREAS, WED).title == ""


# ---- Recurrence -----------------------------------------------------------------
@pytest.mark.parametrize("recur,base,expected", [
    ("daily", date(2026, 12, 31), date(2027, 1, 1)),
    ("weekly", date(2026, 11, 4), date(2026, 11, 11)),
    ("weekdays", date(2026, 11, 6), date(2026, 11, 9)),   # Fri -> Mon
    ("weekdays", date(2026, 11, 7), date(2026, 11, 9)),   # Sat -> Mon
    ("weekdays", date(2026, 11, 4), date(2026, 11, 5)),
    ("monthly", date(2027, 1, 31), date(2027, 2, 28)),    # clamp
    ("monthly", date(2028, 1, 31), date(2028, 2, 29)),    # leap year clamp
    ("monthly", date(2026, 3, 31), date(2026, 4, 30)),
    ("monthly", date(2026, 12, 15), date(2027, 1, 15)),
])
def test_next_occurrence(recur, base, expected):
    assert T.next_occurrence(recur, base) == expected


def test_complete_recurring_creates_next(app, db):
    with app.app_context():
        tid = T.create_task(db, "synthetic recurring", due_date=date(2027, 1, 31), recur="monthly")
        new_id = T.complete_task(db, tid, date(2027, 2, 1))
    assert db.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()[0] == "done"
    nxt = db.execute("SELECT * FROM tasks WHERE id=?", (new_id,)).fetchone()
    assert nxt["due_date"] == "2027-02-28" and nxt["recur"] == "monthly" and nxt["status"] == "next"


def test_complete_recurring_without_due_uses_today(app, db):
    with app.app_context():
        tid = T.create_task(db, "x", recur="daily")
        new_id = T.complete_task(db, tid, WED)
    assert db.execute("SELECT due_date FROM tasks WHERE id=?", (new_id,)).fetchone()[0] == "2026-11-05"


def test_complete_twice_is_noop(app, db):
    with app.app_context():
        tid = T.create_task(db, "x", recur="daily", due_date=WED)
        T.complete_task(db, tid, WED)
        assert T.complete_task(db, tid, WED) is None
    assert db.execute("SELECT COUNT(*) FROM tasks WHERE title='x'").fetchone()[0] == 2


# ---- Today ranking ----------------------------------------------------------------
def test_today_ranking(app, db):
    money = db.execute("SELECT id FROM areas WHERE name='Money'").fetchone()[0]       # tier 1
    vehicles = db.execute("SELECT id FROM areas WHERE name='Vehicles'").fetchone()[0]  # tier 3
    db.execute("DELETE FROM tasks")
    with app.app_context():
        ids = {
            "next_p4": T.create_task(db, "next p4", status="next"),
            "next_money": T.create_task(db, "next money", status="next", area_id=money),
            "doing_veh": T.create_task(db, "doing veh", status="doing", area_id=vehicles),
            "due_today": T.create_task(db, "due today", due_date=WED, priority=4),
            "overdue": T.create_task(db, "overdue", due_date=date(2026, 11, 1), priority=4),
            "future": T.create_task(db, "future", due_date=date(2026, 11, 20), status="inbox"),
            "inbox": T.create_task(db, "inbox only", status="inbox"),
            "done": T.create_task(db, "done", status="done", due_date=date(2026, 11, 1)),
            "explicit_p1": T.create_task(db, "explicit p1 in vehicles", status="next", area_id=vehicles, priority=1),
        }
        db.commit()
        titles = [t["title"] for t in T.today_tasks(db, WED)]
    assert titles == ["overdue", "due today", "doing veh", "next money", "explicit p1 in vehicles", "next p4"]
    assert ids["future"] and "inbox only" not in titles and "done" not in titles


def test_today_limit(app, db):
    with app.app_context():
        for i in range(20):
            T.create_task(db, f"t{i}", status="next")
        db.commit()
        assert len(T.today_tasks(db, WED)) == 12


def test_effective_priority():
    assert T.effective_priority(2, 4) == 2
    assert T.effective_priority(None, 3) == 3
    assert T.effective_priority(None, None) == 4


# ---- Bills -> tasks ----------------------------------------------------------------
def _bill(db, due_day, last_paid=None, remind=2, amount=50.0):
    cur = db.execute("INSERT INTO bills(name, amount, due_day, remind_days, last_paid_month) VALUES (?,?,?,?,?)",
                     ("Synthetic Utility", amount, due_day, remind, last_paid))
    db.commit()
    return cur.lastrowid


def test_bill_task_created_in_window(app, db):
    bid = _bill(db, 6)
    with app.app_context():
        assert T.generate_bill_tasks(db, date(2026, 11, 3)) == 0   # too early (due 6th, remind 2)
        assert T.generate_bill_tasks(db, date(2026, 11, 4)) == 1
        assert T.generate_bill_tasks(db, date(2026, 11, 5)) == 0   # idempotent
    t = db.execute("SELECT * FROM tasks WHERE bill_id=?", (bid,)).fetchone()
    assert t["title"] == "Pay Synthetic Utility (~$50)"
    assert t["priority"] == 1 and t["due_date"] == "2026-11-06" and t["bill_month"] == "2026-11"
    assert t["area_id"] == db.execute("SELECT id FROM areas WHERE name='Money'").fetchone()[0]


def test_bill_due_day_clamped(app, db):
    bid = _bill(db, 31)
    with app.app_context():
        T.generate_bill_tasks(db, date(2027, 2, 27))
    assert db.execute("SELECT due_date FROM tasks WHERE bill_id=?", (bid,)).fetchone()[0] == "2027-02-28"


def test_bill_paid_rolls_to_next_month(app, db):
    bid = _bill(db, 2, last_paid="2026-11")
    with app.app_context():
        assert T.generate_bill_tasks(db, date(2026, 11, 29)) == 0
        assert T.generate_bill_tasks(db, date(2026, 11, 30)) == 1
    t = db.execute("SELECT * FROM tasks WHERE bill_id=?", (bid,)).fetchone()
    assert t["due_date"] == "2026-12-02" and t["bill_month"] == "2026-12"


def test_completing_bill_task_marks_paid(app, db):
    bid = _bill(db, 6)
    with app.app_context():
        T.generate_bill_tasks(db, date(2026, 11, 5))
        tid = db.execute("SELECT id FROM tasks WHERE bill_id=?", (bid,)).fetchone()[0]
        T.complete_task(db, tid, date(2026, 11, 5))
        assert T.generate_bill_tasks(db, date(2026, 11, 6)) == 0  # next cycle is December
    assert db.execute("SELECT last_paid_month FROM bills WHERE id=?", (bid,)).fetchone()[0] == "2026-11"


def test_inactive_bill_ignored(app, db):
    bid = _bill(db, 6)
    db.execute("UPDATE bills SET active=0 WHERE id=?", (bid,))
    db.commit()
    with app.app_context():
        assert T.generate_bill_tasks(db, date(2026, 11, 6)) == 0


# ---- Seed + Notion import ---------------------------------------------------------
def test_credit_score_task_seeded(db):
    t = db.execute("SELECT * FROM tasks WHERE title='Log credit score'").fetchone()
    assert t["recur"] == "monthly"


def test_notion_import(app, db, tmp_path):
    p = tmp_path / "export.csv"
    p.write_text(
        "﻿Name,Status,Priority,Due Date,Project,Tags\n"
        "Synthetic one,In progress,High,\"November 20, 2026\",Reselling,a\n"
        "Synthetic two,Done,P3,2026-11-01,Unknown Area,b\n"
        "Synthetic three,Not started,,,static designs,\n"
        ",Done,,,,\n",
        encoding="utf-8",
    )
    with app.app_context():
        s = T.import_notion_csv(db, str(p))
    assert s["imported"] == 3 and s["skipped"] == 1 and s["unmatched_areas"] == 1
    assert s["ignored_columns"] == ["Tags"]
    one = db.execute("SELECT t.*, a.name AS area FROM tasks t LEFT JOIN areas a ON a.id=t.area_id "
                     "WHERE title='Synthetic one'").fetchone()
    assert (one["status"], one["priority"], one["due_date"], one["area"], one["source"]) == (
        "doing", 1, "2026-11-20", "Reselling", "notion")
    two = db.execute("SELECT * FROM tasks WHERE title='Synthetic two'").fetchone()
    assert two["status"] == "done" and two["priority"] == 3 and two["completed_at"]
    three = db.execute("SELECT * FROM tasks WHERE title='Synthetic three'").fetchone()
    assert three["status"] == "next" and three["area_id"] is not None


# ---- Views ----------------------------------------------------------------------
def test_quick_add_route_and_views(auth_client, db):
    r = auth_client.post("/tasks/add", {"text": "Synthetic route task !2 #money ^today", "next": "/tasks/"})
    assert r.status_code == 302
    t = db.execute("SELECT * FROM tasks WHERE title='Synthetic route task'").fetchone()
    assert t["priority"] == 2 and t["status"] == "inbox"
    for v in ("open", "inbox", "next", "doing", "waiting", "done"):
        assert auth_client.get(f"/tasks/?view={v}").status_code == 200
    assert auth_client.get(f"/tasks/{t['id']}").status_code == 200
    assert auth_client.post(f"/tasks/{t['id']}", {"title": "Renamed", "status": "doing", "priority": "",
                                                  "area_id": "", "due_date": "", "recur": ""}).status_code == 302
    assert db.execute("SELECT status FROM tasks WHERE id=?", (t["id"],)).fetchone()[0] == "doing"
    assert auth_client.post(f"/tasks/{t['id']}/done").status_code == 302
    assert auth_client.post(f"/tasks/{t['id']}/delete").status_code == 302
    assert not db.execute("SELECT 1 FROM tasks WHERE id=?", (t["id"],)).fetchone()


def test_task_title_escaped(auth_client):
    auth_client.post("/tasks/add", {"text": "<script>alert(1)</script> ^today"})
    html = auth_client.get("/").get_data(as_text=True)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_monthly_anchor_no_drift(app, db):
    with app.app_context():
        tid = T.create_task(db, "synthetic monthly", due_date=date(2027, 1, 31), recur="monthly")
        feb = T.complete_task(db, tid, date(2027, 1, 31))
        mar = T.complete_task(db, feb, date(2027, 2, 28))
        apr = T.complete_task(db, mar, date(2027, 3, 31))
    dues = [db.execute("SELECT due_date FROM tasks WHERE id=?", (i,)).fetchone()[0] for i in (feb, mar, apr)]
    assert dues == ["2027-02-28", "2027-03-31", "2027-04-30"]


def test_next_occurrence_anchor():
    assert T.next_occurrence("monthly", date(2027, 2, 28), 31) == date(2027, 3, 31)
    assert T.next_occurrence("monthly", date(2027, 2, 28)) == date(2027, 3, 28)


def test_migration_adds_recur_day(tmp_path):
    import sqlite3
    from app.db import init_schema
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT NOT NULL, notes TEXT, area_id INTEGER, "
              "priority INTEGER, status TEXT NOT NULL DEFAULT 'inbox', due_date TEXT, recur TEXT, "
              "created_at TEXT NOT NULL, completed_at TEXT, source TEXT NOT NULL DEFAULT 'manual', "
              "bill_id INTEGER, bill_month TEXT, UNIQUE (bill_id, bill_month))")
    init_schema(c)
    init_schema(c)  # idempotent
    assert "recur_day" in {r[1] for r in c.execute("PRAGMA table_info(tasks)")}


def test_notion_import_real_shape(app, db, tmp_path):
    """Synthetic rows shaped like the owner's Notion Tasks export (Task/Status/Tier/Area/Due/Notes)."""
    p = tmp_path / "tasks.csv"
    p.write_text(
        "Task,Status,Tier,Area,Due,Notes,Effort,Cost,Last Edited\n"
        "Synthetic brakes,Next,T3 Vehicles,Car,\"November 12, 2026\",check pads,Session (1-3h),120,x\n"
        "Synthetic card plan,Next,T1 Money Leak,Credit,,,Quick (<30m),,x\n"
        "Synthetic idea,Backlog,T4 Creative,Piston Alley,,,,,x\n"
        "Synthetic other,Inbox,,Unmapped,,,,,x\n",
        encoding="utf-8",
    )
    with app.app_context():
        s = T.import_notion_csv(db, str(p), T.parse_area_map("Car=Vehicles, Bike=Vehicles,Credit=Money"))
    assert s["imported"] == 4 and s["unmatched_areas"] == 1
    assert set(s["ignored_columns"]) == {"Effort", "Cost", "Last Edited"}
    rows = {r["title"]: r for r in db.execute(
        "SELECT t.*, a.name AS area FROM tasks t LEFT JOIN areas a ON a.id=t.area_id WHERE source='notion'")}
    b = rows["Synthetic brakes"]
    assert (b["status"], b["priority"], b["area"], b["due_date"], b["notes"]) == (
        "next", 3, "Vehicles", "2026-11-12", "check pads")
    assert (rows["Synthetic card plan"]["priority"], rows["Synthetic card plan"]["area"]) == (1, "Money")
    assert rows["Synthetic idea"]["status"] == "inbox" and rows["Synthetic idea"]["area"] == "Piston Alley"
    assert rows["Synthetic other"]["area"] is None


def test_parse_area_map():
    assert T.parse_area_map("Car=Vehicles, bike = Vehicles,bad,=x") == {"car": "Vehicles", "bike": "Vehicles"}
