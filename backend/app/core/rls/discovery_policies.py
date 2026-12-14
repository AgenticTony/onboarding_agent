"""The discovery policy module: requirements, evidence, questions, findings.

This is the third module of the package (WO-11 S1). It attaches to the
four discovery tables and implements the ``ARCHITECTURE.md`` §4 rows
for them: an organisation member reads and writes inside their
organisation — ``owner``/``admin``/``analyst`` for the writes — and a
project member reads exactly their project's requirements, evidence
and open questions, with ``findings`` denied to clients entirely
(clients meet findings as interview questions).

**Why a table-level UPDATE policy is not enough here.** Organisation
writers and project members share the database role ``authenticated``:
the request path always runs as that role, so an ``UPDATE`` policy that
admits an analyst also admits a client, and no row-level policy can
tell which columns the statement touched. The column-level rule — a
client updates only the confirmation columns — is therefore enforced by
a ``BEFORE UPDATE`` trigger on ``requirements`` and ``open_questions``
(postgresql.org, ``sql-createtrigger``; the PL/pgSQL trigger function
may rewrite ``NEW`` and may ``RAISE EXCEPTION ... USING ERRCODE``):

* the trigger functions live in the private schema ``portal_rls``,
  ``SECURITY DEFINER`` with ``SET search_path = ''`` and fully
  qualified names (postgresql.org, "Writing SECURITY DEFINER Functions
  Safely"), revoked from ``PUBLIC`` and ``anon``, granted to
  ``authenticated``;
* they run their guards only on the request path. Inside a
  ``SECURITY DEFINER`` function ``current_user`` is the function's
  owner, not the invoker, so the invoker's role is read from the
  ``role`` setting ``SET LOCAL ROLE authenticated`` writes:
  ``current_setting('role', true) = 'authenticated'``. The service
  path — jobs, boot, the migration role — never sets it and is never
  restricted; an organisation writer on the request path is exempted
  by the same ``portal_rls.active_org_role`` helper the policies use;
* on that path the trigger refuses (SQLSTATE ``42501``) any change to a
  non-confirmation column; on ``requirements``, any restated status
  (``confirmed -> confirmed`` is not a cell of the closed table), any
  target status other than ``confirmed``/``rejected``, and any update
  of a ``rejected`` (terminal) requirement; on ``open_questions``, any
  status pair outside the client's closed set — answer or dismiss an
  open question, edit an answer, nothing else (``unresolved`` marks an
  organisation-side judgement, never a client's, and ``answered`` and
  ``dismissed`` are terminal for a client). The same-status pairs
  ``open -> open`` and ``answered -> answered`` are inside that set on
  purpose: they change only the answer text, which is one of the
  confirmation columns the order grants a project member, every such
  edit still stamps the acting client as confirmer, and the order's
  own attack list requires a bare ``client_response`` update to
  succeed. ``requirements`` admits no same-status pair: its statuses
  follow the closed transition table, which has no self-cells; and on both tables a
  ``confirmed_by_user_id`` the statement *changed to* someone other
  than the acting client (a value merely carried over from the
  previous confirmer is how a second project member takes their turn,
  and the stamp overwrites it anyway); then it stamps
  ``confirmed_by_user_id`` := ``auth.uid()``, ``confirmed_at`` :=
  ``now()`` and ``updated_at`` := ``now()`` itself, so a client can
  neither name another user nor backdate a confirmation — the identity
  on the row is the database's, never the client's, and any
  client-supplied ``confirmed_at`` is overwritten, not refused.

Column comparisons use ``IS DISTINCT FROM`` (postgresql.org,
"Comparison Predicates"): NULL-safe equality, so a ``NULL`` column
value cannot slip a change past the guard the way ``=`` would.

Registry contract: this module is applied after ``member_policies``,
which provisions the ``portal_rls`` schema and the two membership
helpers this module's policies and triggers call. Like every module it
is idempotent and a documented no-op on any non-PostgreSQL dialect.
"""

from __future__ import annotations

from typing import NamedTuple

from sqlalchemy import text
from sqlalchemy.engine import Connection

# The tables this module is responsible for — the discovery group.
TABLES = (
    "requirements",
    "requirement_evidence",
    "open_questions",
    "findings",
)

# The private schema shared with the member-policy module, which
# provisions it and the membership helpers.
SCHEMA = "portal_rls"

