"""The ``ai_calls`` policy module: members read, and nobody writes here.

This is the fourth module of the package (WO-12 S2). It attaches to the
model-usage ledger and implements the narrowest row of them all: an
active organisation member **reads** their own organisation's ledger,
and that is everything. ``authenticated`` holds ``SELECT`` and nothing
else — the ledger is written on the service path
(:class:`app.core.database.SessionLocal`), because a request session
runs as the client and a client must not write to, or read, a record of
what the organisation spent and which models it called. **A project
member has no policy on this table at all**: no project scoping exists,
because the ledger is an organisation fact, not a project artefact.

Like every module it fails the table closed first (REVOKE, ENABLE,
FORCE), then grants the exact DML, then creates the one policy. It is
idempotent, a documented no-op on any non-PostgreSQL dialect, and it
declares no triggers and no private-schema functions of its own — it
only calls the ``portal_rls.active_org_role`` helper the member-policy
module provisions.

Registry contract: applied after ``member_policies``, which owns the
private schema and the helper this module's policy calls.
"""

from __future__ import annotations

from typing import NamedTuple

from sqlalchemy import text
from sqlalchemy.engine import Connection

# The tables this module is responsible for — the ledger alone.
TABLES = ("ai_calls",)

# The exact DML for authenticated on the ledger: SELECT only. The
# service path writes it; a request session may read its own
# organisation's rows through the member policy below and nothing else.
# Never ALL, never TRUNCATE, never REFERENCES, TRIGGER or MAINTAIN;
# nothing at all for anon.
DML_GRANTS: dict[str, str] = {
    "ai_calls": "SELECT",
}


class PolicySpec(NamedTuple):
    """One documented policy for one table.

    Attributes:
        name: The policy's name, ``<table>_<who>_<operation>``.
        command: The command the policy covers.
        using: The ``USING`` expression for visible rows, or ``None``.
        with_check: The ``WITH CHECK`` expression for writable rows, or
            ``None``.
    """

    name: str
    command: str
    using: str | None
    with_check: str | None


#: Every policy this module owns, keyed by table: the one member-read
#: row, and deliberately nothing for a project member.
POLICIES: dict[str, tuple[PolicySpec, ...]] = {
    "ai_calls": (
        PolicySpec(
            "ai_calls_member_select", "SELECT",
            "portal_rls.active_org_role("
            "organisation_id, (select auth.uid())) IS NOT NULL",
            None,
        ),
    ),
}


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


def grant_statements(table: str) -> tuple[str, ...]:
    """Return the exact DML grant statements for one table.

    Args:
        table: The table name, one of ``TABLES``.

    Returns:
        The REVOKE-everything and the one exact GRANT, in execution
        order: whatever anyone planted is levelled first.
    """
    target = f'public."{table}"'
    return (
        f'REVOKE ALL ON TABLE {target} FROM anon, authenticated, PUBLIC',
        f'GRANT {DML_GRANTS[table]} ON TABLE {target} TO authenticated',
    )


def policy_statements(table: str) -> tuple[str, ...]:
    """Return the DROP and CREATE statements for one table's policies.

    Args:
        table: The table name, one of ``TABLES``.

    Returns:
        Two statements per policy — the idempotent drop, then the
        create — every one ``TO authenticated``.
    """
    target = f'public."{table}"'
    statements: list[str] = []
    for spec in POLICIES[table]:
        statements.append(
            f'DROP POLICY IF EXISTS "{spec.name}" ON {target}')
        create = (
            f'CREATE POLICY "{spec.name}" ON {target}'
            f' AS PERMISSIVE FOR {spec.command} TO authenticated'
        )
        if spec.using is not None:
            create += f' USING ({spec.using})'
        if spec.with_check is not None:
            create += f' WITH CHECK ({spec.with_check})'
        statements.append(create)
    return tuple(statements)


def apply(connection: Connection) -> None:
    """Apply the module's SQL, idempotently, to one connection.

    On any non-PostgreSQL dialect — SQLite has no row-level security —
    this is a documented no-op that changes nothing. The table belongs
    to migration 0005; before that revision exists it does not, and
    this module applies nothing.

    Args:
        connection: The connection the migration or bootstrap runs on.
    """
    if connection.dialect.name != "postgresql":
        return
    existing = _public_tables(connection)
    for table in TABLES:
        if table not in existing:
            continue
        for statement in table_statements(table):
            connection.execute(text(statement))
        for statement in grant_statements(table):
            connection.execute(text(statement))
        for statement in policy_statements(table):
            connection.execute(text(statement))


def remove(connection: Connection) -> None:
    """Undo this module: policies and grants.

    The 0005 downgrade: the one policy drops and the grants return to
    fail-closed. On any non-PostgreSQL dialect this is a documented
    no-op.

    Args:
        connection: The connection the downgrade runs on.
    """
    if connection.dialect.name != "postgresql":
        return
    existing = _public_tables(connection)
    for table in TABLES:
        if table not in existing:
            continue
        for spec in POLICIES[table]:
            connection.execute(text(
                f'DROP POLICY IF EXISTS "{spec.name}" ON public."{table}"'
            ))
        connection.execute(text(
            f'REVOKE ALL ON TABLE public."{table}"'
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
