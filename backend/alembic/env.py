"""Alembic environment: migrations run online against the configured URL.

The URL comes from ``sqlalchemy.url`` in the configuration when a caller
set it programmatically (the test suite does), and otherwise from
``PORTAL_DATABASE_URL`` through the application settings — never from
the process environment directly, which ``app.core.config`` alone owns.
Offline mode (``--sql``) is not used by this repository and is refused.

The application imports sit inside the functions on purpose: this file
runs with its own path setup, performed at module level just below.
"""

from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import MetaData

from alembic import context

# Make ``app`` importable however alembic was started: from backend/,
# from a programmatic Config, or from a test process.
_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))


def _database_url() -> str:
    """Return the URL this run migrates.

    Returns:
        The URL a caller passed through the configuration's
        ``attributes['sqlalchemy_url']`` — the route that carries any
        character, ``%`` included, because the ini parser interpolates
        percent signs and would reject a percent-encoded password — else
        the ini's ``sqlalchemy.url``, else the application database URL;
        either way with the Postgres driver made explicit: a bare
        ``postgres://`` spelling would otherwise die on a dialect
        SQLAlchemy does not register.

    Raises:
        RuntimeError: When none of the three is configured.
    """
    from app.core.config import get_settings
    from app.core.database import normalize_database_url

    url = context.config.attributes.get("sqlalchemy_url")
    if url is None:
        url = context.config.get_main_option("sqlalchemy.url")
    if url:
        return normalize_database_url(str(url))
    settings_url = get_settings().database_url
    if settings_url:
        return normalize_database_url(settings_url)
    raise RuntimeError(
        "no database URL for migrations: set sqlalchemy.url"
        " programmatically, or PORTAL_DATABASE_URL"
    )


def _target_metadata() -> MetaData:
    """Return the one metadata that must see every model.

    Returns:
        ``Base.metadata``; importing ``app.models`` here is what makes
        every table visible to autogenerate and to ``target_metadata``.
    """
    from app.models import Base

    return Base.metadata


def run_migrations_online() -> None:
    """Run the migrations against a live connection.

    A connection handed in through the configuration's ``attributes``
    (the documented programmatic pattern) is used as-is, its transaction
    owned by the caller; otherwise an engine comes from the
    application's one engine builder — a failed migration never prints
    the values its statement carried — and is disposed afterwards. It
    is built from the URL and nothing else, so its pool and its
    transaction settings are what SQLAlchemy gives by default.
    """
    from app.core.database import create_engine_hiding_parameters

    connectable = context.config.attributes.get("connection")
    if connectable is not None:
        context.configure(
            connection=connectable, target_metadata=_target_metadata()
        )
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = create_engine_hiding_parameters(_database_url())
    try:
        with engine.connect() as connection:
            context.configure(
                connection=connection, target_metadata=_target_metadata()
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("offline mode (alembic --sql) is not used here")
run_migrations_online()
