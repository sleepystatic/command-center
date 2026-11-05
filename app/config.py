"""Configuration. The ONLY module that reads the environment.

Loads env once, validates required keys, and fails fast with a clear message that names
the missing/invalid key (never its value).
"""
import os
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class ConfigError(RuntimeError):
    pass


def _bool(v: str | None, default: bool = False) -> bool:
    if v is None or v == "":
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


def _num(env, key, default, cast):
    raw = env.get(key, "")
    if raw == "":
        return default
    try:
        val = cast(raw)
    except ValueError:
        raise ConfigError(f"{key} must be a number")
    if val <= 0:
        raise ConfigError(f"{key} must be > 0")
    return val


@dataclass(frozen=True)
class Config:
    SECRET_KEY: str
    ENCRYPTION_KEY: str
    DB_PATH: str
    BACKUP_DIR: str = ""
    BACKUP_USB_DIR: str = ""
    TIMEZONE: str = "America/Los_Angeles"
    SESSION_IDLE_HOURS: float = 12
    SESSION_MAX_DAYS: float = 7
    BANK_PROVIDER: str = "plaid"
    PLAID_CLIENT_ID: str = ""
    PLAID_SECRET: str = ""
    PLAID_ENV: str = "sandbox"
    TELLER_APP_ID: str = ""
    TELLER_ENV: str = "sandbox"
    TELLER_CERT_PATH: str = ""
    TELLER_KEY_PATH: str = ""
    TELLER_INVERT_CREDIT_SIGN: bool = False
    TELLER_INVERT_DEPOSITORY_SIGN: bool = False
    TELLER_SIGNING_KEY: str = ""
    GOOGLE_CLIENT_SECRETS_PATH: str = ""
    GMAIL_CLAUDE_BRIEF_QUERY: str = ""
    TESTING: bool = False
    extra: dict = field(default_factory=dict)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.TIMEZONE)


def load_config(env: dict | None = None, *, load_dotenv_file: bool = True) -> Config:
    """Build Config from `env` (defaults to os.environ, after loading a local .env in dev)."""
    if env is None:
        if load_dotenv_file:
            # Dev convenience only; on the Pi systemd supplies EnvironmentFile and no .env exists.
            from dotenv import load_dotenv
            load_dotenv(override=False)
        env = dict(os.environ)

    missing = [k for k in ("CC_SECRET_KEY", "CC_ENCRYPTION_KEY", "CC_DB_PATH") if not env.get(k)]
    if missing:
        raise ConfigError(
            "Missing required config: " + ", ".join(missing)
            + ". Run `flask gen-keys` and fill the env file (see .env.example)."
        )
    if len(env["CC_SECRET_KEY"]) < 32:
        raise ConfigError("CC_SECRET_KEY must be at least 32 characters")
    try:
        from cryptography.fernet import Fernet
        Fernet(env["CC_ENCRYPTION_KEY"].encode())
    except Exception:
        raise ConfigError("CC_ENCRYPTION_KEY is not a valid Fernet key (use `flask gen-keys`)")

    tzname = env.get("CC_TIMEZONE") or "America/Los_Angeles"
    try:
        ZoneInfo(tzname)
    except (ZoneInfoNotFoundError, ValueError):
        raise ConfigError("CC_TIMEZONE is not a valid IANA zone")

    provider = (env.get("BANK_PROVIDER") or "plaid").strip().lower()
    if provider not in ("plaid", "teller"):
        raise ConfigError("BANK_PROVIDER must be plaid or teller")
    plaid_env = (env.get("PLAID_ENV") or "sandbox").strip().lower()
    if plaid_env not in ("sandbox", "production"):
        raise ConfigError("PLAID_ENV must be sandbox or production (the Trial plan uses production)")
    if bool(env.get("PLAID_CLIENT_ID")) != bool(env.get("PLAID_SECRET")):
        raise ConfigError("Set both PLAID_CLIENT_ID and PLAID_SECRET (or neither)")

    teller_env = env.get("TELLER_ENV") or "sandbox"
    if teller_env not in {"sandbox", "development", "production"}:
        raise ConfigError("TELLER_ENV must be sandbox, development or production")
    if provider == "teller" and teller_env != "sandbox" and env.get("TELLER_APP_ID") and not (
        env.get("TELLER_CERT_PATH") and env.get("TELLER_KEY_PATH")
    ):
        raise ConfigError("TELLER_CERT_PATH and TELLER_KEY_PATH are required outside sandbox")

    return Config(
        SECRET_KEY=env["CC_SECRET_KEY"],
        ENCRYPTION_KEY=env["CC_ENCRYPTION_KEY"],
        DB_PATH=env["CC_DB_PATH"],
        BACKUP_DIR=env.get("CC_BACKUP_DIR", ""),
        BACKUP_USB_DIR=env.get("CC_BACKUP_USB_DIR", ""),
        TIMEZONE=tzname,
        SESSION_IDLE_HOURS=_num(env, "CC_SESSION_IDLE_HOURS", 12, float),
        SESSION_MAX_DAYS=_num(env, "CC_SESSION_MAX_DAYS", 7, float),
        BANK_PROVIDER=provider,
        PLAID_CLIENT_ID=env.get("PLAID_CLIENT_ID", ""),
        PLAID_SECRET=env.get("PLAID_SECRET", ""),
        PLAID_ENV=plaid_env,
        TELLER_APP_ID=env.get("TELLER_APP_ID", ""),
        TELLER_ENV=teller_env,
        TELLER_CERT_PATH=env.get("TELLER_CERT_PATH", ""),
        TELLER_KEY_PATH=env.get("TELLER_KEY_PATH", ""),
        TELLER_INVERT_CREDIT_SIGN=_bool(env.get("TELLER_INVERT_CREDIT_SIGN"), False),
        TELLER_INVERT_DEPOSITORY_SIGN=_bool(env.get("TELLER_INVERT_DEPOSITORY_SIGN"), False),
        TELLER_SIGNING_KEY=env.get("TELLER_SIGNING_KEY", ""),
        GOOGLE_CLIENT_SECRETS_PATH=env.get("GOOGLE_CLIENT_SECRETS_PATH", ""),
        GMAIL_CLAUDE_BRIEF_QUERY=env.get("GMAIL_CLAUDE_BRIEF_QUERY", ""),
        TESTING=_bool(env.get("CC_TESTING"), False),
    )
