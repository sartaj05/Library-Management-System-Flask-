"""Application configuration loaded from environment variables."""

import os
from secrets import token_hex

from .database import DEFAULT_DATABASE


class BaseConfig:
    """Settings shared by every environment."""

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    PERMANENT_SESSION_LIFETIME = 8 * 60 * 60
    MAX_CONTENT_LENGTH = 2 * 1024 * 1024
    MEMBER_RETENTION_DAYS = int(os.environ.get("LIBRARY_MEMBER_RETENTION_DAYS", "1095"))
    DEFAULT_LOCALE = os.environ.get("LIBRARY_LOCALE", "en")
    DEFAULT_TIMEZONE = os.environ.get("LIBRARY_TIMEZONE", "UTC")
    DOCUMENT_DIRECTORY = os.environ.get("LIBRARY_DOCUMENT_DIRECTORY", "")
    API_RATE_LIMIT = int(os.environ.get("LIBRARY_API_RATE_LIMIT", "120"))
    API_RATE_WINDOW_SECONDS = int(os.environ.get("LIBRARY_API_RATE_WINDOW_SECONDS", "60"))
    REDIS_URL = os.environ.get("LIBRARY_REDIS_URL", "")
    WEBAUTHN_RP_ID = os.environ.get("LIBRARY_WEBAUTHN_RP_ID", "localhost")
    WEBAUTHN_ORIGIN = os.environ.get("LIBRARY_WEBAUTHN_ORIGIN", "http://localhost:8000")
    TRUSTED_HOSTS = [
        host.strip()
        for host in os.environ.get("LIBRARY_TRUSTED_HOSTS", "").split(",")
        if host.strip()
    ] or None


class DevelopmentConfig(BaseConfig):
    """Safe defaults for local development."""

    DEBUG = os.environ.get("LIBRARY_DEBUG") == "1"
    TESTING = False
    SESSION_COOKIE_SECURE = os.environ.get("LIBRARY_SECURE_COOKIE") == "1"


class TestingConfig(DevelopmentConfig):
    """Configuration used by automated tests."""

    TESTING = True
    SESSION_COOKIE_SECURE = False


class ProductionConfig(BaseConfig):
    """Configuration for the Waitress/container deployment."""

    DEBUG = False
    TESTING = False
    SESSION_COOKIE_SECURE = True
    FORCE_HTTPS_HEADERS = True
    PREFERRED_URL_SCHEME = "https"


CONFIG_CLASSES = {
    "development": DevelopmentConfig,
    "test": TestingConfig,
    "testing": TestingConfig,
    "production": ProductionConfig,
}


def default_config(environment=None):
    """Return the runtime configuration selected by ``LIBRARY_ENV``."""
    environment = (environment or os.environ.get("LIBRARY_ENV", "development")).lower()
    try:
        config_class = CONFIG_CLASSES[environment]
    except KeyError as exc:
        valid = ", ".join(sorted(CONFIG_CLASSES))
        raise ValueError(f"LIBRARY_ENV must be one of: {valid}") from exc
    values = {}
    for parent in reversed(config_class.mro()):
        values.update({
            name: value
            for name, value in vars(parent).items()
            if name.isupper()
        })
    values.update({
        "ENVIRONMENT": environment,
        "DATABASE": os.environ.get("LIBRARY_DATABASE") or DEFAULT_DATABASE,
        "SECRET_KEY": os.environ.get("LIBRARY_SECRET_KEY") or token_hex(32),
    })
    return values
