import time

import pyotp
import pytest

from app import constants as C
from app.config import ConfigError, load_config
from app.security import BASE_CSP, build_csp, totp_matching_step

from .conftest import TEST_TOTP_SECRET, Client, make_env


def _fill_url(rule):
    url = rule.rule
    for arg in rule.arguments:
        conv = rule._converters[arg].__class__.__name__
        url = url.replace(f"<int:{arg}>", "1").replace(f"<{arg}>", "x1").replace(f"<path:{arg}>", "x1")
        assert "<" not in url or conv, url
    return url


def test_default_deny_every_endpoint(app):
    """Iterate EVERY url_map rule; unauthenticated requests must be redirected to login or get 401."""
    c = Client(app)
    checked = 0
    for rule in app.url_map.iter_rules():
        if rule.endpoint in C.AUTH_ALLOWLIST:
            continue
        url = _fill_url(rule)
        for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            if method == "GET":
                r = c.get(url)
            else:
                r = c.post(url)  # with a valid CSRF token, so the guard (not CSRF) is what blocks
            assert r.status_code in (302, 401), (rule.endpoint, method, r.status_code)
            if r.status_code == 302:
                assert r.headers["Location"].endswith("/login"), (rule.endpoint, r.headers["Location"])
            checked += 1
    assert checked > 30  # sanity: we really enumerated the app


def test_allowlist_is_exactly_login_and_static():
    assert C.AUTH_ALLOWLIST == {"auth.login", "static"}


def test_unknown_url_requires_auth(client):
    r = client.get("/definitely-not-a-route")
    assert r.status_code == 302


def test_connect_complete_returns_401_json(client):
    r = client.post("/finance/connect/complete", json={"accessToken": "x"})
    assert r.status_code == 401
    assert r.get_json() == {"error": "unauthorized"}


def test_login_success_and_guarded_route(auth_client):
    r = auth_client.get("/")
    assert r.status_code == 200
    assert "Today" in r.get_data(as_text=True)


def test_login_wrong_password(client):
    r = client.login(password="wrong")
    assert r.status_code == 401
    assert client.get("/").status_code == 302


def test_login_wrong_code(client):
    r = client.login(code="000000" if pyotp.TOTP(TEST_TOTP_SECRET).now() != "000000" else "111111")
    assert r.status_code == 401


def test_csrf_rejected(client):
    r = client.post("/login", {"password": "x", "code": "123456"}, csrf=False)
    assert r.status_code == 400


def test_csrf_rejected_when_authenticated(auth_client):
    r = auth_client.post("/tasks/add", {"text": "synthetic"}, csrf=False)
    assert r.status_code == 400


def test_get_never_changes_state(auth_client, db):
    before = db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
    for url in ("/tasks/add", "/logout", "/logout-all", "/finance/sync", "/brief/refresh"):
        assert auth_client.get(url).status_code == 405
    assert db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == before


def test_security_headers(client, auth_client):
    for c, url in ((client, "/login"), (auth_client, "/"), (auth_client, "/finance/")):
        h = c.get(url).headers
        assert h["Content-Security-Policy"] == build_csp()
        assert "unsafe-inline" not in h["Content-Security-Policy"]
        assert h["Strict-Transport-Security"] == "max-age=31536000"
        assert h["X-Content-Type-Options"] == "nosniff"
        assert h["Referrer-Policy"] == "no-referrer"
        assert h["Permissions-Policy"] == "camera=(), microphone=(), geolocation=()"
        assert h["Cache-Control"] == "no-store"


def test_csp_base_matches_spec():
    assert build_csp() == (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
    )
    assert BASE_CSP["frame-src"] == []


@pytest.fixture
def plaid_ready(app, monkeypatch):
    """Plaid configured with fake keys; link-token creation stubbed (no network)."""
    from app.services import plaid
    cfg = app.config["CC"]
    app.config["CC"] = cfg.__class__(**{**cfg.__dict__, "PLAID_CLIENT_ID": "cid_synth", "PLAID_SECRET": "sec_synth"})
    monkeypatch.setattr(plaid.PlaidClient, "link_token_create", lambda self, access_token=None: "link-sandbox-synth")
    return app


def _directives(csp):
    return {d.split()[0]: d.split()[1:] for d in csp.split("; ")}


