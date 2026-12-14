"""Contract tests for WO-04, the database core (Slice S1).

``test_ac_1``, ``test_ac_6`` and ``test_ac_7`` mirror the acceptance
criteria of ``BUILD-ORDER.md`` §WO-04 one for one, at the exact node ids
the contract names. ``test_ac_6_postgres`` carries the Postgres-only half
of AC-6 (per-step RLS verification, the ``auth.uid()`` shim and the
hosted-Supabase sentinel) and skips itself on the SQLite leg — so
``test_ac_6`` itself passes on both. The tests after the criteria pin
what they imply: the six tables work as an ORM mapping, and ``apply_rls``
is a documented no-op on SQLite.

The application imports sit inside the test functions on purpose: each
criterion names its own missing thing, and the red run must show each
test failing for its own reason, not the suite dying at collection. The
bootstrap is imported at module level only because the Postgres variant's
skipif needs it at decoration time.
"""

from __future__ import annotations

import ast
import os
import uuid
from pathlib import Path

import conftest as the_bootstrap
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import UniqueConstraint, create_engine, select, text
from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy.engine import make_url
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from alembic import command

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
ALEMBIC_INI = BACKEND / "alembic.ini"
VERSIONS_DIR = BACKEND / "alembic" / "versions"

TENANT_TABLES = {
    "organisations",
    "org_members",
    "clients",
    "projects",
    "project_members",
    "audit_events",
}
# The six tables WO-04 itself creates. Later orders may add more tenant
# tables to the metadata; the assertions below must not break when they
# do — coverage of the newcomers is enforced through the policy registry
# (declared_tables), not through this constant.
FOUNDATION_TABLES = set(TENANT_TABLES)
# The published allowlist: tables that carry no organisation_id column.
# ``organisations`` is the tenant root — its primary key *is* the
# organisation identifier — and ``alembic_version`` is Alembic's own book
# keeping, not application data.
ORGANISATION_ID_ALLOWLIST = {"alembic_version", "organisations"}

PROJECT_STATUSES = (
    "draft", "invited", "in_progress", "discovery_complete",
    "in_review", "approved", "handed_over", "archived",
)

# Recognisable fixture values for the hosted-Supabase stand-in functions.
SENTINEL_UUID = "00000000-00c0-4000-8000-00000000ff1e"
EXTERNAL_UUID = "00000000-00c0-4000-8000-00000000e17e"


def _alembic_config(url: str) -> Config:
    """Return an Alembic configuration pinned to one database URL.

    Args:
        url: The URL the migrations run against.

    Returns:
        The configuration, with the URL passed through the
        configuration's ``attributes`` — the route that carries any
        character, ``%`` included, where the ini parser behind
        ``sqlalchemy.url`` would reject a percent-encoded password.
    """
    config = Config(str(ALEMBIC_INI))
    config.attributes["sqlalchemy_url"] = url
    return config


def _table_names(url: str) -> set[str]:
    """Return every table name in the database at *url*.

    Args:
        url: The database to inspect.

    Returns:
        The names of all tables, through SQLAlchemy's inspector, on any
        dialect.
    """
    engine = create_engine(url)
    try:
        return set(sqlalchemy_inspect(engine).get_table_names())
    finally:
        engine.dispose()


def _scalar(url: str, statement: str, **params: object) -> object:
    """Run one statement and return the single scalar it yields.

    Args:
        url: The database to query.
        statement: The SQL to run.
        params: Bound parameters for the statement.

    Returns:
        The first column of the first row; ``None`` for no rows.
    """
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return connection.execute(text(statement), params).scalar()
    finally:
        engine.dispose()


def _rls_flags(url: str, table: str) -> tuple[bool, bool] | None:
    """Return the row-security catalog flags of one table.

    Args:
        url: The Postgres database to query.
        table: The table name in the ``public`` schema.

    Returns:
        ``(relrowsecurity, relforcerowsecurity)`` from ``pg_class``, or
        ``None`` when the table does not exist.
    """
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT c.relrowsecurity, c.relforcerowsecurity"
                    " FROM pg_class c"
                    " JOIN pg_namespace n ON n.oid = c.relnamespace"
                    " WHERE n.nspname = 'public' AND c.relname = :table"
                ),
                {"table": table},
            ).first()
    finally:
        engine.dispose()
    if row is None:
        return None
    return bool(row[0]), bool(row[1])