# The exact DML for authenticated on each table — the same set on all
# four, because organisation writers may write every one of them; the
# row-level policies and the triggers decide what a project member may
# touch. Never ALL, never TRUNCATE (it is not subject to row-level
# security), never REFERENCES, TRIGGER or MAINTAIN; nothing at all for
# anon.
DML_GRANTS: dict[str, str] = {
    "requirements": "SELECT, INSERT, UPDATE, DELETE",
    "requirement_evidence": "SELECT, INSERT, UPDATE, DELETE",
    "open_questions": "SELECT, INSERT, UPDATE, DELETE",
    "findings": "SELECT, INSERT, UPDATE, DELETE",
}

# The BEFORE UPDATE trigger functions, exactly as applied. SECURITY
# DEFINER with an empty search_path and qualified names; the invoker's
# role read from the `role` setting because current_user inside a
# definer function is the owner, not the caller.
TRIGGER_FUNCTIONS: dict[str, str] = {
    "requirements": """CREATE OR REPLACE FUNCTION portal_rls.guard_requirements_client_update()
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
                   OR NEW.area_id IS DISTINCT FROM OLD.area_id
                   OR NEW.slot_id IS DISTINCT FROM OLD.slot_id
                   OR NEW.kind IS DISTINCT FROM OLD.kind
                   OR NEW.statement IS DISTINCT FROM OLD.statement
                   OR NEW.priority IS DISTINCT FROM OLD.priority
                   OR NEW.source IS DISTINCT FROM OLD.source
                   OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                    RAISE EXCEPTION
                        'a project member may change only the'
                        ' confirmation columns of a requirement'
                        USING ERRCODE = '42501';
                END IF;
                IF OLD.status = 'rejected' THEN
                    RAISE EXCEPTION
                        'a rejected requirement is terminal'
                        USING ERRCODE = '42501';
                END IF;
                IF NEW.status IS NOT DISTINCT FROM OLD.status THEN
                    RAISE EXCEPTION
                        'a project member must confirm or reject, not'
                        ' restate a requirement status'
                        USING ERRCODE = '42501';
                END IF;
                IF NEW.status NOT IN ('confirmed', 'rejected') THEN
                    RAISE EXCEPTION
                        'a project member may only confirm or reject'
                        ' a requirement'
                        USING ERRCODE = '42501';
                END IF;
                IF NEW.confirmed_by_user_id IS DISTINCT FROM
                      OLD.confirmed_by_user_id
                   AND NEW.confirmed_by_user_id IS DISTINCT FROM
                      auth.uid() THEN
                    RAISE EXCEPTION
                        'the confirming user of a requirement cannot'
                        ' be forged'
                        USING ERRCODE = '42501';
                END IF;
                NEW.confirmed_by_user_id := auth.uid();
                NEW.confirmed_at := now();
                NEW.updated_at := now();
            END IF;
            RETURN NEW;
        END
    $$""",
    "open_questions": """CREATE OR REPLACE FUNCTION portal_rls.guard_open_questions_client_update()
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
                   OR NEW.area_id IS DISTINCT FROM OLD.area_id
                   OR NEW.slot_id IS DISTINCT FROM OLD.slot_id
                   OR NEW.question IS DISTINCT FROM OLD.question
                   OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                    RAISE EXCEPTION
                        'a project member may change only the'
                        ' confirmation columns of an open question'
                        USING ERRCODE = '42501';
                END IF;
                IF NOT (
                       (OLD.status = 'open'
                        AND NEW.status IN ('open', 'answered', 'dismissed'))
                       OR (OLD.status = 'answered'
                           AND NEW.status = 'answered')
                   ) THEN
                    RAISE EXCEPTION
                        'a project member may only answer or dismiss an'
                        ' open question, or edit an answer'
                        USING ERRCODE = '42501';
                END IF;
                IF NEW.confirmed_by_user_id IS DISTINCT FROM
                      OLD.confirmed_by_user_id
                   AND NEW.confirmed_by_user_id IS DISTINCT FROM
                      auth.uid() THEN
                    RAISE EXCEPTION
                        'the confirming user of an open question'
                        ' cannot be forged'
                        USING ERRCODE = '42501';
                END IF;
                NEW.confirmed_by_user_id := auth.uid();
                NEW.confirmed_at := now();
                NEW.updated_at := now();
            END IF;
            RETURN NEW;
        END
    $$""",
}