def test_csp_widened_only_on_connect(auth_client, plaid_ready):
    import re
    r = auth_client.get("/finance/connect")
    d = _directives(r.headers["Content-Security-Policy"])
    html = r.get_data(as_text=True)
    nonce = re.search(r'<script nonce="([^"]+)" src="https://cdn.plaid.com/link/v2/stable/link-initialize.js"', html).group(1)
    assert f"'nonce-{nonce}'" in d["script-src"] and "https://cdn.plaid.com/link/v2/stable/link-initialize.js" in d["script-src"]
    assert "'unsafe-inline'" not in d["script-src"] and "'unsafe-inline'" not in d["style-src"]
    assert "'unsafe-inline'" not in d["style-src-elem"]
    assert d["style-src-attr"] == ["'unsafe-inline'"]  # the single, page-scoped exception (style attributes only)
    assert "https://cdn.plaid.com/" in d["frame-src"] and "https://sandbox.plaid.com/" in d["connect-src"]
    assert d["frame-ancestors"] == ["'none'"] and d["object-src"] == ["'none'"]
    # a fresh nonce per response
    assert nonce not in auth_client.get("/finance/connect").headers["Content-Security-Policy"]
    for url in ("/", "/finance/", "/finance/transactions", "/settings/", "/tasks/", "/brief/"):
        csp = auth_client.get(url).headers["Content-Security-Policy"]
        assert "plaid" not in csp and "teller" not in csp and "unsafe-inline" not in csp


def test_no_third_party_script_except_connect(auth_client, plaid_ready):
    for url in ("/", "/tasks/", "/finance/", "/finance/credit", "/brief/", "/settings/"):
        html = auth_client.get(url).get_data(as_text=True)
        assert "plaid.com" not in html and "teller.io" not in html
        assert "<script>" not in html  # no inline scripts
    assert "cdn.plaid.com" in auth_client.get("/finance/connect").get_data(as_text=True)


def test_connect_without_keys_loads_no_script(auth_client):
    r = auth_client.get("/finance/connect")
    assert "not configured" in r.get_data(as_text=True) and "cdn.plaid.com/link" not in r.get_data(as_text=True)


def test_teller_csp_when_teller_selected(auth_client, app):
    cfg = app.config["CC"]
    app.config["CC"] = cfg.__class__(**{**cfg.__dict__, "BANK_PROVIDER": "teller"})
    connect = auth_client.get("/finance/connect").headers["Content-Security-Policy"]
    assert "teller.io" in connect and "unsafe-inline" not in connect and "plaid" not in connect


def test_cookie_flags(client):
    r = client.login()
    cookie = next(v for k, v in r.headers.items() if k == "Set-Cookie" and v.startswith("__Host-cc="))
    low = cookie.lower()
    assert "secure" in low and "httponly" in low and "samesite=strict" in low and "path=/" in low
    assert "domain=" not in low


def test_lockout_after_5_failures(client):
    for _ in range(5):
        assert client.login(password="wrong").status_code == 401
    # Correct credentials are now refused without evaluation.
    r = client.login()
    assert r.status_code == 401
    assert client.get("/").status_code == 302


def test_lockout_window_expires(client, db):
    for _ in range(5):
        client.login(password="wrong")
    db.execute("UPDATE login_attempts SET ts='2000-01-01T00:00:00+00:00'")
    db.commit()
    assert client.login().status_code == 302


def test_totp_replay_rejected(app):
    c1, c2 = Client(app), Client(app)
    code = pyotp.TOTP(TEST_TOTP_SECRET).now()
    assert c1.login(code=code).status_code == 302
    # Same code again (same time-step) must be refused, even with the right password.
    assert c2.login(code=code, reset_step=False).status_code == 401


def test_totp_window():
    t = pyotp.TOTP(TEST_TOTP_SECRET)
    now = time.time()
    prev = t.at(now - 30)
    assert totp_matching_step(TEST_TOTP_SECRET, prev, now) is not None
    old = t.at(now - 120)
    if old not in (t.at(now - 30), t.at(now), t.at(now + 30)):  # skip the 1-in-a-million collision
        assert totp_matching_step(TEST_TOTP_SECRET, old, now) is None
    assert totp_matching_step(TEST_TOTP_SECRET, "abc", now) is None


def test_logout(auth_client):
    assert auth_client.post("/logout").status_code == 302
    assert auth_client.get("/").status_code == 302


def test_logout_everywhere_invalidates_other_sessions(app):
    a, b = Client(app), Client(app)
    assert a.login().status_code == 302
    assert b.login().status_code == 302
    assert a.get("/").status_code == 200 and b.get("/").status_code == 200
    assert a.post("/logout-all").status_code == 302
    assert b.get("/").status_code == 302
    assert a.get("/").status_code == 302