def test_ac_1() -> None:
    """AC-1: one explicit tenancy model, fail-closed in the policy source.

    One ``Base`` and one ``TenantBase`` exist; every table in the metadata
    outside the published allowlist carries a non-null, indexed
    ``organisation_id`` foreign key to ``organisations.id``; the six
    foundation tables are all present; and every table the metadata holds
    is declared by a registered policy module — ``organisations``
    included — with a REVOKE from every client role, an ENABLE and a
    FORCE statement.
    """
    from app.models import Base, TenantBase

    tables = set(Base.metadata.tables)
    assert tables >= FOUNDATION_TABLES, (
        "the metadata must hold the six foundation tables,"
        f" missing: {sorted(FOUNDATION_TABLES - tables)}"
    )

    # every table outside the allowlist carries the tenancy column,
    # referencing the tenant root (and, where the design says so, its own
    # parent table through a composite same-organisation key)
    for name in sorted(tables - ORGANISATION_ID_ALLOWLIST):
        table = Base.metadata.tables[name]
        assert "organisation_id" in table.columns, (
            f"{name} has no organisation_id column"
        )
        column = table.columns["organisation_id"]
        assert not column.nullable, f"{name}.organisation_id is nullable"
        assert column.foreign_keys, f"{name}.organisation_id is not a foreign key"
        referenced = {fk.column.table.name for fk in column.foreign_keys}
        assert "organisations" in referenced, (
            f"{name}.organisation_id does not reference organisations.id"
            f" (references {referenced})"
        )
        assert any(
            "organisation_id" in index.columns for index in table.indexes
        ), f"{name}.organisation_id is not indexed"

    # tenancy travels with every reference: parents carry a composite
    # unique (organisation_id, id) and children reference it with a
    # composite foreign key, so no row can point at another
    # organisation's row even though FK checks bypass row-level security
    composite_references = {
        "projects": ("clients", ("organisation_id", "client_id")),
        "project_members": ("projects", ("organisation_id", "project_id")),
        "audit_events": ("projects", ("organisation_id", "project_id")),
    }
    for name, (parent, columns) in composite_references.items():
        table = Base.metadata.tables[name]
        parent_table = Base.metadata.tables[parent]
        assert any(
            [column.name for column in constraint.columns] == list(columns)
            and [fk.column.name for fk in constraint.elements]
            == ["organisation_id", "id"]
            for constraint in table.foreign_key_constraints
        ), f"{name} lacks the composite same-organisation key onto {parent}"
        assert any(
            constraint.columns.keys() == ["organisation_id", "id"]
            for constraint in parent_table.constraints
            if isinstance(constraint, UniqueConstraint)
        ), f"{parent} lacks the (organisation_id, id) unique the children reference"

    # the tenant root: organisations.id IS the organisation identifier,
    # so the root carries no redundant self-reference
    organisations = Base.metadata.tables["organisations"]
    assert "organisation_id" not in organisations.columns
    assert organisations.primary_key.columns.keys() == ["id"]

    # TenantBase is the one mixin the tenant tables inherit
    from app.models import AuditEvent, Client, OrgMember, Project, ProjectMember

    for model in (OrgMember, Client, Project, ProjectMember, AuditEvent):
        assert issubclass(model, TenantBase), (
            f"{model.__name__} does not inherit TenantBase"
        )

    # the policy registry: the foundation module declares the foundation
    # group, and every table in the metadata is declared by exactly the
    # registered modules — a table no module declares has no fail-closed
    # statements, and a module declaring a missing table is stale
    from app.core import rls
    from app.core.rls import foundation

    assert set(foundation.TABLES) == FOUNDATION_TABLES, (
        "the foundation module must declare exactly the foundation group,"
        f" declared: {sorted(foundation.TABLES)}"
    )
    assert foundation in rls.RLS_MODULES, (
        "the foundation policy module is not registered in RLS_MODULES"
    )
    assert rls.declared_tables() == tables, (
        "every table in the metadata must be declared by a registered"
        f" policy module; undeclared: {sorted(tables - rls.declared_tables())},"
        f" stale: {sorted(rls.declared_tables() - tables)}"
    )
    for name in sorted(tables):
        statements = rls.fail_closed_statements(name)
        assert statements == (
            f'REVOKE ALL ON TABLE public."{name}"'
            " FROM anon, authenticated, PUBLIC",
            f'ALTER TABLE public."{name}" ENABLE ROW LEVEL SECURITY',
            f'ALTER TABLE public."{name}" FORCE ROW LEVEL SECURITY',
        ), f"the fail-closed statements for {name} are wrong: {statements}"


def _creates_tenant_table(source: str, tenant_tables: set[str]) -> bool:
    """Return whether a migration source calls ``op.create_table`` on a tenant table.

    Parses the file rather than matching text, so formatting — the table
    name on its own line, single or double quotes — cannot hide a
    created table from the check.

    Args:
        source: The migration module's source text.
        tenant_tables: The tenant table names to look for, derived from
            the ORM metadata by the caller.

    Returns:
        True when any ``create_table`` call's first argument names a
        tenant table.
    """
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "create_table"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value in tenant_tables
        ):
            return True
    return False


def _upgrade_calls_apply_rls(source: str) -> bool:
    """Return whether a migration's ``upgrade()`` really calls ``apply_rls``.

    Parsed, not text-matched: a commented-out ``# apply_rls(...)`` line
    must not satisfy the check.

    Args:
        source: The migration module's source text.

    Returns:
        True when the ``upgrade`` function's body contains a call to
        ``apply_rls``.
    """
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "upgrade":
            for inner in ast.walk(node):
                if (
                    isinstance(inner, ast.Call)
                    and isinstance(inner.func, (ast.Name, ast.Attribute))
                    and (
                        getattr(inner.func, "id", None) == "apply_rls"
                        or getattr(inner.func, "attr", None) == "apply_rls"
                    )
                ):
                    return True
    return False


