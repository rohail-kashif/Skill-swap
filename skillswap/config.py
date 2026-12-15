"""Application configuration, driven by environment variables.

SQLite is the zero-setup default for local development. Point DATABASE_URL at
PostgreSQL for production, e.g.
    postgresql+psycopg2://user:password@host:5432/skillswap
"""
import os
import secrets


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        # Relative sqlite paths resolve inside Flask's instance/ folder.
        return "sqlite:///skillswap.db"
    # Heroku-style URLs use the legacy scheme that SQLAlchemy 2 rejects.
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


class Config:
    # Without SECRET_KEY a random key is generated per process: fine for one
    # dev server, but sessions reset on restart and break across workers.
    SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    SQLALCHEMY_DATABASE_URI = _database_url()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}

    # Demo mode seeds sample students and enables the "reset demo data" button.
    # It defaults to on only when no DATABASE_URL is set (local development).
    DEMO_MODE = (
        os.environ.get("DEMO_MODE", "0" if os.environ.get("DATABASE_URL") else "1")
        .lower() in ("1", "true", "yes", "on")
    )
    CSRF_ENABLED = True
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "0") == "1"


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_ENGINE_OPTIONS = {}
    DEMO_MODE = True
    CSRF_ENABLED = False
    SECRET_KEY = "test"
