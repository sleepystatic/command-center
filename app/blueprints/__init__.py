"""Blueprints stay thin: parse input, call services, render. Shared form helpers live here."""
from datetime import date

from flask import abort, redirect, request, url_for


def safe_next(default_endpoint: str):
    """Redirect to a same-site path from the form's `next` field (Referer is disabled by policy)."""
    nxt = request.form.get("next", "")
    if nxt.startswith("/") and not nxt.startswith("//") and "\\" not in nxt:
        return redirect(nxt)
    return redirect(url_for(default_endpoint))


def f_float(name: str, default: float | None = None, *, required=False) -> float | None:
    raw = (request.form.get(name) or "").replace(",", "").replace("$", "").strip()
    if raw == "":
        if required:
            abort(400)
        return default
    try:
        v = float(raw)
    except ValueError:
        abort(400)
    if v != v or v in (float("inf"), float("-inf")):
        abort(400)
    return round(v, 2)


def f_int(name: str, default: int | None = None, *, lo: int | None = None, hi: int | None = None,
          required=False) -> int | None:
    raw = (request.form.get(name) or "").strip()
    if raw == "":
        if required:
            abort(400)
        return default
    try:
        v = int(raw)
    except ValueError:
        abort(400)
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        abort(400)
    return v


def f_str(name: str, max_len: int = 200, *, required=False) -> str:
    v = (request.form.get(name) or "").strip()[:max_len]
    if required and not v:
        abort(400)
    return v


def f_date(name: str, *, required=False) -> date | None:
    raw = (request.form.get(name) or "").strip()
    if not raw:
        if required:
            abort(400)
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        abort(400)


def f_choice(name: str, choices, default=None):
    v = request.form.get(name, default)
    if v not in choices:
        abort(400)
    return v