def test_ac_6(tmp_path: Path) -> None:
    """AC-6's dialect-independent half.

    One head, apply_rls in every table-creating migration, and the full
    SQLite cycle.

    The chain has exactly one head; every migration that creates a tenant
    table calls ``apply_rls`` in its ``upgrade``; and SQLite migrates
    empty → head → base → head again. This test passes on both legs; the
    Postgres-only proofs (RLS at every step, the ``auth.uid()`` shim, the
    hosted-Supabase sentinel) live in ``test_ac_6_postgres``.
    """
    from app.models import Base

    tenant_tables = set(Base.metadata.tables) - {"alembic_version"}

    config = _alembic_config("sqlite://")
    script = ScriptDirectory.from_config(config)
    heads = script.get_heads()
    assert len(heads) == 1, f"the migration chain must have one head, got {heads}"

    # source-level: a migration that creates a tenant table applies the
    # policy package in the same upgrade
    revision_files = sorted(VERSIONS_DIR.glob("*.py"))
    assert revision_files, "no migration revisions found"
    for revision_file in revision_files:
        source = revision_file.read_text(encoding="utf-8")
        if _creates_tenant_table(source, tenant_tables):
            assert _upgrade_calls_apply_rls(source), (
                f"{revision_file.name} creates a tenant table without"
                " calling apply_rls in upgrade()"
            )

    # SQLite: the whole cycle, twice over to prove idempotency
    sqlite_url = f"sqlite:///{tmp_path / 'wo04_cycle.db'}"
    sqlite_config = _alembic_config(sqlite_url)
    command.upgrade(sqlite_config, "head")
    assert _table_names(sqlite_url) == tenant_tables | {"alembic_version"}
    command.downgrade(sqlite_config, "base")
    assert _table_names(sqlite_url) == {"alembic_version"}
    command.upgrade(sqlite_config, "head")
    assert _table_names(sqlite_url) == tenant_tables | {"alembic_version"}


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="Postgres migration proof needs PORTAL_TEST_DATABASE_URL",
)
def test_ac_6_postgres() -> None:
    """AC-6's Postgres half: RLS at every step, the shim, foreign owners.

    Each revision is applied one by one, with every tenant table present
    at each step verified enabled and forced through ``pg_class`` and
    holding no privileges at all for ``anon`` or ``authenticated``; the
    first pass provisions an ``auth.uid()`` the ``authenticated`` role
    can actually call; a privilege planted by hand is revoked by
    ``apply_rls`` itself; and an ``auth.uid()`` owned by another role —
    the hosted-Supabase situation, schema ownership included — survives
    a migration untouched, for a test-planted sentinel and for a
    genuinely external owner alike. The test leaves the database at
    head, with the vanilla shim and no planted roles, whatever happened
    inside it.
    """
    from app.models import Base

    tenant_tables = set(Base.metadata.tables) - {"alembic_version"}
    url = the_bootstrap.TEST_DATABASE_URL
    config = _alembic_config(url)
    script = ScriptDirectory.from_config(config)
    try:
        command.downgrade(config, "base")  # a known start, run after run
        # ... and the fresh-database preconditions: nothing planted by an
        # earlier run, no shim of our own, so "the first pass provisions
        # it" holds (an externally owned auth.uid() is left untouched)
        _reclaim_auth_schema(url, "wo04_sentinel_owner")
        _reclaim_auth_schema(url, "wo04_external_owner")

        # step through each revision, one by one, base to head
        revisions = list(reversed(list(script.walk_revisions())))
        existing: set[str] = set()
        for revision in revisions:
            command.upgrade(config, revision.revision)
            existing = {
                name
                for name in tenant_tables
                if _rls_flags(url, name) is not None
            }
            for table in sorted(existing):
                flags = _rls_flags(url, table)
                assert flags == (True, True), (
                    f"{table} at revision {revision.revision}:"
                    f" relrowsecurity/relforcerowsecurity = {flags}"
                )
                for client_role in ("anon", "authenticated"):
                    holds = _scalar(
                        url,
                        "SELECT has_table_privilege("
                        f":role, 'public.{table}',"
                        " 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')",
                        role=client_role,
                    )
                    assert holds is False, (
                        f"{client_role} retains table privileges on"
                        f" {table} at revision {revision.revision}"
                    )
        assert existing == tenant_tables, (
            "after the head revision every tenant table must exist"
            f", found {sorted(existing)}"
        )

        # the first pass created the auth.uid() shim (it was absent)
        shim_owner = _scalar(
            url,
            "SELECT pg_get_userbyid(p.proowner) FROM pg_proc p"
            " WHERE p.oid = 'auth.uid()'::regprocedure",
        )
        assert shim_owner is not None, "apply_rls did not provision auth.uid()"
        shim_definition = str(_scalar(
            url,
            "SELECT pg_get_functiondef('auth.uid()'::regprocedure)",
        ))
        assert "request.jwt.claim.sub" in shim_definition

        # the authenticated role can call it: NULL without a claim —
        # fail-closed — and the claim's uuid with one
        assert _authenticated_uid(url, None) is None
        claim = uuid.uuid4()
        assert _authenticated_uid(url, claim) == claim

        # a privilege planted by hand — the Supabase default-privilege
        # situation — is revoked by apply_rls itself, on every table it
        # covers, not only on the ones that never had it
        from app.core.rls import apply_rls

        engine = create_engine(url)
        try:
            with engine.begin() as connection:
                for table in sorted(tenant_tables):
                    connection.execute(text(
                        f"GRANT SELECT, TRUNCATE ON TABLE public.{table}"
                        " TO authenticated"
                    ))
                apply_rls(connection)
            with engine.connect() as connection:
                for table in sorted(tenant_tables):
                    holds = connection.execute(
                        text("SELECT has_table_privilege("
                             "'authenticated', :table,"
                             " 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')"),
                        {"table": f"public.{table}"},
                    ).scalar_one()
                    assert holds is False, (
                        f"apply_rls left authenticated with privileges"
                        f" on {table}"
                    )
        finally:
            engine.dispose()

        # downgrade to base, plant a sentinel that owns the auth schema
        # and its uid() (the hosted-Supabase situation), and upgrade
        # again: the migration must succeed and must not have replaced
        # the function or transferred anything back
        command.downgrade(config, "base")
        assert not (
            tenant_tables & _table_names(url)
        ), "tenant tables survived a downgrade to base"
        _plant_foreign_auth_uid(url, "wo04_sentinel_owner", SENTINEL_UUID)
        command.upgrade(config, "head")
        sentinel_definition = str(_scalar(
            url,
            "SELECT pg_get_functiondef('auth.uid()'::regprocedure)",
        ))
        assert SENTINEL_UUID in sentinel_definition, (
            "apply_rls replaced an existing auth.uid() — on hosted"
            " Supabase that aborts the migration"
        )
        sentinel_owner = _scalar(
            url,
            "SELECT pg_get_userbyid(p.proowner) FROM pg_proc p"
            " WHERE p.oid = 'auth.uid()'::regprocedure",
        )
        assert sentinel_owner == "wo04_sentinel_owner", (
            f"the sentinel auth.uid() changed owner: {sentinel_owner}"
        )
        # ... and the authenticated role can still call it, through the
        # usage the sentinel granted, exactly as on hosted Supabase
        assert _authenticated_uid(url, None) == uuid.UUID(SENTINEL_UUID)

        # the external-owner variant: a role this test did NOT plant by
        # that name — the local Supabase CLI's supabase_auth_admin
        # situation. Reclaim the sentinel, plant the external owner,
        # upgrade head: it survives untouched too, and reclaiming it by
        # name is what cleans it up afterwards.
        _reclaim_auth_schema(url, "wo04_sentinel_owner")
        command.downgrade(config, "base")
        _plant_foreign_auth_uid(url, "wo04_external_owner", EXTERNAL_UUID)
        command.upgrade(config, "head")
        external_definition = str(_scalar(
            url,
            "SELECT pg_get_functiondef('auth.uid()'::regprocedure)",
        ))
        assert EXTERNAL_UUID in external_definition, (
            "apply_rls replaced an externally owned auth.uid()"
        )
        external_owner = _scalar(
            url,
            "SELECT pg_get_userbyid(p.proowner) FROM pg_proc p"
            " WHERE p.oid = 'auth.uid()'::regprocedure",
        )
        assert external_owner == "wo04_external_owner", (
            f"the external auth.uid() changed owner: {external_owner}"
        )
    finally:
        # leave the shared database at head, with the vanilla shim and
        # no planted role, whatever happened above. The downgrade is
        # what makes the upgrade real: the body's last act may already
        # have reached head, in which case an upgrade alone would be a
        # no-op and the shim the reclaim just dropped would stay dropped.
        _reclaim_auth_schema(url, "wo04_sentinel_owner")
        _reclaim_auth_schema(url, "wo04_external_owner")
        command.downgrade(config, "base")
        command.upgrade(config, "head")


