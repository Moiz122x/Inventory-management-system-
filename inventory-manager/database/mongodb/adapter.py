"""Optional MongoDB adapter scaffold.

This module is intentionally inert. The Flask application keeps running on
SQLite until ``database/__init__.py`` is changed to delegate to an adapter like
this one. No PyMongo import happens at application startup.
"""

import json
from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parent / "config.json"


class MongoNotConfiguredError(RuntimeError):
    """Raised when someone tries to use the placeholder Mongo backend."""


def load_config(path=CONFIG_PATH):
    """Read a local Mongo config file without requiring PyMongo."""
    config_path = Path(path)
    if not config_path.exists():
        return {}
    return json.loads(config_path.read_text(encoding="utf-8"))


def get_client(uri=None):
    raise MongoNotConfiguredError(
        "MongoDB is not wired up yet. Keep DATA_BACKEND=sqlite; "
        "install requirements-mongo.txt and implement this adapter when ready."
    )
