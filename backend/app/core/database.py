"""Database URL normalisation.

One helper maps every accepted Postgres spelling to the psycopg 3 driver
SQLAlchemy must load, so no caller of the application settings ever
installs psycopg2 (WO-04 S1). The session factories are S2; nothing else
lives in this module yet.
"""

from __future__ import annotations

from sqlalchemy.engine import make_url

PSYCOPG_DRIVERNAME = "postgresql+psycopg"
# The accepted bare Postgres spellings, normalised to the driver above.
_BARE_POSTGRES_DRIVERNAMES = ("postgresql", "postgres")


def normalize_database_url(url: str) -> str:
    """Return *url* with the Postgres driver made explicit.

    Args:
        url: A database URL in any accepted spelling: ``postgresql://``,
            ``postgres://`` or an already-explicit driver name. Any other
            scheme is returned unchanged for the caller to judge.

    Returns:
        The URL as a string, with ``postgresql`` and ``postgres`` schemes
        rewritten to ``postgresql+psycopg://`` and everything else passed
        through. Rendered with ``hide_password=False``: ``str()`` on a
        URL redacts the password to ``***``, which would corrupt every
        authenticated URL this function returns.
    """
    parsed = make_url(url)
    if parsed.drivername in _BARE_POSTGRES_DRIVERNAMES:
        parsed = parsed.set(drivername=PSYCOPG_DRIVERNAME)
    return parsed.render_as_string(hide_password=False)
