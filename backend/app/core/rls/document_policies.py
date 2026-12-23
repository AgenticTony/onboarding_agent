"""The document policy module: quarantine's rows are read-tight.

This module (WO-16) owns the one ``documents`` table. The policy
matrix row (``ARCHITECTURE.md`` §4): an organisation member reads
their organisation's documents and the working roles write them; a
project member reads their own project's documents and inserts
exactly their own uploads — a row naming their own project and
themselves as the uploader, and nothing else. Both insert paths
admit only the newborn shape (``_newborn_upload``): a client-side
insert is a birth — ``quarantined``, no scan evidence, a storage key
the quarantine layout generated for exactly this row's organisation
and project — so no client, project member or organisation writer,
can insert a row that is born promoted, rejected, failed, already
scanned, or under a key of its own choosing. No project-member
update or delete policy exists at all, which is the invariant
behind the whole order: the status and the storage key of a
document are written by the upload route at birth and by the scan
job at promotion, and a client can change neither — the database
refuses it, not a remembered ``WHERE``.

Registry contract: like every module, idempotent, a documented no-op
on any non-PostgreSQL dialect, and applied by the migration that
owns the table (0011) and by the test bootstrap. It runs after the
member module, whose ``portal_rls`` helpers these policies call.
"""

from __future__ import annotations

from typing import NamedTuple

from sqlalchemy import text
from sqlalchemy.engine import Connection

# The tables this module is responsible for — the documents.
TABLES = ("documents",)

# The private schema shared with the member-policy module, which
# provisions it and the membership helpers.
SCHEMA = "portal_rls"

# The exact DML for authenticated: the organisation's working roles
# manage documents (an upload may need a retry's cleanup, a rejected
# document a removal); a project member holds SELECT and INSERT,
# which their policies narrow to their own rows.
DML_GRANTS: dict[str, str] = {
    "documents": "SELECT, INSERT, UPDATE, DELETE",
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


def _own_project(organisation_key: str, project_key: str) -> str:
    """Return the active-member-of-this-project expression.

    Args:
        organisation_key: The column the organisation is read from.
        project_key: The column the project is read from.

    Returns:
        The expression true for an active member of exactly this
        project in this organisation.
    """
    return (
        "portal_rls.is_active_project_member("
        f"{organisation_key}, {project_key}, (select auth.uid()))"
    )


_ANALYST = ("owner", "admin", "analyst")


def _newborn_upload(organisation_key: str, project_key: str) -> str:
    """Return the only-shape-a-newborn-upload-may-have expression.

    An INSERT through the client path is a birth, and a birth has
    one shape: the status is ``quarantined``, no scan evidence
    exists, the storage key is exactly the quarantine layout for
    this row's own organisation and project with a generated hex
    name, the types are ones this portal sniffs, the size is
    non-negative and the hash — when present — is a hex digest.
    Nothing a client writes can arrive promoted, rejected, failed,
    already scanned, or under a key the layout did not generate, so
    ``only a completed scan job promotes`` is held by the database,
    not only by the routes. The organisation-side insert carries the
    same rule: an organisation's own upload is born the same way.

    Args:
        organisation_key: The column the organisation is read from.
        project_key: The column the project is read from.

    Returns:
        The ``WITH CHECK`` conjunct every insert policy adds to its
        role or membership condition.
    """
    return (
        " AND status = 'quarantined'"
        " AND scan_verdict IS NULL AND scanned_at IS NULL"
        " AND scan_matched_rule IS NULL"
        " AND scan_engines IS NULL AND scan_signature_versions IS NULL"
        " AND size_bytes >= 0"
        " AND (content_sha256 IS NULL"
        "      OR content_sha256 ~ '^[0-9a-f]{64}$')"
        " AND declared_type IN"
        "      ('pdf','docx','xlsx','txt','csv','jpg','png')"
        " AND sniffed_type IN"
        "      ('pdf','docx','xlsx','text','jpg','png')"
        " AND storage_key ~ ('^quarantine/' || "
        + f"{organisation_key}::text || '/' || "
        + f"{project_key}::text || '/[0-9a-f]{{32}}$')"
    )


def _policies() -> dict[str, tuple[PolicySpec, ...]]:
    """Build the policy matrix this module owns.

    Returns:
        Every table's policies, keyed by table name — the documented
        row of ``ARCHITECTURE.md`` §4: member read, analyst writes,
        project-member read of their own project and insert of their
        own uploads — and both insert paths admit only the newborn
        shape — and nothing else for a project member at all.
    """
    newborn = _newborn_upload("organisation_id", "project_id")
    return {
        "documents": (
            PolicySpec(
                "documents_member_select", "SELECT",
                _member("organisation_id"), None),
            PolicySpec(
                "documents_project_member_select", "SELECT",
                _own_project("organisation_id", "project_id"), None),
            PolicySpec(
                "documents_analyst_insert", "INSERT",
                None,
                _role_in("organisation_id", _ANALYST) + newborn),
            PolicySpec(
                "documents_project_member_insert", "INSERT",
                None,
                _own_project("organisation_id", "project_id")
                + " AND uploaded_by_user_id = (select auth.uid())"
                + newborn),
            PolicySpec(
                "documents_analyst_update", "UPDATE",
                _role_in("organisation_id", _ANALYST),
                _role_in("organisation_id", _ANALYST)),
            PolicySpec(
                "documents_analyst_delete", "DELETE",
                _role_in("organisation_id", _ANALYST), None),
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

    On any non-PostgreSQL dialect — SQLite has no row-level
    security — this is a documented no-op that changes nothing. The
    table belongs to migration 0011; before that revision exists it
    does not, and this module applies nothing.

    Args:
        connection: The connection the migration or bootstrap runs on.
    """
    if connection.dialect.name != "postgresql":
        return
    if not _tables_present(connection):
        return
    for statement in table_statements("documents"):
        connection.execute(text(statement))
    for statement in grant_statements("documents"):
        connection.execute(text(statement))
    for statement in policy_statements("documents"):
        connection.execute(text(statement))


def remove(connection: Connection) -> None:
    """Undo this module: policies, grants.

    The 0011 downgrade: every policy this module owns is dropped and
    the DML grants return to fail-closed, before the migration drops
    the table itself. On any non-PostgreSQL dialect this is a
    documented no-op.

    Args:
        connection: The connection the downgrade runs on.
    """
    if connection.dialect.name != "postgresql":
        return
    if not _tables_present(connection):
        return
    for spec in POLICIES["documents"]:
        connection.execute(text(
            f'DROP POLICY IF EXISTS "{spec.name}"'
            ' ON public."documents"'
        ))
    connection.execute(text(
        'REVOKE ALL ON TABLE public."documents"'
        ' FROM anon, authenticated, PUBLIC'
    ))


def _tables_present(connection: Connection) -> bool:
    """Return whether this module's table exists in ``public``.

    Args:
        connection: The connection to read the catalog through.

    Returns:
        True when ``documents`` exists as an ordinary table.
    """
    rows = connection.execute(text(
        "SELECT 1 FROM pg_class c"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'public' AND c.relname = 'documents'"
        " AND c.relkind = 'r'"
    ))
    return rows.first() is not None
