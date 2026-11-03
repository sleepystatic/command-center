"""Quick-add parser, recurrence, Today ranking, bills -> tasks, Notion import."""
import calendar
import csv
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .. import constants as C
from . import now_iso, today_local

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


# ---- Date helpers -----------------------------------------------------------
def clamp_day(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def add_months(d: date, n: int, day: int | None = None) -> date:
    m = d.month - 1 + n
    return clamp_day(d.year + m // 12, m % 12 + 1, day or d.day)


def next_occurrence(recur: str, base: date, anchor_day: int | None = None) -> date:
    if recur == "daily":
        return base + timedelta(days=1)
    if recur == "weekdays":
        d = base + timedelta(days=1)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        return d
    if recur == "weekly":
        return base + timedelta(days=7)
    if recur == "monthly":
        # anchor_day keeps Jan 31 -> Feb 28 -> Mar 31 instead of drifting to the 28th.
        return add_months(base, 1, anchor_day or base.day)
    raise ValueError(recur)


# ---- Quick-add --------------------------------------------------------------
@dataclass
class Parsed:
    title: str
    priority: int | None = None
    area_id: int | None = None
    due_date: date | None = None
    recur: str | None = None
    warnings: list[str] = field(default_factory=list)


def _parse_due(tok: str, today: date) -> date | None:
    t = tok.lower()
    if t == "today":
        return today
    if t in ("tom", "tomorrow"):
        return today + timedelta(days=1)
    if t[:3] in WEEKDAYS and len(t) <= 9 and t.isalpha():
        target = WEEKDAYS.index(t[:3])
        return today + timedelta(days=(target - today.weekday()) % 7)
    m = re.fullmatch(r"\+(\d{1,3})d", t)
    if m:
        return today + timedelta(days=int(m.group(1)))
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
        try:
            return date.fromisoformat(t)
        except ValueError:
            return None
    return None


def match_area(areas, token: str) -> tuple[int | None, str | None]:
    """areas: iterable of (id, name). Returns (area_id, warning)."""
    key = token.lower()
    norm = [(aid, name.replace(" ", "").lower()) for aid, name in areas]
    exact = [aid for aid, n in norm if n == key]
    if exact:
        return exact[0], None
    hits = [aid for aid, n in norm if n.startswith(key)]
    if len(hits) == 1:
        return hits[0], None
    return None, ("ambiguous" if hits else "unknown") + f" area #{token}"


def parse_quick_add(text: str, areas, today: date) -> Parsed:
    words, p = [], Parsed(title="")
    for tok in text.split():
        if re.fullmatch(r"![1-4]", tok):
            p.priority = int(tok[1])
        elif tok.startswith("#") and len(tok) > 1:
            p.area_id, warn = match_area(areas, tok[1:])
            if warn:
                p.warnings.append(warn)
        elif tok.startswith("^") and len(tok) > 1:
            d = _parse_due(tok[1:], today)
            if d:
                p.due_date = d
            else:
                p.warnings.append(f"unrecognized date {tok}")
                words.append(tok)
        elif tok.startswith("*") and tok[1:].lower() in C.TASK_RECUR:
            p.recur = tok[1:].lower()
        else:
            words.append(tok)
    p.title = " ".join(words).strip()
    return p


# ---- Persistence ------------------------------------------------------------
def create_task(conn, title, *, notes=None, area_id=None, priority=None, status="inbox",
                due_date=None, recur=None, source="manual", bill_id=None, bill_month=None,
                recur_day=None) -> int | None:
    due_iso = due_date.isoformat() if isinstance(due_date, date) else due_date
    if recur == "monthly" and recur_day is None and due_iso:
        recur_day = int(due_iso[8:10])
    cur = conn.execute(
        """INSERT OR IGNORE INTO tasks(title, notes, area_id, priority, status, due_date, recur, recur_day,
               created_at, source, bill_id, bill_month) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (title, notes, area_id, priority, status, due_iso, recur,
         recur_day if recur == "monthly" else None, now_iso(), source, bill_id, bill_month),
    )
    return cur.lastrowid if cur.rowcount else None


def area_by_name(conn, name: str):
    return conn.execute("SELECT * FROM areas WHERE lower(name)=lower(?)", (name,)).fetchone()


def complete_task(conn, task_id: int, today: date) -> int | None:
    """Mark done; spawn the next occurrence for recurring tasks; mark bills paid. Returns new id."""
    t = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not t or t["status"] == "done":
        return None
    conn.execute("UPDATE tasks SET status='done', completed_at=? WHERE id=?", (now_iso(), task_id))
    if t["bill_id"] and t["bill_month"]:
        conn.execute(
            "UPDATE bills SET last_paid_month=? WHERE id=? AND (last_paid_month IS NULL OR last_paid_month<?)",
            (t["bill_month"], t["bill_id"], t["bill_month"]),
        )
    new_id = None
    if t["recur"]:
        base = date.fromisoformat(t["due_date"]) if t["due_date"] else today
        new_id = create_task(
            conn, t["title"], notes=t["notes"], area_id=t["area_id"], priority=t["priority"],
            status="next", due_date=next_occurrence(t["recur"], base, t["recur_day"]), recur=t["recur"],
            source="manual" if t["source"] == "bill" else t["source"], recur_day=t["recur_day"],
        )
    conn.commit()
    return new_id


TASK_SELECT = """
SELECT t.*, a.name AS area_name, a.tier AS area_tier,
       COALESCE(t.priority, a.tier, %d) AS eff_priority
FROM tasks t LEFT JOIN areas a ON a.id = t.area_id
""" % C.DEFAULT_PRIORITY


def effective_priority(task_priority, area_tier) -> int:
    return task_priority or area_tier or C.DEFAULT_PRIORITY


def today_sort_key(t, today_iso: str):
    due = t["due_date"]
    return (
        0 if due and due < today_iso else 1,
        0 if due == today_iso else 1,
        0 if t["status"] == "doing" else 1,
        t["eff_priority"],
        due is None,
        due or "",
        t["created_at"],
    )


def today_tasks(conn, today: date, limit: int = C.TODAY_LIMIT):
    ti = today.isoformat()
    rows = conn.execute(
        TASK_SELECT + " WHERE t.status!='done' AND ((t.due_date IS NOT NULL AND t.due_date<=?)"
        " OR t.status IN ('doing','next'))",
        (ti,),
    ).fetchall()
    return sorted(rows, key=lambda r: today_sort_key(r, ti))[:limit]


def list_tasks(conn, status: str | None = None, area_id: int | None = None):
    sql, args = TASK_SELECT + " WHERE 1=1", []
    if status == "open" or status is None:
        sql += " AND t.status!='done'"
    elif status in C.TASK_STATUSES:
        sql += " AND t.status=?"
        args.append(status)
    if area_id:
        sql += " AND t.area_id=?"
        args.append(area_id)
    sql += " ORDER BY eff_priority, t.due_date IS NULL, t.due_date, t.created_at"
    if status == "done":
        sql = sql.replace("ORDER BY eff_priority,", "ORDER BY t.completed_at DESC,")
    return conn.execute(sql + " LIMIT 300", args).fetchall()


# ---- Bills -> tasks ---------------------------------------------------------
def bill_cycle(bill, today: date) -> tuple[str, date]:
    this_month = today.strftime("%Y-%m")
    cycle = today.replace(day=1)
    if bill["last_paid_month"] and bill["last_paid_month"] >= this_month:
        cycle = add_months(cycle, 1, 1)
    return cycle.strftime("%Y-%m"), clamp_day(cycle.year, cycle.month, bill["due_day"])


def generate_bill_tasks(conn, today: date) -> int:
    money = area_by_name(conn, C.MONEY_AREA)
    created = 0
    for b in conn.execute("SELECT * FROM bills WHERE active=1").fetchall():
        month, due = bill_cycle(b, today)
        if today < due - timedelta(days=b["remind_days"]):
            continue
        tid = create_task(
            conn, f"Pay {b['name']} (~${b['amount']:,.0f})", area_id=money["id"] if money else None,
            priority=1, status="next", due_date=due, source="bill", bill_id=b["id"], bill_month=month,
        )
        created += 1 if tid else 0
    conn.commit()
    return created


def seed_credit_score_task(conn) -> None:
    money = area_by_name(conn, C.MONEY_AREA)
    today = today_local()
    create_task(conn, "Log credit score", area_id=money["id"] if money else None, priority=2,
                status="next", due_date=add_months(today.replace(day=1), 1, 1), recur="monthly")


# ---- Notion import ----------------------------------------------------------
NOTION_COLS = {
    "title": ("name", "title", "task"),
    "notes": ("notes", "description"),
    "priority": ("priority", "tier"),
    "status": ("status",),
    "due": ("due", "date", "due date"),
    "area": ("area", "project", "category"),
}
DATE_FORMATS = ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%m/%d/%Y", "%Y/%m/%d")


def _parse_any_date(s: str) -> date | None:
    s = (s or "").split("→")[0].strip()
    if not s:
        return None
    for cand in (s, re.sub(r"\s+\d{1,2}:\d{2}.*$", "", s), s[:10]):
        for fmt in DATE_FORMATS:
            try:
                return datetime.strptime(cand, fmt).date()
            except ValueError:
                pass
    return None


def _parse_priority(s: str) -> int | None:
    s = (s or "").strip().lower()
    m = re.search(r"[1-4]", s)
    if m:
        return int(m.group())
    return {"urgent": 1, "high": 1, "medium": 2, "med": 2, "low": 3}.get(s)


def _nearest_status(s: str) -> str:
    s = (s or "").strip().lower()
    for needles, status in (
        (("done", "complete", "finished"), "done"),
        (("progress", "doing", "active"), "doing"),
        (("wait", "block", "hold"), "waiting"),
        (("next", "to do", "todo", "not started", "planned"), "next"),
    ):
        if any(n in s for n in needles):
            return status
    return "inbox"


def parse_area_map(spec: str) -> dict[str, str]:
    """"Car=Vehicles,Bike=Vehicles" -> {"car": "Vehicles", "bike": "Vehicles"}"""
    out = {}
    for pair in (spec or "").split(","):
        if "=" in pair:
            k, v = pair.split("=", 1)
            if k.strip() and v.strip():
                out[k.strip().lower()] = v.strip()
    return out


def import_notion_csv(conn, path: str, area_map: dict[str, str] | None = None) -> dict:
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        headers = reader.fieldnames or []
        lower = {h.strip().lower(): h for h in headers}
        mapping = {}
        for key, names in NOTION_COLS.items():
            for n in names:
                if n in lower:
                    mapping[key] = lower[n]
                    break
        if "title" not in mapping:
            raise ValueError("CSV has no Name/Title column")
        areas = conn.execute("SELECT id, name FROM areas").fetchall()
        summary = {"imported": 0, "skipped": 0, "unmatched_areas": 0,
                   "mapped": sorted(mapping), "ignored_columns": sorted(
                       h for h in headers if h not in mapping.values())}
        for row in reader:
            title = (row.get(mapping["title"]) or "").strip()
            if not title:
                summary["skipped"] += 1
                continue
            area_id = None
            if "area" in mapping and (row.get(mapping["area"]) or "").strip():
                raw = row[mapping["area"]].strip()
                raw = (area_map or {}).get(raw.lower(), raw)
                area_id = next((a["id"] for a in areas if a["name"].lower() == raw.lower()), None)
                if area_id is None:
                    area_id, _ = match_area([(a["id"], a["name"]) for a in areas], raw.replace(" ", ""))
                if area_id is None:
                    summary["unmatched_areas"] += 1
            status = _nearest_status(row.get(mapping.get("status", ""), ""))
            notes = (row.get(mapping.get("notes", ""), "") or "").strip()[:4000] or None
            create_task(
                conn, title, notes=notes, area_id=area_id,
                priority=_parse_priority(row.get(mapping.get("priority", ""), "")),
                status=status, due_date=_parse_any_date(row.get(mapping.get("due", ""), "")),
                source="notion",
            )
            if status == "done":
                conn.execute("UPDATE tasks SET completed_at=? WHERE id=last_insert_rowid()", (now_iso(),))
            summary["imported"] += 1
        conn.commit()
    return summary
