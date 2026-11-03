"""App factory: config, db, CSRF, security headers, auth guard, blueprints, CLI."""
import logging
from datetime import timedelta

from flask import Flask, request
from flask_wtf.csrf import CSRFProtect

from . import constants as C
from .config import Config, load_config

csrf = CSRFProtect()


class CommandCenter(Flask):
    def log_exception(self, exc_info):
        # Never log tracebacks/messages: they can carry amounts, merchants or email text.
        self.logger.error("unhandled %s endpoint=%s", exc_info[0].__name__, request.endpoint)


def create_app(config: Config | None = None) -> Flask:
    cfg = config or load_config()
    app = CommandCenter(__name__)
    app.config.update(
        CC=cfg,
        SECRET_KEY=cfg.SECRET_KEY,
        TESTING=cfg.TESTING,
        SESSION_COOKIE_NAME=C.SESSION_COOKIE_NAME,
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_PATH="/",
        SESSION_COOKIE_DOMAIN=None,  # required for the __Host- prefix
        PERMANENT_SESSION_LIFETIME=timedelta(days=cfg.SESSION_MAX_DAYS),
        SESSION_REFRESH_EACH_REQUEST=False,
        WTF_CSRF_TIME_LIMIT=None,  # token is bound to the session, which already expires
        # App sits behind Tailscale Serve (TLS terminated there); Referrer-Policy is no-referrer,
        # so the HTTPS Referer check can't work. Token + SameSite=Strict cover CSRF.
        WTF_CSRF_SSL_STRICT=False,
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,
        TEMPLATES_AUTO_RELOAD=False,
    )
    # Logs: job/route names, counts and error codes only (see CLAUDE.md rule 4).
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    from .db import close_db
    app.teardown_appcontext(close_db)

    # Order matters: the default-deny guard runs BEFORE CSRF, so unauthenticated requests are
    # always stopped by the guard (redirect/401) and never reach any other request handling.
    from .security import auth_guard, security_headers
    app.before_request(auth_guard)
    csrf.init_app(app)
    app.after_request(security_headers)

    from .blueprints import auth, brief, dashboard, finance, settings, tasks
    for bp in (auth.bp, dashboard.bp, finance.bp, tasks.bp, brief.bp, settings.bp):
        app.register_blueprint(bp)

    from . import cli
    cli.register(app)

    _register_filters(app)
    return app


def _register_filters(app: Flask) -> None:
    @app.template_filter("money")
    def money(v):
        if v is None:
            return "—"
        sign = "-" if v < 0 else ""
        return f"{sign}${abs(v):,.2f}"

    @app.template_filter("pct")
    def pct(v):
        return "—" if v is None else f"{v * 100:.0f}%"

    app.jinja_env.globals["C"] = C  # global so imported macros can see it
