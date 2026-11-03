"""Business logic. Small shared time helpers live here."""
from datetime import date, datetime, timezone

from flask import current_app


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return now_utc().isoformat(timespec="seconds")


def today_local() -> date:
    return datetime.now(current_app.config["CC"].tz).date()