def _authenticated_uid(url: str, claim: uuid.UUID | None) -> object:
    """Call ``auth.uid()`` as the ``authenticated`` role.

    Args:
        url: The Postgres database to query.
        claim: The subject claim to set locally, or ``None`` for none.

    Returns:
        Whatever ``auth.uid()`` returns under that role and claim.
    """
    engine = create_engine(url)
    try:
        with engine.connect() as connection, connection.begin():
            connection.execute(text("SET LOCAL ROLE authenticated"))
            if claim is not None:
                connection.execute(
                    text("SELECT set_config("
                         " 'request.jwt.claim.sub', :claim, true)"),
                    {"claim": str(claim)},
                )
            return connection.execute(
                text("SELECT auth.uid()")).scalar()
    finally:
        engine.dispose()


def _reclaim_auth_schema(url: str, planted_role: str) -> None:
    """Undo what a planted foreign owner touched, and only that.

    Hands the ``auth`` schema back to the migration role when the
    planted role owns it, drops ``auth.uid()`` when the migration role
    owns it (the vanilla shim included, so the next upgrade provisions a
    fresh one), revokes the planted role's privileges and drops the
    role. An owner that is neither the migration role nor the planted
    one — a genuinely external ``supabase_auth_admin``, say — is left
    exactly as found, and a database without the ``auth`` schema at all
    costs nothing but the role cleanup.

    The role name is interpolated, not bound: PostgreSQL takes no
    parameters in ``DO`` bodies, and the name is a constant this module
    controls.

    Args:
        url: The Postgres database to reclaim.
        planted_role: The role this test planted as a foreign owner.
    """
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(text(
                f"DO $$ DECLARE owner text;"
                f" BEGIN"
                f"  SELECT pg_get_userbyid(nspowner) INTO owner"
                f"   FROM pg_namespace WHERE nspname = 'auth';"
                f"  IF owner = '{planted_role}' THEN"
                f"   EXECUTE format('ALTER SCHEMA auth OWNER TO %I',"
                f"    current_user);"
                f"  END IF;"
                f" END $$"
            ))
            ours = connection.execute(text(
                "SELECT pg_get_userbyid(nspowner) = current_user"
                " FROM pg_namespace WHERE nspname = 'auth'"
            )).scalar()
            if ours:
                connection.execute(
                    text("DROP FUNCTION IF EXISTS auth.uid()"))
            connection.execute(text(
                f"DO $$ BEGIN"
                f"  IF EXISTS (SELECT 1 FROM pg_roles"
                f"   WHERE rolname = '{planted_role}') THEN"
                f"   IF EXISTS (SELECT 1 FROM pg_namespace"
                f"    WHERE nspname = 'auth') THEN"
                f"    EXECUTE format('REVOKE ALL ON SCHEMA auth FROM %I',"
                f"     '{planted_role}');"
                f"   END IF;"
                f"   EXECUTE format('DROP ROLE %I', '{planted_role}');"
                f"  END IF;"
                f" END $$"
            ))
    finally:
        engine.dispose()


