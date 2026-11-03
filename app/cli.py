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
                gmail_auth, import_notion):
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
    """Print fresh CC_SECRET_KEY and CC_ENCRYPTION_KEY values (OWNER runs; paste into env file)."""
    import secrets
    from cryptography.fernet import Fernet
    click.echo(f"CC_SECRET_KEY={secrets.token_urlsafe(48)}")
    click.echo(f"CC_ENCRYPTION_KEY={Fernet.generate_key().decode()}")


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
    from .services.teller import sync_all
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
