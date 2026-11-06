"""Auth guard, login/lockout, TOTP verify with replay protection, session versioning, headers/CSP."""
import hmac
import time
from datetime import timedelta

import pyotp
from flask import current_app, g, jsonify, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from . import constants as C
from .crypto import decrypt_str
from .db import get_db, get_setting, set_setting
from .services import now_iso, now_utc

GENERIC_LOGIN_ERROR = "Login failed."

BASE_CSP = {
    "default-src": ["'self'"],
    "script-src": ["'self'"],
    "style-src": ["'self'"],
    "img-src": ["'self'", "data:"],
    "connect-src": ["'self'"],
    "frame-src": [],
    "frame-ancestors": ["'none'"],
    "base-uri": ["'none'"],
    "form-action": ["'self'"],
    "object-src": ["'none'"],
}


# ---- Passwords --------------------------------------------------------------
def hash_password(pw: str) -> str:
    return generate_password_hash(pw, method="scrypt")


def _dummy_hash() -> str:
    # Lazily computed so a missing password still costs one scrypt verify (no timing oracle).
    if not hasattr(_dummy_hash, "h"):
        _dummy_hash.h = generate_password_hash("not-the-password", method="scrypt")
    return _dummy_hash.h


# ---- TOTP -------------------------------------------------------------------
def totp_secret(conn) -> str | None:
    enc = get_setting(conn, "totp_secret_enc")
    return decrypt_str(enc) if enc else None


def totp_matching_step(secret: str, code: str, at: float | None = None) -> int | None:
    """Return the time-step the code matches within valid_window=1, else None."""
    if not code or not code.isdigit() or len(code) != 6:
        return None
    totp = pyotp.TOTP(secret)
    at = time.time() if at is None else at
    current = int(at // totp.interval)
    for step in (current - 1, current, current + 1):
        if hmac.compare_digest(totp.generate_otp(step), code):
            return step
    return None


def consume_totp_step(conn, step: int) -> bool:
    """Atomically record `step` as used; False if it is <= the last used step (replay)."""
    cur = conn.execute(
        "UPDATE settings SET value=? WHERE key='totp_last_step' AND CAST(value AS INTEGER) < ?",
        (str(step), step),
    )
    conn.commit()
    return cur.rowcount == 1


# ---- Lockout ----------------------------------------------------------------
def is_locked_out(conn) -> bool:
    since = (now_utc() - timedelta(minutes=C.LOCKOUT_WINDOW_MINUTES)).isoformat(timespec="seconds")
    n = conn.execute("SELECT COUNT(*) FROM login_attempts WHERE ok=0 AND ts>=?", (since,)).fetchone()[0]
    return n >= C.LOCKOUT_MAX_FAILURES


def record_attempt(conn, ok: bool) -> None:
    conn.execute("INSERT INTO login_attempts(ts, ok) VALUES (?,?)", (now_iso(), 1 if ok else 0))
    cutoff = (now_utc() - timedelta(days=C.LOGIN_ATTEMPT_KEEP_DAYS)).isoformat(timespec="seconds")
    conn.execute("DELETE FROM login_attempts WHERE ts<?", (cutoff,))
    conn.commit()


def attempt_login(password: str, code: str) -> bool:
    """Full login check. Returns True and starts a session on success."""
    conn = get_db()
    if is_locked_out(conn):
        return False  # don't evaluate credentials at all
    pw_hash = get_setting(conn, "password_hash")
    pw_ok = check_password_hash(pw_hash or _dummy_hash(), password or "") and bool(pw_hash)
    secret = totp_secret(conn)
    step = totp_matching_step(secret, code) if secret else None
    ok = pw_ok and step is not None and consume_totp_step(conn, step)
    record_attempt(conn, ok)
    if ok:
        start_session(conn)
    return ok


# ---- Sessions ---------------------------------------------------------------
def session_version(conn) -> int:
    return int(get_setting(conn, "session_version", "1"))


def start_session(conn) -> None:
    now = int(time.time())
    session.clear()
    session["uid"] = 1
    session["v"] = session_version(conn)
    session["iat"] = now
    session["seen"] = now
    session.permanent = True


def bump_session_version(conn) -> None:
    set_setting(conn, "session_version", str(session_version(conn) + 1))
    conn.commit()


def session_is_valid() -> bool:
    cfg = current_app.config["CC"]
    if session.get("uid") != 1:
        return False
    now = time.time()
    iat, seen = session.get("iat", 0), session.get("seen", 0)
    if now - seen > cfg.SESSION_IDLE_HOURS * 3600:
        return False
    if now - iat > cfg.SESSION_MAX_DAYS * 86400:
        return False
    return session.get("v") == session_version(get_db())


def auth_guard():
    """Global default-deny guard. Registered as before_request for EVERY endpoint."""
    if request.endpoint in C.AUTH_ALLOWLIST:
        return None
    if session_is_valid():
        # Refresh `seen` at most once a minute so the cookie isn't re-issued on every request.
        now = int(time.time())
        if now - session.get("seen", 0) > 60:
            session["seen"] = now
        g.authenticated = True
        return None
    # Only wipe a session that holds (stale/invalid) login state. An anonymous session carries just the
    # login form's CSRF secret; clearing it on e.g. the browser's /favicon.ico request would rotate the
    # secret behind an already-rendered login form ("The CSRF tokens do not match").
    if "uid" in session:
        session.clear()
    if request.endpoint in C.JSON_AUTH_ENDPOINTS or request.is_json:
        return jsonify(error="unauthorized"), 401
    return redirect(url_for("auth.login"))


# ---- Headers ----------------------------------------------------------------
def build_csp(extra: dict | None = None) -> str:
    policy = {k: list(v) for k, v in BASE_CSP.items()}
    for k, vals in (extra or {}).items():
        policy.setdefault(k, []).extend(vals)
    return "; ".join(f"{k} {' '.join(v)}" for k, v in policy.items() if v)


def widen_csp(**directives) -> None:
    """Called by a single view (/finance/connect) to widen its own response CSP."""
    g.csp_extra = {k.replace("_", "-"): list(v) for k, v in directives.items()}


def security_headers(resp):
    resp.headers["Content-Security-Policy"] = build_csp(g.get("csp_extra"))
    resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    resp.headers["X-Frame-Options"] = "DENY"
    if request.endpoint != "static":
        resp.headers["Cache-Control"] = "no-store"
    return resp
