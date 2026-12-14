"""The foundation policy module: provision, then fail every table closed.

This module owns the foundation group of tenant tables — the six WO-04
creates — and what must be true of them before any table-specific policy
exists (WO-04 S2 adds those, each in its own module):

* the Supabase-compatible context — the ``authenticated`` and ``anon``
  roles and the ``auth`` schema with an ``auth.uid()`` — provisioned on
  vanilla Postgres, guarded so hosted Supabase, which already owns these
  objects, is never overwritten;
* a REVOKE of every privilege from ``anon``, ``authenticated`` and
  ``PUBLIC`` — Supabase's default privileges grant the client roles
  everything on new ``public`` tables, ``TRUNCATE`` included, and
  ``TRUNCATE`` is not subject to row-level security — then ``ENABLE ROW
  LEVEL SECURITY`` and ``FORCE ROW LEVEL SECURITY`` on every foundation
  table that exists at the time it runs.

The result is fail-closed: with no grant to ``authenticated`` and no
policies, no role sees any row — exactly the state S1 must leave the
database in, so no migration step leaves a table unprotected.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection

# The tables this module is responsible for — the foundation group only.
# Later orders add their tables in their own modules and their own
# registry line; they never edit this file.
TABLES = (
    "organisations",
    "org_members",
    "clients",
    "projects",
    "project_members",
    "audit_events",
)

# The Supabase client roles (supabase.com, "Authenticated and
# unauthenticated roles"): created NOLOGIN on vanilla Postgres, already
# present on hosted Supabase.
_CLIENT_ROLES = ("authenticated", "anon")

# The subject-claim shim, created only on vanilla Postgres. The real
# Supabase function is owned by ``supabase_auth_admin``; a
# ``CREATE OR REPLACE`` from the migration role aborts the migration
# there, so the function is created only when absent
# (``to_regprocedure('auth.uid()') IS NULL``) and never replaced.
# ``current_setting(..., true)`` yields NULL when the claim is unset, so
# an unclaimed session matches no policy: fail-closed by construction.
_AUTH_UID_DEFINITION = """
CREATE FUNCTION auth.uid() RETURNS uuid
    LANGUAGE sql STABLE
    AS $$ SELECT NULLIF(
        current_setting('request.jwt.claim.sub', true), '')::uuid $$
"""


def table_statements(table: str) -> tuple[str, ...]:
    """Return the fail-closed statements for one of this module's tables.

    Args:
        table: The table name, one of ``TABLES``.

    Returns:
        The REVOKE, ENABLE and FORCE statements, in execution order.
        Together they leave the table readable by no role at all until a
        policy module grants to ``authenticated`` and adds policies.
    """
    return (
        f'REVOKE ALL ON TABLE public."{table}"'
        " FROM anon, authenticated, PUBLIC",
        f'ALTER TABLE public."{table}" ENABLE ROW LEVEL SECURITY',
        f'ALTER TABLE public."{table}" FORCE ROW LEVEL SECURITY',
    )


def apply(connection: Connection) -> None:
    """Provision the context, then fail every existing foundation table closed.

    Idempotent, and PostgreSQL-only: on any other dialect — SQLite has no
    row-level security — this is a documented no-op that changes nothing.

    Args:
        connection: The connection the migration or bootstrap runs on.
    """
    if connection.dialect.name != "postgresql":
        return
    _provision_roles(connection)
    _provision_auth_schema(connection)
    _provision_auth_uid(connection)
    _grant_auth_access(connection)
    existing = _public_tables(connection)
    for table in TABLES:
        if table not in existing:
            # A later migration's table does not exist yet when an
            # earlier migration replays; skipping it is correct because
            # that later migration applies this package itself.
            continue
        for statement in table_statements(table):
            connection.execute(text(statement))


def _grant_auth_access(connection: Connection) -> None:
    """Let the ``authenticated`` role reach ``auth.uid()``.

    A freshly created schema grants other roles nothing — without this,
    every S2 policy running as ``authenticated`` dies with ``permission
    denied for schema auth``. On hosted Supabase the schema and function
    belong to ``supabase_auth_admin`` and already carry these grants, and
    a grant from the migration role would fail for want of ownership, so
    each grant runs only when the privilege is missing.

    Args:
        connection: The migration's connection.
    """
    has_usage = connection.execute(text(
        "SELECT has_schema_privilege('authenticated', 'auth', 'USAGE')"
    )).scalar_one()
    if not has_usage:
        connection.execute(text("GRANT USAGE ON SCHEMA auth TO authenticated"))
    function_exists = connection.execute(text(
        "SELECT to_regprocedure('auth.uid()') IS NOT NULL"
    )).scalar_one()
    if function_exists:
        has_execute = connection.execute(text(
            "SELECT has_function_privilege("
            " 'authenticated', 'auth.uid()', 'EXECUTE')"
        )).scalar_one()
        if not has_execute:
            connection.execute(text(
                "GRANT EXECUTE ON FUNCTION auth.uid() TO authenticated"
            ))


def _provision_roles(connection: Connection) -> None:
    """Create the Supabase client roles only when missing.

    Args:
        connection: The migration's connection.
    """
    rows = connection.execute(
        text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:names)"),
        {"names": list(_CLIENT_ROLES)},
    )
    present = {row[0] for row in rows}
    for role in _CLIENT_ROLES:
        if role not in present:
            connection.execute(text(f'CREATE ROLE "{role}" NOLOGIN'))


def _provision_auth_schema(connection: Connection) -> None:
    """Create the ``auth`` schema only when it does not exist.

    ``CREATE SCHEMA IF NOT EXISTS`` still demands database ``CREATE``
    privilege before the ``IF NOT EXISTS`` is evaluated, so the existence
    is checked in ``pg_namespace`` first and the statement runs only on a
    genuinely missing schema — a least-privilege migration role that
    already sees an existing ``auth`` needs no such privilege.

    Args:
        connection: The migration's connection.
    """
    present = connection.execute(
        text("SELECT 1 FROM pg_namespace WHERE nspname = 'auth'")
    ).first()
    if present is None:
        connection.execute(text("CREATE SCHEMA auth"))


def _provision_auth_uid(connection: Connection) -> None:
    """Create the ``auth.uid()`` shim only when absent, never replace it.

    Args:
        connection: The migration's connection.
    """
    absent = connection.execute(
        text("SELECT to_regprocedure('auth.uid()') IS NULL")
    ).scalar_one()
    if absent:
        connection.execute(text(_AUTH_UID_DEFINITION))


def _public_tables(connection: Connection) -> set[str]:
    """Return the ordinary tables that exist in ``public`` right now.

    Args:
        connection: The migration's connection.

    Returns:
        The names of all existing relations of kind ``r`` in the public
        schema, through ``pg_class`` and ``pg_namespace``.
    """
    rows = connection.execute(
        text(
            "SELECT c.relname FROM pg_class c"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'public' AND c.relkind = 'r'"
        )
    )
    return {row[0] for row in rows}
