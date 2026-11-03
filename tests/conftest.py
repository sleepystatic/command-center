"""Test fixtures. ALL data here is synthetic."""
import re
import secrets

import pyotp
import pytest
from cryptography.fernet import Fernet

from app import create_app
from app.config import load_config
from app.crypto import encrypt_str
from app.db import connect, init_schema, seed_defaults, set_setting
from app.security import hash_password

TEST_PASSWORD = "correct horse battery staple"
TEST_TOTP_SECRET = pyotp.random_base32()


def make_env(tmp_path, **extra):
    env = {
        "CC_SECRET_KEY": secrets.token_urlsafe(48),
        "CC_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "CC_DB_PATH": str(tmp_path / "test.db"),
        "CC_BACKUP_DIR": str(tmp_path / "backups"),
        "CC_TIMEZONE": "America/Los_Angeles",
        "TELLER_ENV": "sandbox",
        "TELLER_APP_ID": "app_synthetic",
        "CC_TESTING": "1",
    }
    env.update(extra)
    return env


@pytest.fixture
def app(tmp_path):
    cfg = load_config(make_env(tmp_path), load_dotenv_file=False)
    app = create_app(cfg)
    with app.app_context():
        conn = connect(cfg.DB_PATH)
        init_schema(conn)
        seed_defaults(conn)
        set_setting(conn, "password_hash", hash_password(TEST_PASSWORD))
        set_setting(conn, "totp_secret_enc", encrypt_str(TEST_TOTP_SECRET).decode())
        conn.commit()
        conn.close()
    yield app


@pytest.fixture
def db(app):
    conn = connect(app.config["CC"].DB_PATH)
    yield conn
    conn.close()


class Client:
    """Thin wrapper: https base URL (Secure cookie), CSRF token helper."""

    def __init__(self, app):
        self.app = app
        self.c = app.test_client()
        self._token = None

    def get(self, url, **kw):
        return self.c.get(url, base_url="https://localhost", **kw)

    def token(self):
        if not self._token:
            r = self.get("/login")
            html = (self.get("/") if r.status_code == 302 else r).get_data(as_text=True)
            self._token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        return self._token

    def post(self, url, data=None, csrf=True, **kw):
        data = dict(data or {})
        if csrf and "json" not in kw:
            data.setdefault("csrf_token", self.token())
        if "json" in kw and csrf:
            kw.setdefault("headers", {})["X-CSRFToken"] = self.token()
        return self.c.post(url, data=data if "json" not in kw else None, base_url="https://localhost", **kw)

    def login(self, password=TEST_PASSWORD, code=None, reset_step=True):
        if reset_step:
            with self.app.app_context():
                conn = connect(self.app.config["CC"].DB_PATH)
                set_setting(conn, "totp_last_step", "0")
                conn.commit()
                conn.close()
        code = code or pyotp.TOTP(TEST_TOTP_SECRET).now()
        r = self.post("/login", {"password": password, "code": code})
        self._token = None  # session was cleared; CSRF token changes
        return r


@pytest.fixture
def client(app):
    return Client(app)


@pytest.fixture
def auth_client(app):
    c = Client(app)
    r = c.login()
    assert r.status_code == 302, r.get_data(as_text=True)
    return c


# ---- Synthetic finance data ---------------------------------------------------
def add_account(conn, acct_id, role, type_="depository", ledger=0.0, available=0.0, **kw):
    conn.execute("INSERT OR IGNORE INTO enrollments(id, institution, access_token_enc) VALUES ('enr_test','Test Bank',?)",
                 (b"x",))
    cols = {"id": acct_id, "enrollment_id": "enr_test", "name": kw.pop("name", acct_id), "type": type_,
            "role": role, "ledger": ledger, "available": available, **kw}
    conn.execute(f"INSERT INTO accounts({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", tuple(cols.values()))
    conn.commit()


def add_txn(conn, txn_id, account_id, date, amount, category="Other", description="SYNTHETIC", status="posted",
            counterparty=None, source="auto"):
    conn.execute(
        """INSERT INTO transactions(id, account_id, date, description, counterparty, amount, category,
           category_source, status) VALUES (?,?,?,?,?,?,?,?,?)""",
        (txn_id, account_id, date, description, counterparty, amount, category, source, status),
    )
    conn.commit()
