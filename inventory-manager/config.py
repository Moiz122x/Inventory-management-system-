import os
import secrets
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _local_secret_key():
    """Return a stable, non-public key for standalone local development."""
    key_path = BASE_DIR / "instance" / "secret.key"
    try:
        key_path.parent.mkdir(parents=True, exist_ok=True)
        if key_path.exists():
            key = key_path.read_text(encoding="utf-8").strip()
            if len(key) >= 32:
                return key
        key = secrets.token_hex(32)
        key_path.write_text(key, encoding="utf-8")
        try:
            key_path.chmod(0o600)
        except OSError:
            pass
        print(
            f"WARNING: SECRET_KEY was not set. Created a local key at {key_path}. "
            "Set SECRET_KEY in your environment for shared or deployed use.",
            file=sys.stderr,
        )
        return key
    except OSError:
        print(
            "WARNING: SECRET_KEY was not set and could not be saved. "
            "Using a temporary key; sessions will reset when the app restarts.",
            file=sys.stderr,
        )
        return secrets.token_hex(32)


class Config:
    configured_secret = os.environ.get("SECRET_KEY", "").strip()
    SECRET_KEY = configured_secret or _local_secret_key()

    configured_database = os.environ.get("DATABASE_PATH", "").strip()
    DATABASE = configured_database or str(BASE_DIR / "instance" / "inventory.db")

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    TEMPLATES_AUTO_RELOAD = True
    CSRF_ENABLED = True
    DEBUG = os.environ.get("FLASK_DEBUG") == "1"

    # Reserved for a future backend swap. The running app uses SQLite only.
    DATA_BACKEND = os.environ.get("DATA_BACKEND", "sqlite").strip().lower() or "sqlite"
    MONGO_URI = os.environ.get("MONGO_URI", "")
    MONGO_DB = os.environ.get("MONGO_DB", "inventory_manager")
