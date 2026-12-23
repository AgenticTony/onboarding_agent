"""The member-policy module: what organisation and project members may do.

This is the second module of the package (WO-04 S2). It attaches to the
six foundation tables, so it declares the same ``TABLES`` as the
foundation module; the registry keeps the foundation module first, so
``rls.fail_closed_statements`` still routes there — the foundation owns
what must be true of a table before any policy exists, this module owns
what an authenticated member may do with one.

What it applies, idempotently, on PostgreSQL only:

* the private schema ``portal_rls`` — a schema no API exposes, never
  ``public`` — holding ``SECURITY DEFINER`` helper functions with an
  empty ``search_path`` and fully qualified names, owned by the
  migration role. Under ``FORCE ROW LEVEL SECURITY`` even the table
  owner is subject to the policies, so that role must hold ``BYPASSRLS``
  — as superusers and hosted Supabase's ``postgres`` do — for the
  helpers to read the membership tables without the policies
  re-entering themselves: that is what breaks the recursion a policy on
  ``org_members`` reading ``org_members`` would otherwise cause
  (supabase.com, "Use security definer functions" in the row-level
  security guide);
* the exact table DML grants for ``authenticated`` — never ``ALL``,
  never ``TRUNCATE`` (it is not subject to row-level security), never
  ``REFERENCES``, ``TRIGGER`` or ``MAINTAIN`` — plus its ``USAGE`` on
  the ``public`` schema, granted explicitly because a hand-recreated
  ``public`` carries none of initdb's grants; and nothing at all for
  ``anon``, which holds no privilege on any table and cannot even enter
  ``portal_rls``;
* one policy per documented rule of ``ARCHITECTURE.md`` §4, all
  ``TO authenticated``: an active organisation member reads their
  organisation everywhere; ``owner``/``admin`` administer organisations
  and memberships; ``owner``/``admin``/``analyst`` write the working
  tables; every organisation member appends to and reads the audit
  trail, which no role may update or delete; and an active project
  member — a client — reads exactly the project an active membership
  names, and nothing else anywhere.
* the audit trail's append-only guard: one ``BEFORE UPDATE OR DELETE
  OR TRUNCATE ... FOR EACH STATEMENT`` trigger on ``audit_events``,
  ``ENABLE ALWAYS``, whose function raises SQLSTATE ``42501`` naming
  the operation and nothing of any row — grants alone cannot bind the
  table owner, the trigger can (WO-26 S1).

``auth.uid()`` is wrapped in a scalar subquery at each call site, the
pattern the Supabase guide recommends so the planner caches the claim
once per statement instead of once per row.
"""

from __future__ import annotations

from typing import NamedTuple

from sqlalchemy import text
from sqlalchemy.engine import Connection

# The tables this module attaches to — the foundation group. The
# foundation module declares the same tables and keeps fail-closed
# ownership of them; this module layers the member policies on top.
TABLES = (
    "organisations",
    "org_members",
    "clients",
    "projects",
    "project_members",
    "audit_events",
)

# The private schema: granted to authenticated alone, invisible to anon.
SCHEMA = "portal_rls"

# The helper functions, exactly as applied. SECURITY DEFINER with an
# empty search_path and fully qualified names (postgresql.org, "Writing
# SECURITY DEFINER Functions Safely"): nothing in these bodies resolves
# through a search_path an attacker could influence.
HELPER_FUNCTIONS: tuple[str, ...] = (
    """CREATE OR REPLACE FUNCTION portal_rls.active_org_role(
    p_organisation uuid,
    p_subject uuid
) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = ''
    AS $$
        SELECT om.role
        FROM public.org_members om
        WHERE om.organisation_id = p_organisation
          AND om.user_id = p_subject
          AND om.status = 'active'
    $$""",
    """CREATE OR REPLACE FUNCTION portal_rls.is_active_project_member(
    p_organisation uuid,
    p_project uuid,
    p_subject uuid
) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = ''
    AS $$
        SELECT EXISTS (
            SELECT 1
            FROM public.project_members pm
            WHERE pm.organisation_id = p_organisation
              AND pm.project_id = p_project
              AND pm.user_id = p_subject
              AND pm.status = 'active'
        )
    $$""",
)

