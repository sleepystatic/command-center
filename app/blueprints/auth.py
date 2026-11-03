from flask import Blueprint, redirect, render_template, request, session, url_for

from ..db import get_db
from ..security import GENERIC_LOGIN_ERROR, attempt_login, bump_session_version, session_is_valid

bp = Blueprint("auth", __name__)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        if session_is_valid():
            return redirect(url_for("dashboard.index"))
        return render_template("login.html")
    if attempt_login(request.form.get("password", ""), request.form.get("code", "").strip()):
        return redirect(url_for("dashboard.index"))
    return render_template("login.html", error=GENERIC_LOGIN_ERROR), 401


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@bp.post("/logout-all")
def logout_all():
    bump_session_version(get_db())
    session.clear()
    return redirect(url_for("auth.login"))
