"""The interview policy module: sessions and their messages (WO-14 S1).

This module owns the two interview tables of ``ARCHITECTURE.md`` §4's
matrix:

* ``discovery_sessions`` — an organisation member reads and writes
  (the working roles for the writes); a project member reads their own
  project's session and pauses it, and nothing else;
* ``messages`` — an organisation member reads; a project member reads
  their own project's messages and inserts their own client message,
  and nobody inserts a message in another person's name or as the
  assistant. The insert's ``WITH CHECK`` also ties the named session
  to the named project inside the same organisation: without it, a
  project member of one project could write a row into another
  project's session while naming their own.

**Why a table-level UPDATE policy is not enough for sessions.** An
organisation writer and a project member share the database role
``authenticated``, and no row-level policy can tell which columns a
statement touched. "Reads and pauses" is therefore held by a
``BEFORE UPDATE`` trigger in the same shape the discovery module uses
(``app/core/rls/discovery_policies.py``): on the request path, a
caller who is not one of the working roles may change only ``status``,
and only inside ``active``/``paused`` — every other column, including
the framework version the extraction validates slots against, is
frozen to them. The trigger runs its guard only when the ``role``
setting says the request path (``SET LOCAL ROLE authenticated``), so
the service path and the migration role are never restricted, and the
working roles on the request path are exempted by the same
``portal_rls.active_org_role`` helper the policies use.

**Why messages carry no UPDATE or DELETE at all.** The transcript is
the record: a message is never edited and never deleted by anyone on
the request path, so no policy admits those commands and the DML
grants do not carry them. The service path (a bypassing login role)
may prune rows administratively, as it may for every tenant table.

Registry contract: like every module, idempotent, a documented no-op
on any non-PostgreSQL dialect, and applied by the migration that owns
the tables (0009) and by the test bootstrap. It runs after the member
module, whose ``portal_rls`` helpers these policies and the trigger
call.
"""

from __future__ import annotations

from typing import NamedTuple

from sqlalchemy import text
from sqlalchemy.engine import Connection

# The tables this module is responsible for — the interview pair.
TABLES = (
    "discovery_sessions",
    "messages",
)

# The private schema shared with the member-policy module, which
# provisions it and the membership helpers.
SCHEMA = "portal_rls"

# The exact DML for authenticated: sessions take the working roles'
# full set (organisation writers manage a session); messages take read
# and insert only — the transcript is never edited on the request
# path. The row-level policies decide who may exercise each.
DML_GRANTS: dict[str, str] = {
    "discovery_sessions": "SELECT, INSERT, UPDATE, DELETE",
    "messages": "SELECT, INSERT",
}

# The BEFORE UPDATE guard on sessions: on the request path, a caller
# who is not one of the working roles may change only the status, and
# only between active and paused. SECURITY DEFINER with an empty
# search_path and qualified names, exactly like the discovery module's
# guards; the invoker's role read from the ``role`` setting because
# ``current_user`` inside a definer function is the owner.
TRIGGER_FUNCTIONS: dict[str, str] = {
    "discovery_sessions": (
        """CREATE OR REPLACE FUNCTION"""
        """ portal_rls.guard_discovery_sessions_client_update()
    RETURNS trigger
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = ''
    AS $$
        BEGIN
            IF current_setting('role', true) = 'authenticated'
               AND COALESCE(portal_rls.active_org_role(
                     OLD.organisation_id, auth.uid()), '')
                   NOT IN ('owner', 'admin', 'analyst') THEN
                IF NEW.id IS DISTINCT FROM OLD.id
                   OR NEW.organisation_id IS DISTINCT FROM OLD.organisation_id
                   OR NEW.project_id IS DISTINCT FROM OLD.project_id
                   OR NEW.framework_version IS DISTINCT FROM
                      OLD.framework_version
                   OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                    RAISE EXCEPTION
                        'a project member may only pause or resume a'
                        ' session'
                        USING ERRCODE = '42501';
                END IF;
                IF OLD.status NOT IN ('active', 'paused')
                   OR NEW.status NOT IN ('active', 'paused') THEN
                    RAISE EXCEPTION
                        'a project member may only pause or resume a'
                        ' session, not end or reopen it'
                        USING ERRCODE = '42501';
                END IF;
                NEW.updated_at := now();
            END IF;
            RETURN NEW;
        END
    $$"""),
}

# The signatures, as GRANT and REVOKE spell them.
_TRIGGER_SIGNATURES = (
    "portal_rls.guard_discovery_sessions_client_update()",
)