# The signatures, as GRANT and REVOKE spell them.
_HELPER_SIGNATURES = (
    "portal_rls.active_org_role(uuid, uuid)",
    "portal_rls.is_active_project_member(uuid, uuid, uuid)",
)

# The append-only guard, exactly as applied (WO-26 S1). One
# statement-level trigger covers UPDATE, DELETE and TRUNCATE — a
# statement is refused whatever rows it would touch, zero included —
# and it is armed ENABLE ALWAYS so no replication role can silence it
# (postgresql.org, ``ALTER TABLE``: simply-enabled triggers do not fire
# under ``session_replication_role = replica``; ALWAYS ones do). The
# function is SECURITY DEFINER with an empty search_path like every
# function in the schema, and nobody but its owner holds EXECUTE on
# it: firing a trigger checks no EXECUTE privilege (postgresql.org,
# ``CREATE TRIGGER``: the privilege is checked when the trigger is
# *created*, and its owner created it), so none is granted — a role
# that cannot so much as resolve the function cannot evade it either.
TRIGGER_FUNCTIONS: dict[str, str] = {
    "audit_events": """CREATE OR REPLACE FUNCTION portal_rls.refuse_audit_events_change()
    RETURNS trigger
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = ''
    AS $$
        BEGIN
            RAISE EXCEPTION
                'audit_events is append-only: % refused', TG_OP
                USING ERRCODE = '42501';
        END
    $$""",
}

# The signatures, as REVOKE spells them.
_TRIGGER_SIGNATURES = (
    "portal_rls.refuse_audit_events_change()",
)

#: One guard per guarded table, named after what it protects.
TRIGGERS: dict[str, str] = {
    "audit_events": "audit_events_append_only_guard",
}

# Exactly this DML for authenticated on each table — and nothing for
# anon. audit_events is append-only: SELECT and INSERT, never UPDATE or
# DELETE, and no table ever sees TRUNCATE, REFERENCES, TRIGGER or
# MAINTAIN granted.
DML_GRANTS: dict[str, str] = {
    "organisations": "SELECT, INSERT, UPDATE, DELETE",
    "org_members": "SELECT, INSERT, UPDATE, DELETE",
    "clients": "SELECT, INSERT, UPDATE, DELETE",
    "projects": "SELECT, INSERT, UPDATE, DELETE",
    "project_members": "SELECT, INSERT, UPDATE, DELETE",
    "audit_events": "SELECT, INSERT",
}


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


_ADMIN = ("owner", "admin")
_ANALYST = ("owner", "admin", "analyst")


def _member_write_policies(
        table: str, org_key: str,
        write_roles: tuple[str, ...]) -> tuple[PolicySpec, ...]:
    """Return one table's policies: member read, documented-role writes.

    Args:
        table: The table the policies attach to; names carry it.
        org_key: The column the organisation is read from.
        write_roles: The roles admitted to INSERT, UPDATE and DELETE;
            the most privileged one tags the write policies' names.

    Returns:
        The four policies for a table with role-based writes.
    """
    role_tag = write_roles[-1]
    return (
        PolicySpec(f"{table}_member_select", "SELECT",
                   _member(org_key), None),
        PolicySpec(f"{table}_{role_tag}_insert", "INSERT",
                   None, _role_in(org_key, write_roles)),
        PolicySpec(f"{table}_{role_tag}_update", "UPDATE",
                   _role_in(org_key, write_roles),
                   _role_in(org_key, write_roles)),
        PolicySpec(f"{table}_{role_tag}_delete", "DELETE",
                   _role_in(org_key, write_roles), None),
    )