def test_idle_timeout(auth_client):
    with auth_client.c.session_transaction() as s:
        s["seen"] = int(time.time()) - 13 * 3600
    assert auth_client.get("/").status_code == 302


def test_max_age(auth_client):
    with auth_client.c.session_transaction() as s:
        s["iat"] = int(time.time()) - 8 * 86400
    assert auth_client.get("/").status_code == 302


def test_forged_session_without_version_rejected(client):
    with client.c.session_transaction() as s:
        s["uid"] = 1
        s["iat"] = s["seen"] = int(time.time())
    assert client.get("/").status_code == 302


def test_no_signup_route(app):
    rules = {r.rule for r in app.url_map.iter_rules()}
    assert not any("signup" in r or "register" in r for r in rules)


def test_open_redirect_blocked(auth_client):
    r = auth_client.post("/tasks/add", {"text": "synthetic", "next": "//evil.example"})
    assert r.headers["Location"].endswith("/tasks/")


def test_config_fails_fast(tmp_path):
    env = make_env(tmp_path)
    del env["CC_ENCRYPTION_KEY"]
    with pytest.raises(ConfigError, match="CC_ENCRYPTION_KEY"):
        load_config(env, load_dotenv_file=False)
    env = make_env(tmp_path, CC_ENCRYPTION_KEY="not-a-key")
    with pytest.raises(ConfigError):
        load_config(env, load_dotenv_file=False)
    env = make_env(tmp_path, TELLER_ENV="development", BANK_PROVIDER="teller")
    with pytest.raises(ConfigError, match="TELLER_CERT_PATH"):
        load_config(env, load_dotenv_file=False)
    with pytest.raises(ConfigError, match="BANK_PROVIDER"):
        load_config(make_env(tmp_path, BANK_PROVIDER="mint"), load_dotenv_file=False)
    with pytest.raises(ConfigError, match="PLAID_ENV"):
        load_config(make_env(tmp_path, PLAID_ENV="development"), load_dotenv_file=False)
    with pytest.raises(ConfigError, match="PLAID_SECRET"):
        load_config(make_env(tmp_path, PLAID_CLIENT_ID="cid"), load_dotenv_file=False)
    assert load_config(make_env(tmp_path), load_dotenv_file=False).BANK_PROVIDER == "plaid"


def test_secrets_encrypted_at_rest(db):
    row = db.execute("SELECT value FROM settings WHERE key='totp_secret_enc'").fetchone()
    assert TEST_TOTP_SECRET not in row["value"]
    assert not db.execute("SELECT 1 FROM settings WHERE key LIKE '%secret' OR key LIKE '%token'").fetchone()


def test_unhandled_errors_log_class_only(tmp_path, caplog):
    from app import create_app
    cfg = load_config(make_env(tmp_path, CC_TESTING="0"), load_dotenv_file=False)
    a = create_app(cfg)
    a.config["PROPAGATE_EXCEPTIONS"] = False
    with caplog.at_level("ERROR"):
        with a.test_request_context("/"):
            try:
                raise ValueError("SYNTH merchant 123.45")
            except ValueError:
                import sys
                a.log_exception(sys.exc_info())
    assert "ValueError" in caplog.text and "SYNTH" not in caplog.text and "123.45" not in caplog.text


def test_favicon_request_does_not_break_login_csrf(client):
    """Real browsers fetch /favicon.ico (and follow its redirect to /login) while the login page is
    open. That must not rotate the CSRF secret behind the already-rendered form."""
    import re
    html = client.get("/login").get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    client.c.get("/favicon.ico", base_url="https://localhost", follow_redirects=True)
    import pyotp
    from .conftest import TEST_PASSWORD, TEST_TOTP_SECRET
    r = client.post("/login", {"password": TEST_PASSWORD, "code": pyotp.TOTP(TEST_TOTP_SECRET).now(),
                               "csrf_token": token}, csrf=False)
    assert r.status_code == 302, r.get_data(as_text=True)[:200]


def test_invalid_authenticated_session_is_still_cleared(auth_client):
    with auth_client.c.session_transaction() as s:
        s["v"] = 999  # stale session version
    assert auth_client.get("/").status_code == 302
    with auth_client.c.session_transaction() as s:
        assert "uid" not in s