def _plant_foreign_auth_uid(url: str, role: str, marker: str) -> None:
    """Install the hosted-Supabase situation under a chosen role name.

    Schema and function are owned by a non-migration role that already
    granted what ``authenticated`` needs.

    On hosted Supabase the ``auth`` schema and ``auth.uid()`` belong to
    ``supabase_auth_admin``: a ``CREATE OR REPLACE`` from the migration
    user aborts the migration, and so would a grant from it — only
    guarded, skip-when-present statements survive there.

    The role name and marker are interpolated, not bound: utility
    statements and dollar-quoted bodies take no server parameters, and
    both values are constants this module controls.

    Args:
        url: The Postgres database to install the owner into.
        role: The role to make the foreign owner.
        marker: A uuid constant the planted function returns, so its
            survival is provable.
    """
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(text(
                f"DO $$ BEGIN"
                f" IF NOT EXISTS (SELECT 1 FROM pg_roles"
                f"  WHERE rolname = '{role}') THEN"
                f"  EXECUTE format('CREATE ROLE %I NOLOGIN', '{role}');"
                f" END IF; END $$"
            ))
            connection.execute(text(
                f'ALTER SCHEMA auth OWNER TO "{role}"'
            ))
            connection.execute(text("DROP FUNCTION IF EXISTS auth.uid()"))
            connection.execute(text(f'SET ROLE "{role}"'))
            # what Supabase itself already granted: without USAGE here,
            # no policy of the authenticated role could call auth.uid()
            connection.execute(text(
                "GRANT USAGE ON SCHEMA auth TO authenticated"
            ))
            connection.execute(text(
                "CREATE FUNCTION auth.uid() RETURNS uuid"
                " LANGUAGE sql STABLE"
                f" AS $$ SELECT '{marker}'::uuid $$"
            ))
            connection.execute(text("RESET ROLE"))
    finally:
        engine.dispose()


def test_ac_7() -> None:
    """AC-7: the bootstrap never touches anything but a throwaway database.

    The guard refuses Postgres URLs whose database name does not end in
    ``_test`` or ``_ci`` (case-sensitively, with or without query
    parameters, and an empty name too), refuses unknown schemes and
    non-throwaway SQLite files, accepts the safe spellings, the
    GitHub-Actions empty string falls back to SQLite without crashing,
    and ``conftest.py`` is the single writer of ``PORTAL_DATABASE_URL``
    across the test sources.
    """
    import conftest

    # unsafe Postgres URLs: refused before any connection is made, each
    # refusal naming the naming rule
    unsafe_postgres = (
        "postgresql://postgres@localhost:5432/postgres",
        "postgresql://postgres@localhost:5432/onboarding_prod",
        "postgresql://postgres@localhost:5432/postgres_test_backup",
        "postgresql://postgres@localhost:5432/",
        "postgresql://postgres@localhost:5432",
        "postgresql://postgres@localhost:5432/Portal_Test",
        "postgresql://postgres@localhost:5432/PORTAL_CI",
    )
    for url in unsafe_postgres:
        with pytest.raises(conftest.UnsafeTestDatabaseError) as info:
            conftest.assert_safe_test_database_url(url)
        assert "_test" in str(info.value) or "_ci" in str(info.value), (
            f"the refusal for {url} does not name the naming rule: {info.value}"
        )

    # a Postgres driver other than psycopg 3, and other schemes entirely
    for url in (
        "postgresql+psycopg2://postgres@localhost:5432/portal_test",
        "mysql://root@localhost:5432/portal_test",
    ):
        with pytest.raises(conftest.UnsafeTestDatabaseError):
            conftest.assert_safe_test_database_url(url)

    # query parameters that redirect the connection away from the name
    # this guard just approved: psycopg turns each one into a connect
    # kwarg, so ?dbname=postgres opens the live default database under a
    # _test name, and ?service= loads a whole foreign connection
    for url in (
        "postgresql://postgres@localhost:5432/fake_test?dbname=postgres",
        "postgresql://postgres@localhost:5432/portal_test?dbname=",
        "postgresql://postgres@localhost:5432/portal_test?service=prod",
        "postgresql://postgres@localhost:5432/portal_test?SERVICEFILE=prod",
    ):
        with pytest.raises(conftest.UnsafeTestDatabaseError, match=r"dbname|service"):
            conftest.assert_safe_test_database_url(url)

    # a URL that does not parse is refused as such, not leaked as a
    # sqlalchemy error
    with pytest.raises(
        conftest.UnsafeTestDatabaseError, match="does not parse"
    ):
        conftest.assert_safe_test_database_url("not a database url")

    # unsafe SQLite targets: a real dev file, relative or absolute
    with pytest.raises(conftest.UnsafeTestDatabaseError):
        conftest.assert_safe_test_database_url("sqlite:///dev.db")
    with pytest.raises(conftest.UnsafeTestDatabaseError):
        conftest.assert_safe_test_database_url(
            f"sqlite:///{Path.home() / 'portal_test.db'}"
        )

    # safe URLs: accepted, normalised to the psycopg 3 driver
    from app.core.database import normalize_database_url

    assert conftest.assert_safe_test_database_url(
        "postgresql://postgres@localhost:5432/postgres_ci?sslmode=disable"
    ) == "postgresql+psycopg://postgres@localhost:5432/postgres_ci?sslmode=disable"
    assert conftest.assert_safe_test_database_url(
        "postgres://postgres@localhost:5432/portal_test"
    ) == "postgresql+psycopg://postgres@localhost:5432/portal_test"
    assert conftest.assert_safe_test_database_url(
        "postgresql+psycopg://postgres@localhost:5432/portal_test"
    ) == "postgresql+psycopg://postgres@localhost:5432/portal_test"
    assert conftest.assert_safe_test_database_url("sqlite://") == "sqlite://"
    assert conftest.assert_safe_test_database_url(
        "sqlite:///:memory:"
    ) == "sqlite:///:memory:"

    # the normalisation helper is the same rule without the test policy
    assert normalize_database_url(
        "postgresql://postgres@localhost/postgres_ci"
    ) == "postgresql+psycopg://postgres@localhost/postgres_ci"
    assert normalize_database_url("sqlite:///dev.db") == "sqlite:///dev.db"

    # a passworded URL survives both functions without redaction: str()
    # on a parsed URL renders the password as ***, and the suite would
    # run against a corrupted credential. The value is assembled so no
    # credential-shaped literal sits in this public repository.
    secret = "d" + "ummy-test-password"
    passworded = f"postgresql://postgres:{secret}@localhost:5432/portal_test"
    guarded = conftest.assert_safe_test_database_url(passworded)
    assert "***" not in guarded
    assert make_url(guarded).password == secret
    assert normalize_database_url(passworded) == guarded

    # the GitHub Actions sqlite leg passes "" — that means SQLite, and it
    # must neither crash nor be read as a Postgres URL
    assert conftest._resolve_test_database_url(
        {"PORTAL_TEST_DATABASE_URL": ""}
    ) == conftest.SQLITE_TEST_URL
    assert conftest._resolve_test_database_url(
        {"PORTAL_TEST_DATABASE_URL": "   "}
    ) == conftest.SQLITE_TEST_URL
    assert conftest._resolve_test_database_url(
        {"PORTAL_TEST_DATABASE_URL":
         "postgresql://postgres@localhost:5432/portal_test"}
    ) == "postgresql+psycopg://postgres@localhost:5432/portal_test"
    with pytest.raises(conftest.UnsafeTestDatabaseError):
        conftest._resolve_test_database_url(
            {"PORTAL_TEST_DATABASE_URL":
             "postgresql://postgres@localhost:5432/portal"}
        )
    # padded whitespace is stripped, never read as part of the name
    assert conftest._resolve_test_database_url(
        {"PORTAL_TEST_DATABASE_URL":
         "  postgresql://postgres@localhost:5432/portal_test  "}
    ) == "postgresql+psycopg://postgres@localhost:5432/portal_test"

    # an alembic configuration carries any character, percent-encoded
    # passwords included: the ini parser behind sqlalchemy.url would
    # reject exactly those
    percent_url = (
        "postgresql+psycopg://postgres:p%40ss@localhost:5432/portal_test"
    )
    percent_config = _alembic_config(percent_url)
    assert percent_config.attributes["sqlalchemy_url"] == percent_url

    # conftest ran before this module was imported: the database setting
    # was written once, by conftest, with the resolved URL
    assert os.environ.get("PORTAL_DATABASE_URL") == conftest.TEST_DATABASE_URL

    # and it is the only writer: no other test source writes the setting
    offenders = _writers_of_database_setting(BACKEND / "tests")
    assert not offenders, (
        f"test modules writing PORTAL_DATABASE_URL directly: {offenders}"
    )