def _policies() -> dict[str, tuple[PolicySpec, ...]]:
    """Build the policy matrix the module owns.

    Returns:
        Every table's policies, keyed by table name — the documented
        matrix of ARCHITECTURE.md §4, one name per rule.
    """
    return {
        "organisations": _member_write_policies(
            "organisations", "id", _ADMIN),
        "org_members": _member_write_policies(
            "org_members", "organisation_id", _ADMIN),
        "clients": _member_write_policies(
            "clients", "organisation_id", _ANALYST),
        "projects": (
            PolicySpec("projects_member_select", "SELECT",
                       _member("organisation_id"), None),
            # a client sees exactly their project: both the organisation
            # and the project id must match an active membership row
            PolicySpec(
                "projects_project_member_select", "SELECT",
                "portal_rls.is_active_project_member("
                "organisation_id, id, (select auth.uid()))", None),
            PolicySpec("projects_analyst_insert", "INSERT",
                       None, _role_in("organisation_id", _ANALYST)),
            PolicySpec("projects_analyst_update", "UPDATE",
                       _role_in("organisation_id", _ANALYST),
                       _role_in("organisation_id", _ANALYST)),
            PolicySpec("projects_analyst_delete", "DELETE",
                       _role_in("organisation_id", _ANALYST), None),
        ),
        "project_members": _member_write_policies(
            "project_members", "organisation_id", _ANALYST),
        "audit_events": (
            PolicySpec("audit_events_member_select", "SELECT",
                       _member("organisation_id"), None),
            PolicySpec("audit_events_member_insert", "INSERT",
                       None, _member("organisation_id")),
        ),
    }


#: Every policy this module owns, keyed by table: the documented matrix
#: of ARCHITECTURE.md §4, one name per rule.
POLICIES: dict[str, tuple[PolicySpec, ...]] = _policies()


