"""Print fresh CC_SECRET_KEY / CC_ENCRYPTION_KEY values.

Runs WITHOUT loading the app (the app refuses to start until these keys exist):
    python3 -m app.keygen
"""
import secrets

from cryptography.fernet import Fernet


def new_keys() -> dict[str, str]:
    return {"CC_SECRET_KEY": secrets.token_urlsafe(48), "CC_ENCRYPTION_KEY": Fernet.generate_key().decode()}


if __name__ == "__main__":
    for k, v in new_keys().items():
        print(f"{k}={v}")