def _writers_of_database_setting(tests_dir: Path) -> list[str]:
    """Return every non-root-conftest test source that writes the database setting.

    Only the bootstrap conftest at the root of *tests_dir* is exempt; a
    conftest in a subdirectory is a test module like any other.

    Args:
        tests_dir: The directory holding the test sources, searched
            recursively.

    Returns:
        The relative paths of every offending module, empty when the
        root conftest is the only writer.
    """
    offenders: list[str] = []
    for module in sorted(tests_dir.rglob("*.py")):
        if module.relative_to(tests_dir) == Path("conftest.py"):
            continue
        tree = ast.parse(module.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if _names_database_setting(node):
                offenders.append(str(module.relative_to(tests_dir)))
                break
    return offenders


def _names_database_setting(node: ast.AST) -> bool:
    """Return whether *node* writes ``PORTAL_DATABASE_URL``.

    Args:
        node: Any syntax node.

    Returns:
        True for an environment write that targets the setting: a
        subscript assignment, a ``del`` of one, an augmented dict
        assignment (``os.environ |= {...}``); a ``setenv`` /
        ``setdefault`` / ``putenv`` / ``delenv`` / ``pop`` call naming it
        positionally or through the ``name`` keyword (bound or bare
        imported); or any call — ``update``, ``patch.dict`` — one of
        whose dict arguments or keyword names carries it.
    """
    setting = "PORTAL_DATABASE_URL"
    assigns_setting = False
    if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        assigns_setting = any(
            isinstance(target, ast.Subscript)
            and isinstance(target.slice, ast.Constant)
            and target.slice.value == setting
            for target in targets
        )
        # os.environ |= {"PORTAL_DATABASE_URL": ...}
        assigns_setting = assigns_setting or (
            isinstance(node, ast.AugAssign)
            and isinstance(node.value, ast.Dict)
            and any(
                isinstance(key, ast.Constant) and key.value == setting
                for key in node.value.keys
            )
        )
    if isinstance(node, ast.Delete):
        assigns_setting = assigns_setting or any(
            isinstance(target, ast.Subscript)
            and isinstance(target.slice, ast.Constant)
            and target.slice.value == setting
            for target in node.targets
        )
    if not isinstance(node, ast.Call):
        return assigns_setting
    setter_attrs = ("setenv", "setdefault", "putenv", "delenv", "pop")
    positional = (
        node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == setting
    )
    by_keyword = any(
        keyword.arg == "name"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value == setting
        for keyword in node.keywords
    )
    named_call = (
        isinstance(node.func, ast.Attribute) and node.func.attr in setter_attrs
    ) or (isinstance(node.func, ast.Name) and node.func.id == "putenv")
    if named_call and (positional or by_keyword):
        return True
    # update({...}), patch.dict(os.environ, {...}), update(name=...)
    dict_arg = any(
        isinstance(arg, ast.Dict)
        and any(
            isinstance(key, ast.Constant) and key.value == setting
            for key in arg.keys
        )
        for arg in node.args
    )
    keyword_value = any(
        keyword.arg and keyword.arg == setting
        for keyword in node.keywords
    )
    return assigns_setting or dict_arg or keyword_value


def test_models_round_trip_and_constraints_on_sqlite(tmp_path: Path) -> None:
    """The six tables map, default and constrain as designed.

    A full organisation → member → client → project → project member →
    audit event chain round-trips through the ORM on SQLite; timestamps
    come back timezone-aware in UTC and comparable with ``utcnow()``;
    the closed enumerations and the uniqueness rules refuse what they
    must.
    """
    import datetime

    from app.models import (
        AuditEvent,
        Base,
        Client,
        Organisation,
        OrgMember,
        Project,
        ProjectMember,
    )
    from app.models.base import utcnow

    engine = create_engine(f"sqlite:///{tmp_path / 'wo04_models_test.db'}")
    Base.metadata.create_all(engine)
    try:
        organisation_id, owner_id, client_user_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        client_id = uuid.uuid4()
        project_id = uuid.uuid4()
        with Session(engine) as session:
            session.add(Organisation(
                id=organisation_id, name="Northwind", slug="northwind"))
            session.add(OrgMember(
                id=uuid.uuid4(), organisation_id=organisation_id,
                user_id=owner_id, role="owner"))
            session.add(Client(
                id=client_id, organisation_id=organisation_id,
                name="Contoso", contact_email=None))
            session.add(Project(
                id=project_id, organisation_id=organisation_id,
                client_id=client_id,
                title="Discovery interview", description=None))
            session.add(ProjectMember(
                id=uuid.uuid4(), organisation_id=organisation_id,
                project_id=project_id, user_id=client_user_id))
            session.add(AuditEvent(
                id=uuid.uuid4(), organisation_id=organisation_id,
                project_id=project_id, actor_user_id=owner_id,
                action="project.created", object_type="project",
                object_id=str(project_id)))
            session.commit()

        with Session(engine) as session:
            organisation = session.get(Organisation, organisation_id)
            assert organisation is not None
            assert organisation.created_at is not None
            assert organisation.updated_at is not None
            # aware in UTC on the way out, even on SQLite, and so
            # comparable with an aware now
            assert organisation.created_at.tzinfo == datetime.UTC
            assert organisation.created_at <= utcnow()
            assert organisation.updated_at <= utcnow()
            member = session.scalars(select(OrgMember)).one()
            assert member.role == "owner"
            assert member.status == "active"  # the default
            project = session.scalars(select(Project)).one()
            assert project.status == "draft"  # the default
            assert project.status in PROJECT_STATUSES
            project_member = session.scalars(select(ProjectMember)).one()
            assert project_member.role == "client"  # the default
            assert project_member.status == "active"
            event = session.scalars(select(AuditEvent)).one()
            assert event.details == {}  # the default
            assert event.created_at.tzinfo == datetime.UTC
            assert event.created_at <= utcnow()

        # the closed enumerations refuse anything else
        with pytest.raises(IntegrityError), Session(engine) as session:
            session.add(OrgMember(
                id=uuid.uuid4(), organisation_id=organisation_id,
                user_id=uuid.uuid4(), role="supervisor"))
            session.commit()

        # the membership is unique per organisation and user
        with pytest.raises(IntegrityError), Session(engine) as session:
            session.add(OrgMember(
                id=uuid.uuid4(), organisation_id=organisation_id,
                user_id=owner_id, role="viewer"))
            session.commit()

        # the project status is a closed set — every foreign key points
        # at a seeded row, so the CHECK is the only constraint that can
        # reject this insert
        with pytest.raises(IntegrityError), Session(engine) as session:
            session.add(Project(
                id=uuid.uuid4(), organisation_id=organisation_id,
                client_id=client_id, title="Bad state",
                status="launched"))
            session.commit()
    finally:
        engine.dispose()


def test_apply_rls_is_a_documented_noop_on_sqlite(tmp_path: Path) -> None:
    """``apply_rls`` does nothing and fails nothing on SQLite.

    SQLite has no row-level security; the package is the same on both
    legs and must not raise when the dialect is not PostgreSQL.
    """
    from app.core.rls import apply_rls
    from app.models import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'wo04_noop_test.db'}")
    Base.metadata.create_all(engine)
    try:
        with engine.begin() as connection:
            apply_rls(connection)  # documented no-op, not an error
        assert set(sqlalchemy_inspect(engine).get_table_names()) == (
            set(Base.metadata.tables)
        )
    finally:
        engine.dispose()