# The triggers, one per guarded table, named after their table.
TRIGGERS: dict[str, str] = {
    table: f"{table}_client_update_guard" for table in TRIGGER_FUNCTIONS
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


def _project_member(org_key: str, project_key: str) -> str:
    """Return the active-project-member expression.

    Args:
        org_key: The column the organisation is read from.
        project_key: The column the project is read from.

    Returns:
        The expression true for an active member of that project.
    """
    return (
        "portal_rls.is_active_project_member("
        f"{org_key}, {project_key}, (select auth.uid()))"
    )


_ANALYST = ("owner", "admin", "analyst")

#: Every policy this module owns, keyed by table — the documented
#: interview rows of the policy matrix, and nothing else.
POLICIES: dict[str, tuple[PolicySpec, ...]] = {
    "discovery_sessions": (
        PolicySpec(
            "discovery_sessions_member_select", "SELECT",
            _member("organisation_id"), None),
        PolicySpec(
            "discovery_sessions_analyst_insert", "INSERT",
            None, _role_in("organisation_id", _ANALYST)),
        PolicySpec(
            "discovery_sessions_analyst_update", "UPDATE",
            _role_in("organisation_id", _ANALYST),
            _role_in("organisation_id", _ANALYST)),
        PolicySpec(
            "discovery_sessions_analyst_delete", "DELETE",
            _role_in("organisation_id", _ANALYST), None),
        PolicySpec(
            "discovery_sessions_project_member_select", "SELECT",
            _project_member("organisation_id", "project_id"), None),
        PolicySpec(
            "discovery_sessions_project_member_update", "UPDATE",
            _project_member("organisation_id", "project_id"),
            _project_member("organisation_id", "project_id")),
    ),
    "messages": (
        PolicySpec(
            "messages_member_select", "SELECT",
            _member("organisation_id"), None),
        PolicySpec(
            "messages_project_member_select", "SELECT",
            _project_member("organisation_id", "project_id"), None),
        PolicySpec(
            "messages_project_member_insert", "INSERT",
            None,
            "portal_rls.is_active_project_member("
            "organisation_id, project_id, (select auth.uid()))"
            " AND role = 'client'"
            " AND sender_user_id = (select auth.uid())"
            # the session the row names must belong to the project the
            # row names: without this, a project member of A could
            # write into B's session while naming their own project
            " AND EXISTS (SELECT 1 FROM discovery_sessions ds"
            " WHERE ds.organisation_id = messages.organisation_id"
            " AND ds.id = messages.session_id"
            " AND ds.project_id = messages.project_id)"),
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


def trigger_function_statements() -> tuple[str, ...]:
    """Return the statements that install the guard trigger function.

    Returns:
        The idempotent create for the trigger function and its
        privilege statements: revoked from ``PUBLIC`` and ``anon``,
        executable by ``authenticated`` alone.
    """
    statements: list[str] = []
    for definition in TRIGGER_FUNCTIONS.values():
        statements.append(definition)
    for signature in _TRIGGER_SIGNATURES:
        statements.append(
            f'REVOKE ALL ON FUNCTION {signature} FROM PUBLIC, anon')
        statements.append(
            f'GRANT EXECUTE ON FUNCTION {signature} TO authenticated')
    return tuple(statements)


def trigger_statements(table: str) -> tuple[str, ...]:
    """Return the statements that install one table's guard trigger.

    Args:
        table: The guarded table's name, one of ``TRIGGERS``.

    Returns:
        The idempotent drop and the create for the table's
        ``BEFORE UPDATE`` row trigger.
    """
    trigger = TRIGGERS[table]
    return (
        f'DROP TRIGGER IF EXISTS "{trigger}" ON public."{table}"',
        f'CREATE TRIGGER "{trigger}" BEFORE UPDATE ON public."{table}"'
        f' FOR EACH ROW EXECUTE FUNCTION'
        f' portal_rls.guard_discovery_sessions_client_update()',
    )


def apply(connection: Connection) -> None:
    """Apply the module's SQL, idempotently, to one connection.

    On any non-PostgreSQL dialect — SQLite has no row-level security —
    this is a documented no-op that changes nothing. The tables belong
    to migration 0009; before that revision exists they do not, and
    this module applies nothing.

    Args:
        connection: The connection the migration or bootstrap runs on.
    """
    if connection.dialect.name != "postgresql":
        return
    existing = _public_tables(connection)
    if not any(table in existing for table in TABLES):
        return
    for statement in trigger_function_statements():
        connection.execute(text(statement))
    for table in TABLES:
        if table not in existing:
            continue
        for statement in table_statements(table):
            connection.execute(text(statement))
        for statement in grant_statements(table):
            connection.execute(text(statement))
        for statement in policy_statements(table):
            connection.execute(text(statement))
        if table in TRIGGERS:
            for statement in trigger_statements(table):
                connection.execute(text(statement))


def remove(connection: Connection) -> None:
    """Undo this module: triggers, functions, policies, grants.

    The 0009 downgrade: the guard trigger and its function go, the
    policies drop, and the grants return to fail-closed. The private
    schema itself and the membership helpers belong to the member-policy
    module and stay. On any non-PostgreSQL dialect this is a documented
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
        if table in TRIGGERS:
            connection.execute(text(
                f'DROP TRIGGER IF EXISTS "{TRIGGERS[table]}"'
                f' ON public."{table}"'
            ))
        for spec in POLICIES[table]:
            connection.execute(text(
                f'DROP POLICY IF EXISTS "{spec.name}" ON public."{table}"'
            ))
        connection.execute(text(
            f'REVOKE ALL ON TABLE public."{table}"'
            ' FROM anon, authenticated, PUBLIC'
        ))
    schema_present = connection.execute(
        text("SELECT 1 FROM pg_namespace WHERE nspname = :schema"),
        {"schema": SCHEMA},
    ).first()
    if schema_present is not None:
        for signature in _TRIGGER_SIGNATURES:
            connection.execute(text(
                f'DROP FUNCTION IF EXISTS {signature}'))


def _public_tables(connection: Connection) -> set[str]:
    """Return the ordinary tables that exist in ``public`` right now.

    Args:
        connection: The connection to read the catalog through.

    Returns:
        The names of the ordinary tables in ``public``.
    """
    rows = connection.execute(text(
        "SELECT c.relname FROM pg_class c"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'public' AND c.relkind = 'r'"
    ))
    return {str(row[0]) for row in rows}
