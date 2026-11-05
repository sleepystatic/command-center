"""flask commands. Secret-handling commands are run by the OWNER in his own terminal."""
import getpass
import glob
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime

import click
from flask import current_app
from flask.cli import with_appcontext

from . import constants as C
from .db import connect, get_db, init_schema, log_job, seed_defaults, set_setting
from .services import now_iso


def _cfg():
    return current_app.config["CC"]


def register(app):
    for cmd in (init_db, set_password, setup_totp, gen_keys, sync, brief, backup, restore,
                gmail_auth, import_notion, doctor):
        cmd.callback = with_appcontext(cmd.callback)
        app.cli.add_command(cmd)


@click.command("init-db")
def init_db():
    """Create schema and seed non-personal defaults (areas, merchant rules)."""
    conn = get_db()
    init_schema(conn)
    seed_defaults(conn)
    click.echo("Database initialized.")


@click.command("gen-keys")
def gen_keys():
    """Print fresh keys (for rotation). First-time setup: `python3 -m app.keygen` (needs no config)."""
    from .keygen import new_keys
    for k, v in new_keys().items():
        click.echo(f"{k}={v}")


@click.command("set-password")
def set_password():
    """Prompt twice and store a scrypt hash. Bumps session_version (logs out everywhere)."""
    from .security import bump_session_version, hash_password
    pw = getpass.getpass("New password: ")
    if len(pw) < 12:
        sys.exit("Password must be at least 12 characters.")
    if getpass.getpass("Repeat: ") != pw:
        sys.exit("Passwords did not match.")
    conn = get_db()
    set_setting(conn, "password_hash", hash_password(pw))
    conn.commit()
    bump_session_version(conn)
    click.echo("Password set.")


@click.command("setup-totp")
def setup_totp():
    """Generate a TOTP secret, show QR in this terminal only, confirm one code, store encrypted."""
    import io

    import pyotp
    import qrcode

    from .crypto import encrypt_str
    from .security import bump_session_version, totp_matching_step

    secret = pyotp.random_base32()
    uri = pyotp.TOTP(secret).provisioning_uri(name="owner", issuer_name="Command Center")
    qr = qrcode.QRCode(border=1)
    qr.add_data(uri)
    buf = io.StringIO()
    qr.print_ascii(out=buf, invert=True)
    click.echo(buf.getvalue())
    click.echo(f"Or enter manually: {uri}")
    for _ in range(3):
        code = click.prompt("Enter the 6-digit code from your app", type=str).strip()
        if totp_matching_step(secret, code) is not None:
            conn = get_db()
            set_setting(conn, "totp_secret_enc", encrypt_str(secret).decode())
            set_setting(conn, "totp_last_step", "0")
            conn.commit()
            bump_session_version(conn)
            click.clear()
            click.echo("TOTP enabled. Screen cleared; scroll-back may still hold the QR — close this terminal.")
            return
        click.echo("Code did not match; check the phone clock and try again.")
    sys.exit("TOTP not saved.")


@click.command("sync")
def sync():
    """Bank sync (timer 06:00 and 18:00)."""
    from .services.banks import sync_all
    conn, started = get_db(), now_iso()
    try:
        ok, msg = sync_all(conn)
    except Exception as e:
        ok, msg = False, f"error={type(e).__name__}"
    log_job(conn, "sync", started, now_iso(), ok, msg)
    click.echo(msg)
    sys.exit(0 if ok else 1)


@click.command("brief")
def brief():
    """Build the Gmail brief (timer 06:30)."""
    from .services.gmail import run_brief
    conn, started = get_db(), now_iso()
    ok, msg = run_brief(conn)
    log_job(conn, "brief", started, now_iso(), ok, msg)
    click.echo(msg)
    sys.exit(0 if ok else 1)


