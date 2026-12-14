"""The invitation policy module: organisation members only (WO-06 S2).

This is the fourth module of the package. It attaches to the one
``invitations`` table and implements its ``ARCHITECTURE.md`` §4 row:
an organisation member reads, ``owner``/``admin``/``analyst`` write.
**A project member has no policy on this table at all** — a client
who could read it could see who else was invited, and to which
project, so the module declares no project-member expression, no
helper, no trigger and no view that could carry one. The deny-all is
the default: ``authenticated`` holds only what the exact DML grant
gives it, and every policy here is keyed on the active
organisation-role helper.

Like every module it is idempotent, a documented no-op on any
non-PostgreSQL dialect, and safe to apply before its table exists
(the migration that creates the table applies the whole package
itself). It provisions nothing: the private schema and the membership
helpers belong to the member-policy module, which the registry runs
first, and this module only calls ``portal_rls.active_org_role``.
"""

from __future__ import annotations

from typing import NamedTuple

from sqlalchemy import text
from sqlalchemy.engine import Connection

# The tables this module is responsible for — the invitation group.
TABLES = ("invitations",)

# The private schema shared with the member-policy module, which
# provisions it and the membership helpers this module's policies call.
SCHEMA = "portal_rls"

# The exact DML for authenticated on the table — and nothing for anon.
# Never ALL, never TRUNCATE (it is not subject to row-level security),
# never REFERENCES, TRIGGER or MAINTAIN: the row policies decide who
# reaches which row, and a client reaches none.
DML_GRANTS: dict[str, str] = {
    "invitations": "SELECT, INSERT, UPDATE, DELETE",
}

#: The organisation roles admitted to write invitations: the working
#: tables' split, as ``ARCHITECTURE.md`` §4 documents for invitations.
_WRITE_ROLES = ("owner", "admin", "analyst")


class PolicySpec(NamedTuple):
    """One documented policy for one table.

    Attributes:
        name: The policy's name, ``<table>_<who>_<operation>``.
        command: The command the policy covers — ``SELECT``, ``INSERT``,
            ``UPDATE`` or ``DELETE``.
        using: The ``USING`` expression for visible rows, or ``None``.
        with_check: The ``WITH CHECK`` expression for writable rows, or
            ``None``.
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


def _policies() -> dict[str, tuple[PolicySpec, ...]]:
    """Build the policy matrix this module owns.

    Returns:
        Every table's policies, keyed by table name — the documented
        row of ``ARCHITECTURE.md`` §4: member read, working-role
        writes, and nothing addressed to a project member.
    """
    return {
        "invitations": (
            PolicySpec("invitations_member_select", "SELECT",
                       _member("organisation_id"), None),
            PolicySpec("invitations_analyst_insert", "INSERT",
                       None, _role_in("organisation_id", _WRITE_ROLES)),
            PolicySpec("invitations_analyst_update", "UPDATE",
                       _role_in("organisation_id", _WRITE_ROLES),
                       _role_in("organisation_id", _WRITE_ROLES)),
            PolicySpec("invitations_analyst_delete", "DELETE",
                       _role_in("organisation_id", _WRITE_ROLES), None),
        ),
    }


#: Every policy this module owns, keyed by table.
POLICIES: dict[str, tuple[PolicySpec, ...]] = _policies()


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
    to migration 0004; before that revision exists it does not, and
    this module applies nothing — the registry's other modules have
    already failed every table closed.

    Args:
        connection: The connection the migration or bootstrap runs on.
    """
    if connection.dialect.name != "postgresql":
        return
    existing = _public_tables(connection)
    if "invitations" not in existing:
        return
    for statement in table_statements("invitations"):
        connection.execute(text(statement))
    for statement in grant_statements("invitations"):
        connection.execute(text(statement))
    for statement in policy_statements("invitations"):
        connection.execute(text(statement))


def remove(connection: Connection) -> None:
    """Undo this module: policies, grants.

    The 0004 downgrade: every policy this module owns is dropped and
    the DML grants return to fail-closed, before the migration drops
    the table itself. The private schema and the membership helpers
    belong to the member-policy module and stay. On any non-PostgreSQL
    dialect this is a documented no-op.

    Args:
        connection: The connection the downgrade runs on.
    """
    if connection.dialect.name != "postgresql":
        return
    existing = _public_tables(connection)
    if "invitations" not in existing:
        return
    for spec in POLICIES["invitations"]:
        connection.execute(text(
            f'DROP POLICY IF EXISTS "{spec.name}"'
            ' ON public."invitations"'
        ))
    connection.execute(text(
        'REVOKE ALL ON TABLE public."invitations"'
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
