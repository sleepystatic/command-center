import os
import stat

import click
import pytest
from cryptography.fernet import Fernet

from app.cli import make_backup, restore_backup
from app.db import connect


def test_init_db_idempotent(app):
    runner = app.test_cli_runner()
    for _ in range(2):
        r = runner.invoke(args=["init-db"])
        assert r.exit_code == 0, r.output
    conn = connect(app.config["CC"].DB_PATH)
    assert conn.execute("SELECT COUNT(*) FROM areas").fetchone()[0] == 8
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE title='Log credit score'").fetchone()[0] == 1
    # No personal figures seeded
    assert conn.execute("SELECT value FROM settings WHERE key='payroll_match'").fetchone()[0] == ""
    assert conn.execute("SELECT COUNT(*) FROM bills").fetchone()[0] == 0


def test_db_file_mode_600(app):
    mode = stat.S_IMODE(os.stat(app.config["CC"].DB_PATH).st_mode)
    assert mode == 0o600


def test_gen_keys_valid(app):
    out = app.test_cli_runner().invoke(args=["gen-keys"]).output
    keys = dict(line.split("=", 1) for line in out.strip().splitlines())
    assert len(keys["CC_SECRET_KEY"]) >= 32
    Fernet(keys["CC_ENCRYPTION_KEY"].encode())


def test_backup_restore_round_trip(app, tmp_path):
    cfg = app.config["CC"]
    conn = connect(cfg.DB_PATH)
    conn.execute("INSERT INTO tasks(title, status, created_at) VALUES ('synthetic backup marker','inbox','x')")
    conn.commit()
    with app.app_context():
        out = make_backup(cfg.DB_PATH, cfg.BACKUP_DIR, stamp="20261103")
        assert stat.S_IMODE(os.stat(out).st_mode) == 0o600
        with open(out, "rb") as f:
            assert b"synthetic backup marker" not in f.read()  # encrypted
        target = str(tmp_path / "restored.db")
        restore_backup(out, target)
    r = connect(target)
    assert r.execute("SELECT 1 FROM tasks WHERE title='synthetic backup marker'").fetchone()
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o600


def test_backup_retention(app):
    cfg = app.config["CC"]
    with app.app_context():
        for d in range(1, 18):
            make_backup(cfg.DB_PATH, cfg.BACKUP_DIR, stamp=f"202611{d:02d}")
    files = sorted(os.listdir(cfg.BACKUP_DIR))
    assert len(files) == 14 and files[0] == "cc-20261104.db.enc"


def test_restore_wrong_key_changes_nothing(app, tmp_path):
    cfg = app.config["CC"]
    with app.app_context():
        out = make_backup(cfg.DB_PATH, cfg.BACKUP_DIR, stamp="20261103")
    other_key = Fernet.generate_key().decode()
    target = tmp_path / "keep.db"
    target.write_bytes(b"original")
    with app.app_context():
        app.config["CC"] = cfg.__class__(**{**cfg.__dict__, "ENCRYPTION_KEY": other_key})
        with pytest.raises(click.ClickException):
            restore_backup(out, str(target))
        app.config["CC"] = cfg
    assert target.read_bytes() == b"original"
    assert not os.path.exists(str(target) + ".restore-tmp")


def test_restore_requires_confirmation(app, tmp_path):
    cfg = app.config["CC"]
    with app.app_context():
        out = make_backup(cfg.DB_PATH, cfg.BACKUP_DIR, stamp="20261103")
    target = tmp_path / "t.db"
    r = app.test_cli_runner().invoke(args=["restore", out, "--to", str(target)], input="n\n")
    assert r.exit_code != 0 and not target.exists()


def test_doctor_reports_without_secrets(app):
    from app.db import get_setting
    r = app.test_cli_runner().invoke(args=["doctor"])
    out = r.output
    assert "OK   config" in out and "password set" in out and "totp set" in out
    assert "bank provider — plaid" in out and "plaid keys set" in out and "teller" not in out
    cfg = app.config["CC"]
    conn = connect(cfg.DB_PATH)
    for secret in (cfg.SECRET_KEY, cfg.ENCRYPTION_KEY, get_setting(conn, "password_hash"),
                   get_setting(conn, "totp_secret_enc")):
        assert secret not in out


def test_doctor_flags_missing_cert(tmp_path):
    from app import create_app
    from app.config import load_config
    from tests.conftest import make_env
    env = make_env(tmp_path, TELLER_ENV="development", TELLER_CERT_PATH=str(tmp_path / "nope.pem"),
                   TELLER_KEY_PATH=str(tmp_path / "nope.key"), BANK_PROVIDER="teller")
    a = create_app(load_config(env, load_dotenv_file=False))
    a.test_cli_runner().invoke(args=["init-db"])
    r = a.test_cli_runner().invoke(args=["doctor"])
    assert r.exit_code == 1 and "FAIL teller cert file — missing" in r.output


def test_doctor_validates_real_cert_pair(tmp_path):
    """Synthetic self-signed cert + key: mode, expiry and key match are checked."""
    import datetime as dt
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    from app import create_app
    from app.config import load_config
    from tests.conftest import make_env
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + dt.timedelta(days=365))
            .sign(key, hashes.SHA256()))
    cp, kp = tmp_path / "c.pem", tmp_path / "k.pem"
    cp.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    kp.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                     serialization.NoEncryption()))
    os.chmod(cp, 0o600)
    os.chmod(kp, 0o600)
    a = create_app(load_config(make_env(tmp_path, TELLER_ENV="development", TELLER_CERT_PATH=str(cp),
                                        TELLER_KEY_PATH=str(kp), BANK_PROVIDER="teller"), load_dotenv_file=False))
    a.test_cli_runner().invoke(args=["init-db"])
    out = a.test_cli_runner().invoke(args=["doctor"]).output
    assert "OK   teller cert matches key" in out and "OK   teller cert expiry" in out
    assert "-----BEGIN" not in out


def test_keygen_runs_without_config(tmp_path):
    """First-time key generation must work before any env/config exists."""
    import subprocess
    import sys
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CC_", "TELLER_"))}
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = subprocess.run([sys.executable, "-m", "app.keygen"], cwd=root, env=env, capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 0, r.stderr
    keys = dict(line.split("=", 1) for line in r.stdout.strip().splitlines())
    assert len(keys["CC_SECRET_KEY"]) >= 32
    Fernet(keys["CC_ENCRYPTION_KEY"].encode())


def test_doctor_plaid_online(tmp_path, monkeypatch):
    from app import create_app
    from app.config import load_config
    from app.services import plaid
    from tests.conftest import make_env
    a = create_app(load_config(make_env(tmp_path, PLAID_CLIENT_ID="cid_synth", PLAID_SECRET="sec_synth_value"),
                               load_dotenv_file=False))
    a.test_cli_runner().invoke(args=["init-db"])
    monkeypatch.setattr(plaid.PlaidClient, "link_token_create", lambda self, access_token=None: "link-sandbox-x")
    out = a.test_cli_runner().invoke(args=["doctor", "--online"]).output
    assert "OK   plaid keys set — PLAID_ENV=sandbox" in out and "OK   plaid keys accepted" in out
    assert "sec_synth_value" not in out and "cid_synth" not in out

    def bad(self, access_token=None):
        raise plaid.PlaidError("INVALID_API_KEYS")
    monkeypatch.setattr(plaid.PlaidClient, "link_token_create", bad)
    out = a.test_cli_runner().invoke(args=["doctor", "--online"]).output
    assert "FAIL plaid keys accepted — INVALID_API_KEYS" in out