# The signatures, as GRANT and REVOKE spell them.
_TRIGGER_SIGNATURES = (
    "portal_rls.guard_requirements_client_update()",
    "portal_rls.guard_open_questions_client_update()",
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


def _policies() -> dict[str, tuple[PolicySpec, ...]]:
    """Build the policy matrix this module owns.

    Returns:
        Every table's policies, keyed by table name — the documented
        discovery rows of ``ARCHITECTURE.md`` §4: member read and
        analyst writes everywhere, a project member's read on
        requirements, evidence and open questions, a project member's
        confirmation-only update on requirements and open questions,
        and nothing at all for a project member on findings.
    """
    full_access = {
        "requirements": (
            PolicySpec("requirements_member_select", "SELECT",
                       _member("organisation_id"), None),
            PolicySpec("requirements_analyst_insert", "INSERT",
                       None, _role_in("organisation_id", _ANALYST)),
            PolicySpec("requirements_analyst_update", "UPDATE",
                       _role_in("organisation_id", _ANALYST),
                       _role_in("organisation_id", _ANALYST)),
            PolicySpec("requirements_analyst_delete", "DELETE",
                       _role_in("organisation_id", _ANALYST), None),
            PolicySpec("requirements_project_member_select", "SELECT",
                       _project_member("organisation_id", "project_id"),
                       None),
            PolicySpec("requirements_project_member_update", "UPDATE",
                       _project_member("organisation_id", "project_id"),
                       _project_member("organisation_id", "project_id")),
        ),
        "requirement_evidence": (
            PolicySpec("requirement_evidence_member_select", "SELECT",
                       _member("organisation_id"), None),
            PolicySpec("requirement_evidence_analyst_insert", "INSERT",
                       None, _role_in("organisation_id", _ANALYST)),
            PolicySpec("requirement_evidence_analyst_update", "UPDATE",
                       _role_in("organisation_id", _ANALYST),
                       _role_in("organisation_id", _ANALYST)),
            PolicySpec("requirement_evidence_analyst_delete", "DELETE",
                       _role_in("organisation_id", _ANALYST), None),
            PolicySpec(
                "requirement_evidence_project_member_select", "SELECT",
                _project_member("organisation_id", "project_id"), None),
        ),
        "open_questions": (
            PolicySpec("open_questions_member_select", "SELECT",
                       _member("organisation_id"), None),
            PolicySpec("open_questions_analyst_insert", "INSERT",
                       None, _role_in("organisation_id", _ANALYST)),
            PolicySpec("open_questions_analyst_update", "UPDATE",
                       _role_in("organisation_id", _ANALYST),
                       _role_in("organisation_id", _ANALYST)),
            PolicySpec("open_questions_analyst_delete", "DELETE",
                       _role_in("organisation_id", _ANALYST), None),
            PolicySpec("open_questions_project_member_select", "SELECT",
                       _project_member("organisation_id", "project_id"),
                       None),
            PolicySpec("open_questions_project_member_update", "UPDATE",
                       _project_member("organisation_id", "project_id"),
                       _project_member("organisation_id", "project_id")),
        ),
        "findings": (
            PolicySpec("findings_member_select", "SELECT",
                       _member("organisation_id"), None),
            PolicySpec("findings_analyst_insert", "INSERT",
                       None, _role_in("organisation_id", _ANALYST)),
            PolicySpec("findings_analyst_update", "UPDATE",
                       _role_in("organisation_id", _ANALYST),
                       _role_in("organisation_id", _ANALYST)),
            PolicySpec("findings_analyst_delete", "DELETE",
                       _role_in("organisation_id", _ANALYST), None),
        ),
    }
    return full_access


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


def trigger_function_statements() -> tuple[str, ...]:
    """Return the statements that install the guard trigger functions.

    Returns:
        The idempotent creates for the two trigger functions and their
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
        f' portal_rls.{_function_name(table)}()',
    )


def _function_name(table: str) -> str:
    """Return the guard function's bare name for one table.

    Args:
        table: The guarded table's name.

    Returns:
        The function name, unqualified.
    """
    return {
        "requirements": "guard_requirements_client_update",
        "open_questions": "guard_open_questions_client_update",
    }[table]


def apply(connection: Connection) -> None:
    """Apply the module's SQL, idempotently, to one connection.

    On any non-PostgreSQL dialect — SQLite has no row-level security —
    this is a documented no-op that changes nothing. The four tables
    belong to migration 0003; before that revision exists, none of them
    do, and this module applies nothing — the registry's other modules
    have already failed them closed.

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

    The 0003 downgrade: the guard triggers and their functions go, the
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