def table_statements(table: str) -> tuple[str, ...]:
    """Return the fail-closed statements for one of this module's tables.

    The registry keeps the foundation module first, so these are the
    module's own floor — the same REVOKE, ENABLE and FORCE — keeping it
    safe to apply standalone: no grant or policy survives before its
    own ``apply`` re-adds exactly the documented ones.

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


def helper_privilege_statements() -> tuple[str, ...]:
    """Return the schema and function privilege statements.

    Returns:
        The statements that let ``authenticated`` — and nobody else —
        walk into ``public`` and ``portal_rls`` and execute the
        helpers. PostgreSQL grants EXECUTE on new functions to PUBLIC
        by default, so the REVOKE is not decoration; and a ``public``
        schema recreated by hand carries none of the USAGE initdb
        grants, so the member role's USAGE on it is granted explicitly
        (supabase.com grants the same in its row-level-security guide)
        — ``anon`` is granted nothing, anywhere.
    """
    statements = [
        'GRANT USAGE ON SCHEMA public TO authenticated',
        f'REVOKE ALL ON SCHEMA {SCHEMA} FROM PUBLIC, anon',
        f'GRANT USAGE ON SCHEMA {SCHEMA} TO authenticated',
    ]
    for signature in _HELPER_SIGNATURES:
        statements.append(
            f'REVOKE ALL ON FUNCTION {signature} FROM PUBLIC, anon')
        statements.append(
            f'GRANT EXECUTE ON FUNCTION {signature} TO authenticated')
    return tuple(statements)


def trigger_function_statements() -> tuple[str, ...]:
    """Return the statements that install the append-only guard function.

    Returns:
        The idempotent create, then the one privilege statement: the
        function is revoked from ``PUBLIC`` and ``anon`` and granted to
        nobody — firing it needs no EXECUTE privilege, and leaving it
        uncallable by every client role keeps it out of reach.
    """
    statements = [TRIGGER_FUNCTIONS["audit_events"]]
    for signature in _TRIGGER_SIGNATURES:
        statements.append(
            f'REVOKE ALL ON FUNCTION {signature} FROM PUBLIC, anon')
    return tuple(statements)


def trigger_statements(table: str) -> tuple[str, ...]:
    """Return the statements that install one table's guard trigger.

    Args:
        table: The guarded table's name, one of ``TRIGGERS``.

    Returns:
        The idempotent drop, the create — one statement-level trigger
        for ``UPDATE``, ``DELETE`` and ``TRUNCATE`` together — and the
        arming to fire under every replication role, in execution
        order.
    """
    trigger = TRIGGERS[table]
    target = f'public."{table}"'
    return (
        f'DROP TRIGGER IF EXISTS "{trigger}" ON {target}',
        f'CREATE TRIGGER "{trigger}"'
        ' BEFORE UPDATE OR DELETE OR TRUNCATE'
        f' ON {target} FOR EACH STATEMENT EXECUTE FUNCTION'
        f' portal_rls.{_trigger_function(table)}()',
        f'ALTER TABLE {target} ENABLE ALWAYS TRIGGER "{trigger}"',
    )


def _trigger_function(table: str) -> str:
    """Return the guard function's bare name for one table.

    Args:
        table: The guarded table's name.

    Returns:
        The function name, unqualified.
    """
    return {
        "audit_events": "refuse_audit_events_change",
    }[table]


def remove_audit_guard(connection: Connection) -> None:
    """Remove the append-only guard: the trigger, then its function.

    A function a trigger depends on cannot be dropped before it, so
    the order is the trigger first (postgresql.org, ``DROP FUNCTION``:
    dependent objects block the drop). On any non-PostgreSQL dialect
    this is a documented no-op, and a database without the private
    schema holds nothing to remove.

    Args:
        connection: The connection the downgrade or removal runs on.
    """
    if connection.dialect.name != "postgresql":
        return
    schema_present = connection.execute(
        text("SELECT 1 FROM pg_namespace WHERE nspname = :schema"),
        {"schema": SCHEMA},
    ).first()
    if schema_present is None:
        return
    existing = _public_tables(connection)
    if "audit_events" not in existing:
        return
    connection.execute(text(
        f'DROP TRIGGER IF EXISTS "{TRIGGERS["audit_events"]}"'
        ' ON public."audit_events"'))
    for signature in _TRIGGER_SIGNATURES:
        connection.execute(text(f'DROP FUNCTION IF EXISTS {signature}'))


def apply(connection: Connection) -> None:
    """Apply the module's SQL, idempotently, to one connection.

    On any non-PostgreSQL dialect — SQLite has no row-level security —
    this is a documented no-op that changes nothing.

    Args:
        connection: The connection the migration or bootstrap runs on.
    """
    if connection.dialect.name != "postgresql":
        return
    _provision_schema(connection)
    for statement in HELPER_FUNCTIONS:
        connection.execute(text(statement))
    for statement in helper_privilege_statements():
        connection.execute(text(statement))
    existing = _public_tables(connection)
    if "audit_events" in existing:
        # the guard function before any trigger can reference it
        for statement in trigger_function_statements():
            connection.execute(text(statement))
    for table in TABLES:
        # a table that does not exist yet belongs to a later migration,
        # which applies this package itself when it creates it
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
    """Undo this module: policies, grants, the private schema.

    The 0002 downgrade: every policy this module owns is dropped, the
    DML grants are revoked back to fail-closed, and ``portal_rls`` goes
    away with its functions. The foundation state — roles, the ``auth``
    schema, REVOKE/ENABLE/FORCE — is left exactly as it was: after
    this, the database is at the fail-closed 0001 state. On any
    non-PostgreSQL dialect this is a documented no-op.

    Args:
        connection: The connection the downgrade runs on.
    """
    if connection.dialect.name != "postgresql":
        return
    remove_audit_guard(connection)
    for table in TABLES:
        for spec in POLICIES[table]:
            connection.execute(text(
                f'DROP POLICY IF EXISTS "{spec.name}" ON public."{table}"'
            ))
        connection.execute(text(
            f'REVOKE ALL ON TABLE public."{table}"'
            ' FROM anon, authenticated, PUBLIC'
        ))
    connection.execute(text(f'DROP SCHEMA IF EXISTS {SCHEMA} CASCADE'))


def _provision_schema(connection: Connection) -> None:
    """Create the private schema only when it does not exist.

    ``CREATE SCHEMA IF NOT EXISTS`` still demands database ``CREATE``
    privilege before the ``IF NOT EXISTS`` is evaluated, so the
    existence is checked in ``pg_namespace`` first and the statement
    runs only on a genuinely missing schema.

    Args:
        connection: The migration's connection.
    """
    present = connection.execute(
        text("SELECT 1 FROM pg_namespace WHERE nspname = 'portal_rls'")
    ).first()
    if present is None:
        connection.execute(text(f'CREATE SCHEMA {SCHEMA}'))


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
