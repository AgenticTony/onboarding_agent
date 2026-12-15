"""The rate-limit policy module: fail-closed and nothing else (WO-07).

This is the sixth module of the package. It attaches to the one
``rate_limit_buckets`` table and grants nothing to anyone: no policy,
no DML for ``authenticated``, nothing for ``anon`` — only the
REVOKE/ENABLE/FORCE triple every table gets. The limiter speaks
before a principal exists (preview runs without a session at all, and
acceptance's own order puts the limiter ahead of the token lookup),
so there is no subject a policy could key on; the only path that may
touch the table is the service path, which runs as the deployment's
``BYPASSRLS`` login role. With row-level security enabled and forced
and no applicable policy, the default deny holds for every other role
(PostgreSQL ``CREATE POLICY``: a table under row-level security with
no applicable policies is deny-all).

The table is not tenant data and carries no ``organisation_id``; it
sits on the published allowlist WO-04's source test keeps. This
module declares no ``POLICIES`` and no ``DML_GRANTS``, so the
registry's live checks verify the absence itself: ``authenticated``
must hold nothing on the table, at every revision, forever.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection

# The tables this module is responsible for — the limiter's own.
TABLES = ("rate_limit_buckets",)


def table_statements(table: str) -> tuple[str, ...]:
    """Return the fail-closed statements for one of this module's tables.

    Args:
        table: The table name, one of ``TABLES``.

    Returns:
        The REVOKE, ENABLE and FORCE statements, in execution order.
    """
    target = f'public."{table}"'
    return (
        f'REVOKE ALL ON TABLE {target} FROM anon, authenticated, PUBLIC',
        f'ALTER TABLE {target} ENABLE ROW LEVEL SECURITY',
        f'ALTER TABLE {target} FORCE ROW LEVEL SECURITY',
    )


def apply(connection: Connection) -> None:
    """Apply the module's SQL, idempotently, to one connection.

    The fail-closed triple alone: no grant, no policy. On any
    non-PostgreSQL dialect — SQLite has no row-level security — this
    is a documented no-op that changes nothing. The table belongs to
    migration 0005; before that revision exists it does not, and this
    module applies nothing.

    Args:
        connection: The connection the migration or bootstrap runs on.
    """
    if connection.dialect.name != "postgresql":
        return
    existing = _public_tables(connection)
    if "rate_limit_buckets" not in existing:
        return
    for statement in table_statements("rate_limit_buckets"):
        connection.execute(text(statement))


def remove(connection: Connection) -> None:
    """Undo this module's one write: the levelling REVOKE.

    The 0005 downgrade re-runs the REVOKE before the migration drops
    the table itself — there is no policy and no grant to undo. On
    any non-PostgreSQL dialect this is a documented no-op.

    Args:
        connection: The connection the downgrade runs on.
    """
    if connection.dialect.name != "postgresql":
        return
    existing = _public_tables(connection)
    if "rate_limit_buckets" not in existing:
        return
    connection.execute(text(
        'REVOKE ALL ON TABLE public."rate_limit_buckets"'
        ' FROM anon, authenticated, PUBLIC'
    ))


def _public_tables(connection: Connection) -> set[str]:
    """Return the ordinary tables that exist in ``public`` right now.

    Args:
        connection: The connection to read the catalog through.

    Returns:
        The names of all existing relations of kind ``r`` in the public
        schema.
    """
    rows = connection.execute(
        text(
            "SELECT c.relname FROM pg_class c"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'public' AND c.relkind = 'r'"
        )
    )
    return {row[0] for row in rows}
