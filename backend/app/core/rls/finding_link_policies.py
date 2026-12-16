"""The finding-link policy module: rows only findings' readers may hold.

This module (WO-13 S2) owns the one ``finding_requirements`` table:
the links that tie a finding to each requirement it is about. The
policy matrix gives a project member nothing on ``findings`` —
clients meet findings as interview questions, never as rows — and the
links are part of a finding, so they fail the same way: an
organisation member reads and the working roles write, exactly the
``findings`` row of ``ARCHITECTURE.md`` §4, and no project-member
policy exists at all.

Registry contract: like every module, idempotent, a documented no-op
on any non-PostgreSQL dialect, and applied by the migration that owns
the table (0008) and by the test bootstrap. It runs after the member
module, whose ``portal_rls`` helpers these policies call.
"""

from __future__ import annotations

from typing import NamedTuple

from sqlalchemy import text
from sqlalchemy.engine import Connection

# The tables this module is responsible for — the finding links.
TABLES = ("finding_requirements",)

# The private schema shared with the member-policy module, which
# provisions it and the membership helpers.
SCHEMA = "portal_rls"

# The exact DML for authenticated: the same set as findings, because
# organisation writers may manage a finding's links with it. Declared
# as the module's documented matrix, the shape the registry's live
# checks read.
DML_GRANTS: dict[str, str] = {
    "finding_requirements": "SELECT, INSERT, UPDATE, DELETE",
}


class PolicySpec(NamedTuple):
    """One documented policy for one table.

    Attributes:
        name: The policy's name, ``<table>_<who>_<operation>``.
        command: The command the policy covers.
        using: The ``USING`` expression for visible rows, or ``None``.
        with_check: The ``WITH CHECK`` expression for writable rows,
            or ``None``.
    """

    name: str
    command: str
    using: str | None
    with_check: str | None


def _member(org_key: str) -> str:
    """Return the active-organisation-member expression.

    Args:
        org_key: The column the organisation is read from.

    Returns:
        The expression true for an active member of any role.
    """
    return (
        "portal_rls.active_org_role("
        f"{org_key}, (select auth.uid())) IS NOT NULL"
    )


def _role_in(org_key: str, roles: tuple[str, ...]) -> str:
    """Return the active-member-with-one-of-these-roles expression.

    Args:
        org_key: The column the organisation is read from.
        roles: The role literals the expression admits.

    Returns:
        The expression true for an active member holding one of *roles*.
    """
    quoted = ", ".join(f"'{role}'" for role in roles)
    return (
        "portal_rls.active_org_role("
        f"{org_key}, (select auth.uid())) IN ({quoted})"
    )


_ANALYST = ("owner", "admin", "analyst")

#: Every policy this module owns: the documented finding-link rows of
#: the policy matrix — member read, analyst writes, nothing else.
POLICIES: dict[str, tuple[PolicySpec, ...]] = {
    "finding_requirements": (
        PolicySpec(
            "finding_requirements_member_select", "SELECT",
            _member("organisation_id"), None),
        PolicySpec(
            "finding_requirements_analyst_insert", "INSERT",
            None, _role_in("organisation_id", _ANALYST)),
        PolicySpec(
            "finding_requirements_analyst_update", "UPDATE",
            _role_in("organisation_id", _ANALYST),
            _role_in("organisation_id", _ANALYST)),
        PolicySpec(
            "finding_requirements_analyst_delete", "DELETE",
            _role_in("organisation_id", _ANALYST), None),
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
    """Return the exact DML grant statements for the one table.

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
    """Return the DROP and CREATE statements for the table's policies.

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
    to migration 0008; before that revision exists it does not, and
    this module applies nothing.

    Args:
        connection: The connection the migration or bootstrap runs on.
    """
    if connection.dialect.name != "postgresql":
        return
    if not _tables_present(connection):
        return
    for statement in table_statements("finding_requirements"):
        connection.execute(text(statement))
    for statement in grant_statements("finding_requirements"):
        connection.execute(text(statement))
    for statement in policy_statements("finding_requirements"):
        connection.execute(text(statement))


def remove(connection: Connection) -> None:
    """Undo this module: policies, grants.

    The 0008 downgrade: the policies drop and the grants return to
    fail-closed, before the migration drops the table itself. On any
    non-PostgreSQL dialect this is a documented no-op.

    Args:
        connection: The connection the downgrade runs on.
    """
    if connection.dialect.name != "postgresql":
        return
    if not _tables_present(connection):
        return
    for spec in POLICIES["finding_requirements"]:
        connection.execute(text(
            f'DROP POLICY IF EXISTS "{spec.name}"'
            ' ON public."finding_requirements"'
        ))
    connection.execute(text(
        'REVOKE ALL ON TABLE public."finding_requirements"'
        ' FROM anon, authenticated, PUBLIC'
    ))


def _tables_present(connection: Connection) -> bool:
    """Return whether this module's table exists in ``public``.

    Args:
        connection: The connection to read the catalog through.

    Returns:
        True when ``finding_requirements`` exists as an ordinary table.
    """
    rows = connection.execute(text(
        "SELECT 1 FROM pg_class c"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'public' AND c.relname ="
        " 'finding_requirements' AND c.relkind = 'r'"
    ))
    return rows.first() is not None