@click.command("gmail-auth")
def gmail_auth():
    """OAuth on localhost:8765 (OWNER runs, with `ssh -L 8765:localhost:8765` from the laptop)."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    from .services.gmail import store_credentials
    path = _cfg().GOOGLE_CLIENT_SECRETS_PATH
    if not path or not os.path.exists(path):
        sys.exit("GOOGLE_CLIENT_SECRETS_PATH is not set or missing.")
    flow = InstalledAppFlow.from_client_secrets_file(path, scopes=[C.GMAIL_SCOPE])
    creds = flow.run_local_server(host="localhost", port=C.GMAIL_OAUTH_PORT, open_browser=False,
                                  access_type="offline", prompt="consent")
    if not creds.refresh_token:
        sys.exit("No refresh token returned; remove the app's access in your Google account and retry.")
    store_credentials(get_db(), creds.to_json())
    click.echo("Gmail authorized (read-only). Token stored encrypted.")


# ---- Backup / restore -------------------------------------------------------
def make_backup(db_path: str, backup_dir: str, usb_dir: str = "", stamp: str | None = None) -> str:
    from .crypto import encrypt_file
    os.makedirs(backup_dir, mode=0o700, exist_ok=True)
    stamp = stamp or datetime.now().strftime("%Y%m%d")
    out = os.path.join(backup_dir, f"cc-{stamp}.db.enc")
    with tempfile.TemporaryDirectory(dir=backup_dir) as td:
        snap = os.path.join(td, "snap.db")
        src = connect(db_path)
        dst = sqlite3.connect(snap)
        with dst:
            src.backup(dst)  # online, consistent snapshot
        dst.close()
        src.close()
        encrypt_file(snap, out)
    for old in sorted(glob.glob(os.path.join(backup_dir, "cc-*.db.enc")))[:-C.BACKUP_KEEP]:
        os.remove(old)
    if usb_dir and os.path.ismount(usb_dir):
        shutil.copy2(out, os.path.join(usb_dir, os.path.basename(out)))
        for old in sorted(glob.glob(os.path.join(usb_dir, "cc-*.db.enc")))[:-C.BACKUP_KEEP]:
            os.remove(old)
    return out


def restore_backup(enc_path: str, db_path: str) -> None:
    from .crypto import InvalidToken, decrypt_file
    tmp = db_path + ".restore-tmp"
    try:
        decrypt_file(enc_path, tmp)
    except InvalidToken:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise click.ClickException("Backup does not decrypt with this CC_ENCRYPTION_KEY. Nothing changed.")
    check = sqlite3.connect(tmp)
    try:
        if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise click.ClickException("Integrity check failed. Nothing changed.")
        if not check.execute("SELECT 1 FROM sqlite_master WHERE name='settings'").fetchone():
            raise click.ClickException("Not a Command Center database. Nothing changed.")
    finally:
        check.close()
    for suffix in ("-wal", "-shm"):
        if os.path.exists(db_path + suffix):
            os.remove(db_path + suffix)
    os.replace(tmp, db_path)
    os.chmod(db_path, 0o600)


@click.command("backup")
def backup():
    """Online backup -> Fernet-encrypt -> CC_BACKUP_DIR; keep 14; copy to USB if mounted."""
    cfg = _cfg()
    conn, started = get_db(), now_iso()
    if not cfg.BACKUP_DIR:
        sys.exit("CC_BACKUP_DIR not set.")
    try:
        out = make_backup(cfg.DB_PATH, cfg.BACKUP_DIR, cfg.BACKUP_USB_DIR)
        ok, msg = True, f"file={os.path.basename(out)}"
    except Exception as e:
        ok, msg = False, f"error={type(e).__name__}"
    log_job(conn, "backup", started, now_iso(), ok, msg)
    click.echo(msg)
    sys.exit(0 if ok else 1)


@click.command("restore")
@click.argument("file", type=click.Path(exists=True, dir_okay=False))
@click.option("--to", "target", default=None, help="Restore to this path instead of CC_DB_PATH (for drills).")
def restore(file, target):
    """Decrypt and restore a backup (OWNER runs; stop the service first)."""
    target = target or _cfg().DB_PATH
    click.confirm(f"Replace {target} with {os.path.basename(file)}?", abort=True)
    restore_backup(file, target)
    click.echo("Restored. Start the service again: sudo systemctl start commandcenter")


@click.command("import-notion")
@click.argument("csv_path", type=click.Path(exists=True, dir_okay=False))
@click.option("--area-map", default="", help='Rename Notion areas, e.g. "Car=Vehicles,Bike=Vehicles".')
def import_notion(csv_path, area_map):
    """One-time task import from a Notion CSV export."""
    from .services.tasks import import_notion_csv, parse_area_map
    s = import_notion_csv(get_db(), csv_path, parse_area_map(area_map))
    click.echo(f"Imported {s['imported']}, skipped {s['skipped']}, unmatched areas {s['unmatched_areas']}.")
    click.echo(f"Mapped: {', '.join(s['mapped'])}. Ignored columns: {', '.join(s['ignored_columns']) or 'none'}.")


# ---- Doctor -------------------------------------------------------------------
def _mode(path: str) -> str:
    return oct(os.stat(path).st_mode & 0o777)[2:]


def run_doctor(online: bool = False) -> list[tuple[str, str, str]]:
    """Return (status, check, detail) rows. Details never contain secrets, amounts, names or emails."""
    from datetime import datetime, timezone

    from .db import get_setting
    from .services.teller import _load_ed25519_public_key

    cfg = _cfg()
    rows: list[tuple[str, str, str]] = []

    def add(ok, name, detail="", warn=False):
        rows.append(("OK" if ok else ("WARN" if warn else "FAIL"), name, detail))

    add(True, "config", f"loaded; TELLER_ENV={cfg.TELLER_ENV}; tz={cfg.TIMEZONE}")

    # Database
    if os.path.exists(cfg.DB_PATH):
        add(_mode(cfg.DB_PATH) == "600", "db file mode", _mode(cfg.DB_PATH))
        add(os.stat(cfg.DB_PATH).st_uid == os.getuid(), "db owned by this user")
        conn = get_db()
        has_schema = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='settings'").fetchone())
        add(has_schema, "db schema", "" if has_schema else "run: sudo cc-flask init-db")
        if has_schema:
            add(bool(get_setting(conn, "password_hash")), "password set", "" if get_setting(conn, "password_hash")
                else "run: sudo cc-flask set-password")
            add(bool(get_setting(conn, "totp_secret_enc")), "totp set", "" if get_setting(conn, "totp_secret_enc")
                else "run: sudo cc-flask setup-totp")
            enr = conn.execute("SELECT status, COUNT(*) n FROM enrollments GROUP BY status").fetchall()
            add(not any(r["status"] == "reconnect" for r in enr), "bank connections",
                ", ".join(f"{r['status']}={r['n']}" for r in enr) or "none yet", warn=True)
            for job in ("sync", "brief", "backup"):
                r = conn.execute("SELECT ok, started_at, message FROM sync_log WHERE job=? ORDER BY id DESC LIMIT 1",
                                 (job,)).fetchone()
                if r:
                    add(bool(r["ok"]), f"last {job}", f"{r['started_at']} {r['message'][:80]}", warn=True)
                else:
                    add(False, f"last {job}", "never ran", warn=True)
    else:
        add(False, "db file", "missing; run: sudo cc-flask init-db")

    # Time (TOTP depends on it)
    if os.path.isdir("/run/systemd"):
        add(os.path.exists("/run/systemd/timesync/synchronized"), "clock synchronized",
            "" if os.path.exists("/run/systemd/timesync/synchronized") else "check: timedatectl", warn=True)

    # Bank provider
    add(True, "bank provider", cfg.BANK_PROVIDER)
    if cfg.BANK_PROVIDER == "plaid":
        keys = bool(cfg.PLAID_CLIENT_ID and cfg.PLAID_SECRET)
        add(keys, "plaid keys set", f"PLAID_ENV={cfg.PLAID_ENV}" if keys else "set PLAID_CLIENT_ID and PLAID_SECRET",
            warn=True)
        if keys and online:
            from .services.plaid import PlaidClient, PlaidError
            try:
                PlaidClient.from_config().link_token_create()
                add(True, "plaid keys accepted", f"{cfg.PLAID_ENV} API")
            except PlaidError as e:
                add(False, "plaid keys accepted", e.code)
    else:
        add(bool(cfg.TELLER_APP_ID), "teller app id", "" if cfg.TELLER_APP_ID else "set TELLER_APP_ID", warn=True)
        cert_ok = False
        if cfg.TELLER_CERT_PATH or cfg.TELLER_ENV != "sandbox":
            from cryptography import x509
            from cryptography.hazmat.primitives.serialization import load_pem_private_key
            for label, path in (("teller cert", cfg.TELLER_CERT_PATH), ("teller key", cfg.TELLER_KEY_PATH)):
                if path and os.path.exists(path):
                    readable = os.access(path, os.R_OK)
                    add(readable and _mode(path) == "600", f"{label} file", f"mode {_mode(path)}"
                        + ("" if readable else ", not readable by this user"))
                else:
                    add(False, f"{label} file", "missing")
            try:
                with open(cfg.TELLER_CERT_PATH, "rb") as f:
                    cert = x509.load_pem_x509_certificate(f.read())
                with open(cfg.TELLER_KEY_PATH, "rb") as f:
                    key = load_pem_private_key(f.read(), password=None)
                days = (cert.not_valid_after_utc - datetime.now(timezone.utc)).days
                add(days > 30, "teller cert expiry", f"{days} days left", warn=days > 0)
                same = cert.public_key().public_numbers() == key.public_key().public_numbers()
                add(same, "teller cert matches key")
                cert_ok = same
            except Exception as e:
                add(False, "teller cert/key parse", type(e).__name__)
        if cfg.TELLER_SIGNING_KEY:
            try:
                _load_ed25519_public_key(cfg.TELLER_SIGNING_KEY)
                add(True, "teller signing key", "parses")
            except Exception as e:
                add(False, "teller signing key", f"does not parse ({type(e).__name__})")
        else:
            add(False, "teller signing key", "not set (signature check off)", warn=True)
        if online:
            import requests
            try:
                r = requests.get(C.TELLER_API_BASE + "/accounts", timeout=20,
                                 cert=(cfg.TELLER_CERT_PATH, cfg.TELLER_KEY_PATH) if cert_ok else None)
                # With a valid cert and no token Teller answers 401; a missing/bad cert gives 400.
                add(r.status_code == 401 if cert_ok else r.status_code in (400, 401), "teller mTLS reachability",
                    f"HTTP {r.status_code}")
            except Exception as e:
                add(False, "teller mTLS reachability", type(e).__name__)

    # Gmail
    gpath = cfg.GOOGLE_CLIENT_SECRETS_PATH
    if gpath:
        ok = os.path.exists(gpath) and os.access(gpath, os.R_OK)
        add(ok and _mode(gpath) == "600", "google client file", f"mode {_mode(gpath)}" if os.path.exists(gpath)
            else "missing")
    else:
        add(False, "google client file", "GOOGLE_CLIENT_SECRETS_PATH not set", warn=True)
    if os.path.exists(cfg.DB_PATH):
        tok = bool(get_setting(get_db(), "gmail_token_enc"))
        add(tok, "gmail authorized", "" if tok else "run: sudo cc-flask gmail-auth", warn=True)
        if tok and online:
            from .services.gmail import GmailError, load_session
            try:
                load_session(get_db())
                add(True, "gmail token refresh")
            except GmailError as e:
                add(False, "gmail token refresh", str(e))

    # Backups
    if cfg.BACKUP_DIR:
        exists = os.path.isdir(cfg.BACKUP_DIR)
        files = sorted(glob.glob(os.path.join(cfg.BACKUP_DIR, "cc-*.db.enc"))) if exists else []
        add(exists and os.access(cfg.BACKUP_DIR, os.W_OK), "backup dir writable")
        add(bool(files), "backups present", f"{len(files)} file(s), newest {os.path.basename(files[-1])}"
            if files else "none yet", warn=True)
    else:
        add(False, "backup dir", "CC_BACKUP_DIR not set")
    if cfg.BACKUP_USB_DIR:
        add(os.path.ismount(cfg.BACKUP_USB_DIR), "usb backup mounted", warn=True)
    return rows


@click.command("doctor")
@click.option("--online", is_flag=True, help="Also test Teller mTLS and Gmail token refresh over the network.")
def doctor(online):
    """Check configuration. Output contains no secrets or personal data: safe to share."""
    rows = run_doctor(online)
    for status, name, detail in rows:
        click.echo(f"{status:<4} {name}" + (f" — {detail}" if detail else ""))
    fails = sum(1 for r in rows if r[0] == "FAIL")
    click.echo(f"\n{fails} problem(s), {sum(1 for r in rows if r[0] == 'WARN')} warning(s).")
    sys.exit(1 if fails else 0)