def test_tenant_foreign_keys_on_sqlite(tmp_path: Path) -> None:
    """Composite foreign keys refuse cross-organisation references.

    Foreign-key checks run below row-level security, so the schema itself
    is the last line against one organisation's rows pointing at
    another's: a project for another organisation's client, a membership
    of another organisation's project, an audit event for it — each is
    refused. An audit event with no project at all stays legal: MATCH
    SIMPLE skips the pair when any column is NULL.
    """
    from sqlalchemy import event

    from app.models import Base, Client, Organisation, Project, ProjectMember

    engine = create_engine(f"sqlite:///{tmp_path / 'wo04_fk_test.db'}")

    @event.listens_for(engine, "connect")
    def _enforce_foreign_keys(
            dbapi_connection: DBAPIConnection,
            _record: object) -> None:
        """Turn SQLite's foreign-key enforcement on for every connection."""
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    try:
        org_a, org_b = uuid.uuid4(), uuid.uuid4()
        client_b, project_b = uuid.uuid4(), uuid.uuid4()
        with Session(engine) as session:
            # flushed one dependency level at a time: the unit of work
            # orders INSERTs across tables only through ORM
            # relationships, which these models deliberately do not
            # define, and immediate FK checks honour no promise about
            # unordered batches
            session.add(Organisation(id=org_a, name="Alpha", slug="alpha"))
            session.add(Organisation(id=org_b, name="Beta", slug="beta"))
            session.flush()
            session.add(Client(
                id=client_b, organisation_id=org_b, name="Beta client"))
            session.flush()
            session.add(Project(
                id=project_b, organisation_id=org_b, client_id=client_b,
                title="Beta project"))
            session.commit()

        # a project of org A naming org B's client
        with pytest.raises(IntegrityError), Session(engine) as session:
            session.add(Project(
                id=uuid.uuid4(), organisation_id=org_a, client_id=client_b,
                title="Stowaway"))
            session.commit()

        # a membership of org A pointing at org B's project — the row a
        # stolen-client attack needs and RLS cannot see
        with pytest.raises(IntegrityError), Session(engine) as session:
            session.add(ProjectMember(
                id=uuid.uuid4(), organisation_id=org_a,
                project_id=project_b, user_id=uuid.uuid4()))
            session.commit()

        from app.models import AuditEvent

        with pytest.raises(IntegrityError), Session(engine) as session:
            session.add(AuditEvent(
                id=uuid.uuid4(), organisation_id=org_a,
                project_id=project_b, action="project.touched",
                object_type="project", object_id=str(project_b)))
            session.commit()

        # an org-level audit event, no project: legal on both dialects
        with Session(engine) as session:
            session.add(AuditEvent(
                id=uuid.uuid4(), organisation_id=org_a,
                project_id=None, actor_user_id=None,
                action="org.bootstrapped", object_type="organisation",
                object_id=str(org_a)))
            session.commit()
    finally:
        engine.dispose()


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="cross-organisation foreign-key proof needs a Postgres database",
)
def test_tenant_foreign_keys_on_postgres() -> None:
    """The composite foreign keys refuse cross-organisation references on Postgres.

    The same proof as the SQLite twin, where the attack is most real:
    a write as the table owner — below row-level security — cannot link
    org A to org B's rows, and an org-level audit event with no project
    stays legal. The whole seed runs in one transaction that rolls back,
    so the shared database keeps no residue.
    """
    url = the_bootstrap.TEST_DATABASE_URL
    config = _alembic_config(url)
    command.upgrade(config, "head")
    engine = create_engine(url)
    try:
        org_a, org_b = uuid.uuid4(), uuid.uuid4()
        client_b, project_b = uuid.uuid4(), uuid.uuid4()
        with engine.connect() as connection:
            transaction = connection.begin()
            connection.execute(text(
                "INSERT INTO organisations"
                " (id, name, slug, created_at, updated_at)"
                " VALUES (:a, 'Alpha', :sa, now(), now()),"
                " (:b, 'Beta', :sb, now(), now())"
            ), {"a": org_a, "sa": f"alpha-{org_a.hex[:8]}",
                "b": org_b, "sb": f"beta-{org_b.hex[:8]}"})
            connection.execute(text(
                "INSERT INTO clients"
                " (id, organisation_id, name, created_at, updated_at)"
                " VALUES (:c, :o, 'Beta client', now(), now())"
            ), {"c": client_b, "o": org_b})
            connection.execute(text(
                "INSERT INTO projects"
                " (id, organisation_id, client_id, title, status,"
                "  created_at, updated_at)"
                " VALUES (:p, :o, :c, 'Beta project', 'draft', now(), now())"
            ), {"p": project_b, "o": org_b, "c": client_b})

            for statement, params in (
                ("INSERT INTO projects"
                 " (id, organisation_id, client_id, title, status,"
                 "  created_at, updated_at)"
                 " VALUES (:i, :o, :c, 'Stowaway', 'draft', now(), now())",
                 {"i": uuid.uuid4(), "o": org_a, "c": client_b}),
                ("INSERT INTO project_members"
                 " (id, organisation_id, project_id, user_id, role,"
                 "  status, created_at, updated_at)"
                 " VALUES (:i, :o, :p, :u, 'client', 'active',"
                 "  now(), now())",
                 {"i": uuid.uuid4(), "o": org_a, "p": project_b,
                  "u": uuid.uuid4()}),
                ("INSERT INTO audit_events"
                 " (id, organisation_id, project_id, action,"
                 "  object_type, object_id, details, created_at)"
                 " VALUES (:i, :o, :p, 'project.touched', 'project',"
                 "  :oid, '{}', now())",
                 {"i": uuid.uuid4(), "o": org_a, "p": project_b,
                  "oid": str(project_b)}),
            ):
                nested = connection.begin_nested()
                try:
                    connection.execute(text(statement), params)
                except IntegrityError:
                    nested.rollback()
                else:
                    nested.rollback()
                    transaction.rollback()
                    raise AssertionError(
                        "a cross-organisation reference was accepted:"
                        f" {statement.splitlines()[0]}"
                    )

            # an org-level audit event, no project: legal
            connection.execute(text(
                "INSERT INTO audit_events"
                " (id, organisation_id, project_id, action,"
                "  object_type, object_id, details, created_at)"
                " VALUES (:i, :o, NULL, 'org.bootstrapped',"
                "  'organisation', :oid, '{}', now())"
            ), {"i": uuid.uuid4(), "o": org_a, "oid": str(org_a)})
            transaction.rollback()  # the seed never lands
    finally:
        engine.dispose()
