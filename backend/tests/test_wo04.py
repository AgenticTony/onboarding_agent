"""Contract tests for WO-04, the database core (Slices S1 and S2).

``test_ac_1`` … ``test_ac_8`` mirror the acceptance criteria of
``BUILD-ORDER.md`` §WO-04 one for one, at the exact node ids the
contract names. The Postgres-only halves (``test_ac_3_postgres``,
``test_ac_6_postgres``, and the trap tests ``test_ac_4`` /
``test_ac_5``) skip themselves on the SQLite leg — so their base tests
pass on both — while the Postgres leg runs every one of them and
refuses any skip at all (AC-8's JUnit guard). The tests after the
criteria pin what they imply: the six tables work as an ORM mapping,
composite foreign keys refuse cross-organisation references on both
dialects, and ``apply_rls`` is a documented no-op on SQLite.

The application imports sit inside the test functions on purpose: each
criterion names its own missing thing, and the red run must show each
test failing for its own reason, not the suite dying at collection. The
bootstrap is imported at module level only because the Postgres
variants' skipif needs it at decoration time.
"""

from __future__ import annotations

import ast
import dataclasses
import os
import re
import subprocess
import sys
import textwrap
import uuid
from collections.abc import Callable
from pathlib import Path

import conftest as the_bootstrap
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import UniqueConstraint, create_engine, select, text
from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy.engine import make_url
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.exc import DBAPIError, IntegrityError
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
# keeping, not application data, and ``rate_limit_buckets`` (WO-07) is the
# sliding-window limiter's state, written before a principal exists and
# belonging to no tenant.
ORGANISATION_ID_ALLOWLIST = {
    "alembic_version", "organisations", "rate_limit_buckets"}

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


def _references_name(source: str, name: str) -> bool:
    """Return whether a module's code references *name* at all.

    Parsed, not text-matched: a mention inside a docstring or a string
    literal is not a reference, and a comment is not either.

    Args:
        source: The module's source text.
        name: The identifier to look for, bare or as an attribute.

    Returns:
        True when any expression in the module names it.
    """
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name) and node.id == name:
            return True
        if isinstance(node, ast.Attribute) and node.attr == name:
            return True
    return False


def _sessionmaker_constructions(source: str) -> dict[str, int]:
    """Return the names a module assigns ``sessionmaker(...)`` calls to.

    Args:
        source: The module's source text.

    Returns:
        A mapping of assigned name to construction count; only plain
        ``name = sessionmaker(...)`` assignments count.
    """
    constructions: dict[str, int] = {}
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "sessionmaker"
        ):
            target = node.targets[0].id
            constructions[target] = constructions.get(target, 0) + 1
    return constructions


def _create_engine_calls_outside_functions(source: str) -> list[int]:
    """Return the line numbers of ``create_engine`` calls outside functions.

    Args:
        source: The module's source text.

    Returns:
        Lines of every ``create_engine`` call at module level — a module
        that builds an engine while it imports also connects to a
        database it was never given.
    """
    tree = ast.parse(source)
    outside: list[int] = []

    def _visit(node: ast.AST, in_function: bool) -> None:
        for child in ast.iter_child_nodes(node):
            inside = in_function or isinstance(
                child, (ast.FunctionDef, ast.AsyncFunctionDef)
            )
            if (
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Name)
                and child.func.id == "create_engine"
                and not in_function
            ):
                outside.append(child.lineno)
            _visit(child, inside)

    _visit(tree, False)
    return outside


def test_ac_2(tmp_path: Path) -> None:
    """AC-2: two session factories, request identity inside the transaction.

    Source level: ``app/core/database.py`` is the only module under
    ``backend/app`` that so much as names ``sessionmaker``, it
    constructs exactly two factories — ``SessionLocal`` and
    ``RequestSessionLocal`` — and every ``create_engine`` call sits
    inside a function, so no engine exists at import time. It is also
    the only module that *writes* the subject claim: the policy package
    may read ``request.jwt.claim.sub`` (the ``auth.uid()`` shim does),
    but only the request factory's ``after_begin`` ever sets it — always
    together with ``SET LOCAL ROLE authenticated``.

    Behaviour: the factories follow a configured URL, SQLite
    connections made through them enforce foreign keys, a request
    session works with and without a subject on any dialect, and a
    subject that is not a ``uuid.UUID`` is refused rather than parsed.
    """
    from app.core import database

    app_root = BACKEND / "app"

    # only database.py touches sessionmaker, and it builds exactly the
    # two factories the contract names — no third can appear silently
    referencing = [
        str(path.relative_to(BACKEND))
        for path in sorted(app_root.rglob("*.py"))
        if _references_name(path.read_text(encoding="utf-8"), "sessionmaker")
    ]
    assert referencing == ["app/core/database.py"], (
        f"modules naming sessionmaker outside database.py: {referencing}"
    )
    source = (app_root / "core" / "database.py").read_text(encoding="utf-8")
    factories = _sessionmaker_constructions(source)
    assert sorted(factories) == ["RequestSessionLocal", "SessionLocal"], (
        "database.py must construct exactly the two factories, got:"
        f" {dict(factories)}"
    )
    assert not _create_engine_calls_outside_functions(source), (
        "database.py builds an engine at module level: no connection and"
        " no settings read may happen at import time"
    )

    # the subject claim is named in exactly two modules: the writer and
    # the documented reader (the shim). The write — set_config — exists
    # in database.py alone
    naming_claim = sorted(
        str(path.relative_to(BACKEND))
        for path in sorted(app_root.rglob("*.py"))
        if "request.jwt.claim.sub" in path.read_text(encoding="utf-8")
    )
    assert naming_claim == [
        "app/core/database.py", "app/core/rls/foundation.py"
    ], f"unexpected modules naming the subject claim: {naming_claim}"
    for path in sorted(app_root.rglob("*.py")):
        module_source = path.read_text(encoding="utf-8")
        if "set_config" in module_source:
            assert str(path.relative_to(BACKEND)) == "app/core/database.py", (
                f"{path.relative_to(BACKEND)} writes a session claim:"
                " only the request factory may"
            )
    assert "set_config" in source
    assert "SET LOCAL ROLE authenticated" in source

    # behaviour: the factories follow a configured URL, offline, on any
    # dialect; the SQLite connect hook enforces foreign keys
    from app.models import Base, Organisation

    try:
        database.configure_database(f"sqlite:///{tmp_path / 'ac2_test.db'}")
        Base.metadata.create_all(database.get_engine())
        with database.get_engine().connect() as connection:
            assert connection.execute(
                text("PRAGMA foreign_keys")).scalar() == 1
        with database.SessionLocal() as session:
            session.add(Organisation(name="Alpha", slug=f"a{uuid.uuid4().hex}"))
            session.commit()
        with database.SessionLocal() as session:
            assert session.scalars(select(Organisation)).one().name == "Alpha"

        subject = uuid.uuid4()
        with database.open_request_session(subject) as session:
            assert session.scalars(select(Organisation)).one().name == "Alpha"
        with database.open_request_session(None) as session:
            assert session.scalars(select(Organisation)).one().name == "Alpha"
        # a subject that is not a UUID is refused, never parsed: identity
        # comes from the verified token (WO-05), not from a string
        for bad_subject in (str(subject), 42):
            with pytest.raises(TypeError), database.open_request_session(
                    bad_subject  # type: ignore[arg-type]
            ):
                pass
    finally:
        # whatever happened, the process points back at the suite's own
        # guarded database for every later test
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)

    # settings-only configuration: PORTAL_DATABASE_URL in the process
    # environment (which the bootstrap wrote from the suite's guarded
    # URL) and no configure_database call at all — both factories must
    # still run a real query, resolving the engine lazily on first use.
    # The request factory's transaction opens with SET LOCAL ROLE
    # authenticated, a role the migrations provision — and this test
    # runs before any of them in file order, so on the Postgres leg,
    # where the CI service container starts from an empty database,
    # the half of the proof that needs the role runs only after the
    # database is migrated. The service factory's query needs no role
    # and no table and stays independent of migration state.
    database.reset_engine()
    try:
        with database.SessionLocal() as service_session:
            assert service_session.execute(
                text("SELECT 1")).scalar() == 1
        if the_bootstrap.IS_POSTGRES:
            command.upgrade(
                _alembic_config(the_bootstrap.TEST_DATABASE_URL), "head")
        with database.open_request_session(None) as request_session:
            assert request_session.execute(
                text("SELECT 1")).scalar() == 1
    finally:
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)

    # a subject stuffed straight into session.info — bypassing the
    # binding helper — is refused with TypeError before any SQL runs,
    # on every dialect, not turned into a half-open transaction
    unbound_subject = database.RequestSessionLocal()
    unbound_subject.info["rls_sub"] = "not-a-uuid"
    try:
        with pytest.raises(TypeError):
            unbound_subject.execute(text("SELECT 1"))
    finally:
        unbound_subject.rollback()
        unbound_subject.close()


# The documented write roles per table (ARCHITECTURE.md §4): audit_events
# is the append-only exception — every organisation member inserts and
# reads, no role updates or deletes.
_ORG_WRITE_ROLES: dict[str, tuple[str, ...]] = {
    "organisations": ("owner", "admin"),
    "org_members": ("owner", "admin"),
    "clients": ("owner", "admin", "analyst"),
    "projects": ("owner", "admin", "analyst"),
    "project_members": ("owner", "admin", "analyst"),
}
_ALL_ORG_ROLES = ("owner", "admin", "analyst", "viewer")
# Every table privilege PostgreSQL grants; the member-policy module may
# name a subset of the four DML ones and nothing else.
_ALL_TABLE_PRIVILEGES = (
    "SELECT", "INSERT", "UPDATE", "DELETE",
    "TRUNCATE", "REFERENCES", "TRIGGER", "MAINTAIN",
)
# What authenticated holds on each tenant table once any revision that
# calls apply_rls has run: every table-creating migration applies the
# whole package — the registry is global — so the upgrade path carries
# exactly this matrix at every step. The fail-closed state (nothing at
# all) is what 0002's downgrade leaves, and the downgrade-path block of
# test_ac_6_postgres proves it does.
# The five tables authenticated may write; audit_events, the sixth, is
# append-only.
_DML_TABLES = (
    "organisations", "org_members", "clients", "projects",
    "project_members",
)
_ALLOWED_AUTHENTICATED_DML: dict[str, str] = dict.fromkeys(
    _DML_TABLES, "SELECT, INSERT, UPDATE, DELETE"
) | {"audit_events": "SELECT, INSERT"}


def _policy_modules() -> list[object]:
    """Return every registered policy module that declares policies.

    Later orders add their tables through their own modules and their
    own registry line; the live checks below verify every one of them
    the same way this order verifies its own six tables.

    Returns:
        The registered modules holding a ``POLICIES`` declaration.
    """
    from app.core import rls

    return [
        module for module in rls.RLS_MODULES
        if hasattr(module, "POLICIES")
    ]


def _authenticated_dml_by_table() -> dict[str, str]:
    """Return the documented DML grant per table, across the registry.

    The foundation six keep this order's pin — a module that changed
    one of those grants fails here — and every later module's tables
    are admitted exactly as that module declares them, so the live
    privilege matrix still has to match the documentation on both
    sides.

    Returns:
        The table-to-grant mapping every registered module declares.
    """
    from app.core import rls

    grants: dict[str, str] = {}
    for module in rls.RLS_MODULES:
        for table, grant in getattr(module, "DML_GRANTS", {}).items():
            if table in _ALLOWED_AUTHENTICATED_DML:
                assert grant == _ALLOWED_AUTHENTICATED_DML[table], (
                    f"the registered module for {table} drifted from"
                    f" the WO-04 documented grant: {grant!r}"
                )
            grants[table] = grant
    return grants


def _roles_in(expression: str) -> frozenset[str]:
    """Return which organisation-role literals an expression names.

    Args:
        expression: A policy USING or WITH CHECK expression.

    Returns:
        The set of role names the expression mentions as literals.
    """
    return frozenset(
        role for role in _ALL_ORG_ROLES if f"'{role}'" in expression
    )


def test_ac_3() -> None:
    """AC-3: one member-policy module, exact grants, documented policies.

    The registry gains exactly one line and the foundation module keeps
    fail-closed ownership. Every tenant table carries the
    organisation-member SELECT policy and its documented write policies
    (owner/admin for the organisation tables, owner/admin/analyst for
    the working tables, member insert-and-read for the append-only
    audit table); ``projects`` additionally carries the project-member
    SELECT — both organisation and project columns pinned — and no
    other table carries any project-member policy. Every policy targets
    ``authenticated``, nothing is granted to ``anon``, and no grant
    names ``ALL``, ``TRUNCATE``, ``REFERENCES``, ``TRIGGER`` or
    ``MAINTAIN``.
    """
    from app.core import rls
    from app.core.rls import foundation, member_policies
    from app.models import Base

    # the registry: one new line, foundation still the fail-closed owner
    assert member_policies in rls.RLS_MODULES, (
        "the member-policy module is not registered in RLS_MODULES"
    )
    assert rls.RLS_MODULES[0] is foundation, (
        "the foundation module must stay first: fail_closed_statements"
        " routes to the module that owns the table"
    )
    assert set(member_policies.TABLES) == set(foundation.TABLES), (
        "the member module attaches to the foundation tables and to"
        " nothing else"
    )
    assert rls.declared_tables() == set(Base.metadata.tables), (
        "the registry's declared tables must still cover the metadata"
    )
    for name in sorted(foundation.TABLES):
        assert rls.fail_closed_statements(name) == (
            foundation.table_statements(name)
        ), f"fail-closed routing changed for {name}"

    # the grants: exact DML per table, append-only for audit events
    expected_grants = dict.fromkeys(_ORG_WRITE_ROLES, "SELECT, INSERT, UPDATE, DELETE")
    expected_grants["audit_events"] = "SELECT, INSERT"
    assert expected_grants == member_policies.DML_GRANTS
    for grant in member_policies.DML_GRANTS.values():
        for forbidden in ("ALL", "TRUNCATE", "REFERENCES", "TRIGGER",
                          "MAINTAIN"):
            assert forbidden not in grant, grant

    # the policies per table, as documented
    for table in sorted(foundation.TABLES):
        specs = member_policies.POLICIES[table]
        names = [spec.name for spec in specs]
        assert len(names) == len(set(names)), (
            f"duplicate policy names on {table}: {names}"
        )
        by_command: dict[str, list[member_policies.PolicySpec]] = {}
        for spec in specs:
            by_command.setdefault(spec.command, []).append(spec)
            assert spec.using is not None or spec.with_check is not None, (
                f"{spec.name} has neither USING nor WITH CHECK"
            )
            if spec.command == "SELECT" or spec.command == "DELETE":
                assert spec.using is not None and spec.with_check is None, (
                    f"{spec.name}: {spec.command} takes USING only"
                )
            if spec.command == "INSERT":
                assert spec.with_check is not None and spec.using is None, (
                    f"{spec.name}: INSERT takes WITH CHECK only"
                )
            if spec.command == "UPDATE":
                assert spec.using is not None and spec.with_check is not None, (
                    f"{spec.name}: UPDATE takes both USING and WITH CHECK"
                )

        # the organisation-member SELECT policy, keyed on the tenant root
        # column: organisations.id, everything else organisation_id
        key = "id" if table == "organisations" else "organisation_id"
        member_selects = [
            spec for spec in by_command["SELECT"]
            if "portal_rls.active_org_role" in (spec.using or "")
        ]
        assert len(member_selects) == 1, (
            f"{table} needs exactly one organisation-member SELECT policy"
        )
        assert re.search(rf"\b{key}\b", member_selects[0].using or ""), (
            f"{table}'s member policy is not keyed on {key}:"
            f" {member_selects[0].using}"
        )

        if table == "audit_events":
            # append-only: members insert and read, nobody updates or
            # deletes (no policy, and no privilege either)
            assert sorted(by_command) == ["INSERT", "SELECT"], (
                f"audit_events policies: {sorted(by_command)}"
            )
            for spec in specs:
                expression = spec.using or spec.with_check or ""
                assert "portal_rls.active_org_role" in expression
        else:
            assert sorted(by_command) == [
                "DELETE", "INSERT", "SELECT", "UPDATE"
            ], f"{table} policy commands: {sorted(by_command)}"
            for write_command in ("INSERT", "UPDATE", "DELETE"):
                for spec in by_command[write_command]:
                    expression = spec.using or spec.with_check or ""
                    assert _roles_in(expression) == set(
                        _ORG_WRITE_ROLES[table]
                    ), (
                        f"{spec.name} grants {sorted(_roles_in(expression))},"
                        f" documented is {_ORG_WRITE_ROLES[table]}"
                    )

        # the project-member policy: projects only, both columns pinned
        project_member_policies = [
            spec for spec in specs
            if "is_active_project_member" in (spec.using or "")
            or "is_active_project_member" in (spec.with_check or "")
        ]
        if table == "projects":
            assert len(project_member_policies) == 1, (
                "projects needs exactly one project-member SELECT policy"
            )
            policy = project_member_policies[0]
            assert policy.command == "SELECT"
            assert re.search(r"\borganisation_id\b", policy.using or ""), (
                "the project-member policy must pin organisation_id:"
                f" {policy.using}"
            )
            assert re.search(r"\bid\b", policy.using or ""), (
                "the project-member policy must pin the project id:"
                f" {policy.using}"
            )
        else:
            assert not project_member_policies, (
                f"{table} carries a project-member policy: only projects"
                " may (every other table is deny-all for clients)"
            )

    # every rendered statement addresses authenticated only; anon and
    # PUBLIC appear in REVOKEs alone, and no schema USAGE reaches anon
    emitted: list[str] = list(member_policies.HELPER_FUNCTIONS)
    emitted += list(member_policies.helper_privilege_statements())
    for table in sorted(foundation.TABLES):
        emitted += list(member_policies.table_statements(table))
        emitted += list(member_policies.grant_statements(table))
        emitted += list(member_policies.policy_statements(table))
    assert any(
        "GRANT USAGE ON SCHEMA portal_rls TO authenticated" in statement
        for statement in emitted
    ), "authenticated is never let into the private schema"
    assert any(
        "GRANT USAGE ON SCHEMA public TO authenticated" in statement
        for statement in emitted
    ), (
        "authenticated is never let into the public schema: a public"
        " schema recreated by hand carries no initdb USAGE grant"
    )
    for statement in emitted:
        for line in statement.splitlines():
            if "anon" in line or "PUBLIC" in line:
                assert line.lstrip().upper().startswith("REVOKE"), (
                    f"a statement hands anon or PUBLIC something: {line!r}"
                )
        if "CREATE POLICY" in statement:
            assert " TO authenticated" in statement, statement
    # the helpers: definer functions, empty search_path, qualified names
    for definition in member_policies.HELPER_FUNCTIONS:
        assert "SECURITY DEFINER" in definition
        assert "SET search_path = ''" in definition
        assert "public." in definition
        assert "STABLE" in definition


def _rows(url: str, statement: str, **params: object) -> list[tuple]:
    """Run one statement and return every row it yields.

    Args:
        url: The database to query.
        statement: The SQL to run.
        params: Bound parameters for the statement.

    Returns:
        All rows, as tuples.
    """
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return list(connection.execute(text(statement), params))
    finally:
        engine.dispose()


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the live policy proof needs the Postgres leg",
)
def test_ac_3_postgres() -> None:
    """AC-3 live: the applied package matches the documented matrix.

    After ``upgrade head`` the catalog holds exactly the declared
    policies, every one ``TO authenticated``; the privilege matrix is
    exact for both client roles — ``anon`` holds nothing anywhere;
    ``authenticated`` enters ``portal_rls`` and executes its helpers
    while ``anon`` cannot; and the helpers are ``SECURITY DEFINER``
    functions with an empty ``search_path`` owned by a role that
    bypasses row-level security, the precondition that keeps them from
    recursing through the policies that call them.
    """
    from app.core import database, rls

    url = the_bootstrap.TEST_DATABASE_URL
    database.configure_database(url)
    command.upgrade(_alembic_config(url), "head")

    # exactly the declared policies, on exactly the declared tables,
    # every one TO authenticated — across every registered module
    by_table: dict[str, dict[str, tuple[str, frozenset[str]]]] = {}
    for tablename, policyname, cmd, roles in _rows(
        url,
        "SELECT tablename, policyname, cmd, roles"
        " FROM pg_policies WHERE schemaname = 'public'",
    ):
        by_table.setdefault(tablename, {})[policyname] = (
            cmd, frozenset(roles)
        )
    declared_policy_tables: set[str] = set()
    for module in _policy_modules():
        policies = module.POLICIES
        for table, specs in policies.items():
            declared_policy_tables.add(table)
            expected = {
                spec.name: (spec.command, frozenset({"authenticated"}))
                for spec in specs
            }
            assert by_table.get(table, {}) == expected, (
                f"{table}: applied policies differ from the declaration"
                f" of {getattr(module, '__name__', 'a registered module')}"
            )
    assert set(by_table) == declared_policy_tables, (
        "policies on unexpected tables:"
        f" {set(by_table) ^ declared_policy_tables}"
    )

    # the privilege matrix, exact in both directions, every declared
    # table across the registry
    for table, documented_grant in sorted(
            _authenticated_dml_by_table().items()):
        allowed = set(documented_grant.split(", "))
        for role in ("anon", "authenticated"):
            for privilege in _ALL_TABLE_PRIVILEGES:
                holds = _scalar(
                    url,
                    "SELECT has_table_privilege(:role, :table, :privilege)",
                    role=role, table=f"public.{table}", privilege=privilege,
                )
                if role == "anon":
                    assert holds is False, (
                        f"anon holds {privilege} on {table}"
                    )
                else:
                    assert holds is (privilege in allowed), (
                        f"authenticated on {table}: {privilege} holds"
                        f" {holds}, documented {sorted(allowed)}"
                    )

    # the private schema: authenticated walks in, anon does not, and
    # neither role executes the other's helpers
    assert _scalar(
        url, "SELECT has_schema_privilege('authenticated', 'portal_rls',"
             " 'USAGE')"
    ) is True
    assert _scalar(
        url, "SELECT has_schema_privilege('anon', 'portal_rls', 'USAGE')"
    ) is False
    for signature in (
        "portal_rls.active_org_role(uuid, uuid)",
        "portal_rls.is_active_project_member(uuid, uuid, uuid)",
        "portal_rls.guard_requirements_client_update()",
        "portal_rls.guard_open_questions_client_update()",
    ):
        assert _scalar(
            url, "SELECT has_function_privilege('authenticated', :f,"
                 " 'EXECUTE')", f=signature,
        ) is True
        assert _scalar(
            url, "SELECT has_function_privilege('anon', :f, 'EXECUTE')",
            f=signature,
        ) is False

    # Alembic's own bookkeeping table: forced under row-level security
    # with no policy at all, and no client role holds any privilege on
    # it — a hand-granted privilege (the Supabase default-privilege
    # situation) is levelled by apply_rls itself
    from app.core.rls import apply_rls

    for role in ("anon", "authenticated"):
        for privilege in _ALL_TABLE_PRIVILEGES:
            assert _scalar(
                url, "SELECT has_table_privilege(:role, :table, :privilege)",
                role=role, table="public.alembic_version",
                privilege=privilege,
            ) is False, f"{role} holds {privilege} on alembic_version"
    assert _rls_flags(url, "alembic_version") == (True, True), (
        "alembic_version is not enabled and forced under row-level"
        " security"
    )
    levelling = create_engine(url)
    try:
        with levelling.begin() as connection:
            connection.execute(text(
                "GRANT SELECT, TRUNCATE ON TABLE public.alembic_version"
                " TO authenticated"))
            apply_rls(connection)
        with levelling.connect() as connection:
            for privilege in _ALL_TABLE_PRIVILEGES:
                holds = connection.execute(
                    text("SELECT has_table_privilege("
                         "'authenticated', :table, :privilege)"),
                    {"table": "public.alembic_version",
                     "privilege": privilege},
                ).scalar_one()
                assert holds is False, (
                    f"apply_rls left authenticated with {privilege}"
                    " on alembic_version"
                )
    finally:
        levelling.dispose()

    # the helpers and the registered modules' trigger functions
    # themselves: definer, empty search_path, owned by a role that
    # bypasses row-level security (the no-recursion precondition under
    # FORCE ROW LEVEL SECURITY) — and nothing else in the schema
    helper_rows = _rows(
        url,
        "SELECT p.proname, p.prosecdef, p.proconfig,"
        " pg_get_userbyid(p.proowner), r.rolbypassrls"
        " FROM pg_proc p"
        " JOIN pg_roles r"
        "   ON r.rolname = pg_get_userbyid(p.proowner)"
        " WHERE p.pronamespace = 'portal_rls'::regnamespace",
    )
    expected_functions = {"active_org_role", "is_active_project_member"}
    for module in rls.RLS_MODULES:
        for definition in getattr(module, "TRIGGER_FUNCTIONS", {}).values():
            name = definition.split("FUNCTION ", 1)[1].split("(", 1)[0]
            expected_functions.add(name.rsplit(".", 1)[-1])
    assert {row[0] for row in helper_rows} == expected_functions, (
        "the private schema holds unexpected functions:"
        f" {sorted({row[0] for row in helper_rows} ^ expected_functions)}"
    )
    for proname, prosecdef, proconfig, _owner, bypass in helper_rows:
        assert prosecdef is True, f"{proname} is not SECURITY DEFINER"
        assert any(
            item.startswith("search_path=") for item in (proconfig or [])
        ), f"{proname} pins no search_path"
        assert bypass is True, (
            f"{proname}'s owner does not bypass row-level security:"
            " its membership reads would recurse through the policies"
        )


@dataclasses.dataclass(frozen=True)
class _TwoOrgWorld:
    """Every id the two-organisation RLS trap tests seed."""

    org_a: uuid.UUID
    org_b: uuid.UUID
    owner_a: uuid.UUID
    admin_a: uuid.UUID
    analyst_a: uuid.UUID
    viewer_a: uuid.UUID
    suspended_a: uuid.UUID
    owner_b: uuid.UUID
    client_a: uuid.UUID
    client_b: uuid.UUID
    project_a1: uuid.UUID
    project_a2: uuid.UUID
    project_b1: uuid.UUID
    client_user_a1: uuid.UUID
    suspended_client_a1: uuid.UUID
    client_user_b1: uuid.UUID


def _seed_two_org_world() -> _TwoOrgWorld:
    """Seed two organisations through the service factory.

    Flushed one dependency level at a time — the models intentionally
    carry no ORM relationships, so the unit of work orders nothing
    across tables — and committed, so the rows are visible to the
    request sessions the trap tests open against them.

    Returns:
        The seeded world's ids.
    """
    from app.core import database
    from app.models import (
        AuditEvent,
        Client,
        Organisation,
        OrgMember,
        Project,
        ProjectMember,
    )

    world = _TwoOrgWorld(
        org_a=uuid.uuid4(), org_b=uuid.uuid4(),
        owner_a=uuid.uuid4(), admin_a=uuid.uuid4(),
        analyst_a=uuid.uuid4(), viewer_a=uuid.uuid4(),
        suspended_a=uuid.uuid4(), owner_b=uuid.uuid4(),
        client_a=uuid.uuid4(), client_b=uuid.uuid4(),
        project_a1=uuid.uuid4(), project_a2=uuid.uuid4(),
        project_b1=uuid.uuid4(),
        client_user_a1=uuid.uuid4(), suspended_client_a1=uuid.uuid4(),
        client_user_b1=uuid.uuid4(),
    )
    with database.SessionLocal() as session:
        session.add(Organisation(
            id=world.org_a, name="Alpha", slug=f"alpha-{uuid.uuid4().hex}"))
        session.add(Organisation(
            id=world.org_b, name="Beta", slug=f"beta-{uuid.uuid4().hex}"))
        session.flush()
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=world.org_a,
            user_id=world.owner_a, role="owner"))
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=world.org_a,
            user_id=world.admin_a, role="admin"))
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=world.org_a,
            user_id=world.analyst_a, role="analyst"))
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=world.org_a,
            user_id=world.viewer_a, role="viewer"))
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=world.org_a,
            user_id=world.suspended_a, role="viewer", status="suspended"))
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=world.org_b,
            user_id=world.owner_b, role="owner"))
        session.add(Client(
            id=world.client_a, organisation_id=world.org_a,
            name="Alpha client"))
        session.add(Client(
            id=world.client_b, organisation_id=world.org_b,
            name="Beta client"))
        session.flush()
        session.add(Project(
            id=world.project_a1, organisation_id=world.org_a,
            client_id=world.client_a, title="Alpha one"))
        session.add(Project(
            id=world.project_a2, organisation_id=world.org_a,
            client_id=world.client_a, title="Alpha two"))
        session.add(Project(
            id=world.project_b1, organisation_id=world.org_b,
            client_id=world.client_b, title="Beta one"))
        session.flush()
        session.add(ProjectMember(
            id=uuid.uuid4(), organisation_id=world.org_a,
            project_id=world.project_a1, user_id=world.client_user_a1))
        session.add(ProjectMember(
            id=uuid.uuid4(), organisation_id=world.org_a,
            project_id=world.project_a1, user_id=world.suspended_client_a1,
            status="suspended"))
        session.add(ProjectMember(
            id=uuid.uuid4(), organisation_id=world.org_b,
            project_id=world.project_b1, user_id=world.client_user_b1))
        session.flush()
        session.add(AuditEvent(
            id=uuid.uuid4(), organisation_id=world.org_a,
            project_id=world.project_a1, actor_user_id=world.owner_a,
            action="trap.alpha.project", object_type="project",
            object_id=str(world.project_a1)))
        session.add(AuditEvent(
            id=uuid.uuid4(), organisation_id=world.org_a, project_id=None,
            actor_user_id=world.owner_a, action="trap.alpha.org",
            object_type="organisation", object_id=str(world.org_a)))
        session.add(AuditEvent(
            id=uuid.uuid4(), organisation_id=world.org_b,
            project_id=world.project_b1, actor_user_id=world.owner_b,
            action="trap.beta.project", object_type="project",
            object_id=str(world.project_b1)))
        session.commit()
    return world


def _purge_two_org_world(world: _TwoOrgWorld) -> None:
    """Delete everything the world seeded, and prove nothing remains.

    Args:
        world: The ids returned by ``_seed_two_org_world``.
    """
    from audit_scratch import purge_audit_events
    from sqlalchemy import delete

    from app.core import database
    from app.models import AuditEvent

    # the append-only guard refuses the delete otherwise: this is the
    # one way a test empties the audit table (tests/audit_scratch.py)
    purge_audit_events(delete(AuditEvent).where(
        AuditEvent.organisation_id.in_((world.org_a, world.org_b))))
    with database.SessionLocal() as session:
        session.execute(text(
            "DELETE FROM public.project_members"
            " WHERE organisation_id IN (:a, :b)"),
            {"a": world.org_a, "b": world.org_b})
        session.execute(text(
            "DELETE FROM public.projects"
            " WHERE organisation_id IN (:a, :b)"),
            {"a": world.org_a, "b": world.org_b})
        session.execute(text(
            "DELETE FROM public.clients"
            " WHERE organisation_id IN (:a, :b)"),
            {"a": world.org_a, "b": world.org_b})
        session.execute(text(
            "DELETE FROM public.org_members"
            " WHERE organisation_id IN (:a, :b)"),
            {"a": world.org_a, "b": world.org_b})
        session.execute(text(
            "DELETE FROM public.organisations WHERE id IN (:a, :b)"),
            {"a": world.org_a, "b": world.org_b})
        session.commit()
        # the shared leg database ends empty, not merely our rows gone:
        # every tenant table the metadata holds, this order's six and
        # every later order's alike
        from app.models import Base

        for table in sorted(set(Base.metadata.tables)):
            remaining = session.execute(text(
                f'SELECT count(*) FROM public."{table}"')).scalar_one()
            assert remaining == 0, (
                f"{table} still holds {remaining} row(s) after cleanup"
            )


def _upgrade_shared_database() -> None:
    """Point the process at the suite's database and migrate to head.

    The trap tests must prove today's policy source, not a warm
    database's memory of an older one: ``upgrade head`` is a no-op once
    the database is at head, so a policy edited out of the module would
    live on in the catalog. The member layer is therefore re-synced —
    dropped and re-applied, both idempotent — which leaves a correct
    database unchanged and a drifted one exactly like the source.
    """
    from app.core import database
    from app.core.rls import apply_rls, member_policies

    database.configure_database(the_bootstrap.TEST_DATABASE_URL)
    command.upgrade(
        _alembic_config(the_bootstrap.TEST_DATABASE_URL), "head")
    engine = database.get_engine()
    with engine.begin() as connection:
        member_policies.remove(connection)
        apply_rls(connection)


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the row-level-security trap tests are Postgres-only by"
           " design (ARCHITECTURE.md §13)",
)
def test_ac_4() -> None:
    """AC-4: every unscoped SELECT through the request factory is trapped.

    Two organisations seeded through the service factory; an unscoped
    ``SELECT`` on every tenant table through ``RequestSessionLocal``
    returns only the principal's organisation's rows — and zero rows
    everywhere without a principal, for a suspended member, or for an
    unknown subject. The same session keeps its role and subject in a
    second transaction, and a stale session-level claim planted on a
    pooled connection is overridden by the in-transaction one.
    """
    from app.core import database
    from app.models import (
        AuditEvent,
        Client,
        Organisation,
        OrgMember,
        Project,
        ProjectMember,
    )

    _upgrade_shared_database()
    world = _seed_two_org_world()
    try:
        # the organisation member sees their organisation, and only it,
        # on every table without one WHERE clause
        with database.open_request_session(world.owner_a) as session:
            assert {row.id for row in session.scalars(
                select(Organisation)).all()} == {world.org_a}
            assert {row.user_id for row in session.scalars(
                select(OrgMember)).all()} == {
                world.owner_a, world.admin_a, world.analyst_a,
                world.viewer_a, world.suspended_a,
            }
            assert {row.id for row in session.scalars(
                select(Client)).all()} == {world.client_a}
            assert {row.id for row in session.scalars(
                select(Project)).all()} == {
                world.project_a1, world.project_a2,
            }
            assert {row.user_id for row in session.scalars(
                select(ProjectMember)).all()} == {
                world.client_user_a1, world.suspended_client_a1,
            }
            assert {row.action for row in session.scalars(
                select(AuditEvent)).all()} == {
                "trap.alpha.project", "trap.alpha.org",
            }

        # no principal, a suspended member, an unknown subject: zero
        # rows on every table, every time
        for no_one in (None, world.suspended_a, uuid.uuid4()):
            with database.open_request_session(no_one) as session:
                for model in (Organisation, OrgMember, Client, Project,
                              ProjectMember, AuditEvent):
                    assert session.scalars(select(model)).all() == [], (
                        f"{model.__tablename__} leaked rows to {no_one!r}"
                    )

        # the identity holds for a second transaction on the same
        # session: after_begin fires at every transaction start, not
        # only the first
        with database.open_request_session(world.owner_a) as session:
            _assert_request_identity(session, world.owner_a)
            assert {row.id for row in session.scalars(
                select(Project)).all()} == {
                world.project_a1, world.project_a2,
            }
            session.commit()
            _assert_request_identity(session, world.owner_a)
            assert {row.id for row in session.scalars(
                select(Project)).all()} == {
                world.project_a1, world.project_a2,
            }

        # a stale session-level claim on a pooled connection cannot
        # outlive the transaction that opens on it: the request factory
        # writes the claim even when there is no subject, and the empty
        # value defeats whatever the connection still carries
        engine = database.get_engine()
        with engine.begin() as connection:
            connection.execute(text(
                "SELECT set_config('request.jwt.claim.sub', :claim, false)"),
                {"claim": str(world.owner_a)})
        try:
            with database.open_request_session(None) as session:
                for model in (Organisation, OrgMember, Client, Project,
                              ProjectMember, AuditEvent):
                    assert session.scalars(select(model)).all() == [], (
                        f"{model.__tablename__} leaked rows to a stale"
                        " session-level claim"
                    )
        finally:
            with engine.begin() as connection:
                connection.execute(text(
                    "SELECT set_config("
                    " 'request.jwt.claim.sub', '', false)"))
    finally:
        _purge_two_org_world(world)


def _assert_request_identity(session: Session, subject: uuid.UUID) -> None:
    """Assert the session's transaction runs as authenticated, as *subject*.

    Args:
        session: A request session inside an open transaction.
        subject: The subject the transaction must carry.
    """
    role, claim = session.execute(text(
        "SELECT current_user,"
        " current_setting('request.jwt.claim.sub', true)"
    )).one()
    assert role == "authenticated", (
        f"the request transaction runs as {role!r}, not 'authenticated'"
    )
    assert claim == str(subject), (
        f"the request transaction carries claim {claim!r}, not the"
        f" verified subject {subject}"
    )


def _request_session(subject: uuid.UUID | None) -> Session:
    """Open a raw request session bound to *subject*.

    Args:
        subject: The subject to bind, or ``None``.

    Returns:
        An uncommitted session the caller rolls back and closes.
    """
    from app.core import database

    return database.bind_request_subject(
        database.RequestSessionLocal(), subject)


def _is_privilege_violation(error: DBAPIError) -> bool:
    """Return whether *error* is a refused statement, not a wrong one.

    Args:
        error: The database error a refused statement raised.

    Returns:
        True for SQLSTATE 42501 — a privilege refusal or a row-level
        security violation — and for the messages those produce on this
        stack.
    """
    original = str(error.orig).lower()
    return (
        getattr(error.orig, "sqlstate", None) == "42501"
        or "row-level security" in original
        or "permission denied" in original
    )


def _refused(subject: uuid.UUID, action: Callable[[Session], object]) -> None:
    """Run one write *action* as *subject* and require it be refused.

    Args:
        subject: The principal to act as.
        action: A callable taking the session and issuing the write;
            whatever it stages is flushed, so an ``add`` alone is still
            an executed statement.
    """
    session = _request_session(subject)
    try:
        action(session)
        session.flush()
    except DBAPIError as error:
        assert _is_privilege_violation(error), (
            f"the write failed for the wrong reason: {error.orig}"
        )
    else:
        raise AssertionError(
            "the write was accepted for a principal it must be refused"
        )
    finally:
        session.rollback()
        session.close()


def _touches_no_rows(
        subject: uuid.UUID, statement: str, params: dict[str, object]) -> None:
    """Run one write as *subject* and require it change nothing.

    Args:
        subject: The principal to act as.
        statement: The UPDATE or DELETE to run.
        params: Bound parameters for the statement.
    """
    session = _request_session(subject)
    try:
        result = session.execute(text(statement), params)
        assert result.rowcount == 0, (
            f"the write touched {result.rowcount} row(s) it must not see"
        )
    finally:
        session.rollback()
        session.close()


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the role-isolation proof needs the Postgres leg",
)
def test_ac_5() -> None:
    """AC-5: role isolation — project members, organisation roles, append-only.

    An active project member sees exactly their project and nothing
    else anywhere, and every write is refused across all six tables; a
    suspended project member sees nothing, not even the project.
    Organisation members — owner, admin, analyst, viewer — see their
    whole organisation and no row of another, and a row carrying
    another organisation's id cannot be written: ``WITH CHECK`` refuses
    it. A viewer reads everything and writes nothing but audit events;
    an analyst writes the working tables but not the organisation ones;
    and the audit trail is append-only for every role, ``owner``
    included — update, delete and truncate are all refused.
    """
    from app.core import database
    from app.models import (
        AuditEvent,
        Client,
        Organisation,
        OrgMember,
        Project,
        ProjectMember,
    )

    _upgrade_shared_database()
    world = _seed_two_org_world()
    try:
        # --- a client: their project, and nothing else ---------------
        with database.open_request_session(world.client_user_a1) as session:
            assert {row.id for row in session.scalars(
                select(Project)).all()} == {world.project_a1}
            for model in (Organisation, OrgMember, Client, ProjectMember,
                          AuditEvent):
                assert session.scalars(select(model)).all() == [], (
                    f"a project member read {model.__tablename__}"
                )
            # never the sibling project of the same organisation, and
            # never another organisation's, not even by known id
            assert session.get(Project, world.project_a2) is None
            assert session.get(Project, world.project_b1) is None

        # every write is refused across all six tables: the five DML
        # tables through row-level security, audit_events update and
        # delete through the missing privilege — and truncate, which no
        # policy could stop, through the missing privilege too
        _refused(world.client_user_a1, lambda session: session.add(
            Organisation(id=uuid.uuid4(), name="X", slug="x")))
        _refused(world.client_user_a1, lambda session: session.add(
            OrgMember(
                id=uuid.uuid4(), organisation_id=world.org_a,
                user_id=world.client_user_a1, role="viewer")))
        _refused(world.client_user_a1, lambda session: session.add(
            Client(
                id=uuid.uuid4(), organisation_id=world.org_a, name="X")))
        _refused(world.client_user_a1, lambda session: session.add(
            Project(
                id=uuid.uuid4(), organisation_id=world.org_a,
                client_id=world.client_a, title="X")))
        _refused(world.client_user_a1, lambda session: session.add(
            ProjectMember(
                id=uuid.uuid4(), organisation_id=world.org_a,
                project_id=world.project_a1, user_id=world.client_user_a1)))
        _refused(world.client_user_a1, lambda session: session.add(
            AuditEvent(
                id=uuid.uuid4(), organisation_id=world.org_a,
                action="x", object_type="project")))
        for statement, params in (
            ("UPDATE public.organisations SET name = 'X' WHERE id = :i",
             {"i": world.org_a}),
            ("UPDATE public.org_members SET role = 'admin'"
             " WHERE organisation_id = :o", {"o": world.org_a}),
            ("UPDATE public.clients SET name = 'X'"
             " WHERE organisation_id = :o", {"o": world.org_a}),
            ("UPDATE public.projects SET title = 'X'"
             " WHERE organisation_id = :o", {"o": world.org_a}),
            ("UPDATE public.project_members SET role = 'admin'"
             " WHERE organisation_id = :o", {"o": world.org_a}),
            ("DELETE FROM public.organisations WHERE id = :i",
             {"i": world.org_a}),
            ("DELETE FROM public.org_members WHERE organisation_id = :o",
             {"o": world.org_a}),
            ("DELETE FROM public.clients WHERE organisation_id = :o",
             {"o": world.org_a}),
            ("DELETE FROM public.projects WHERE organisation_id = :o",
             {"o": world.org_a}),
            ("DELETE FROM public.project_members"
             " WHERE organisation_id = :o", {"o": world.org_a}),
        ):
            _touches_no_rows(world.client_user_a1, statement, params)
        for statement in (
            "UPDATE public.audit_events SET action = 'x'",
            "DELETE FROM public.audit_events",
            "TRUNCATE public.audit_events",
        ):
            _refused(world.client_user_a1, lambda session, s=statement:
                     session.execute(text(s)))

        # a suspended project member sees nothing, not even the project
        with database.open_request_session(world.suspended_client_a1) as session:
            assert session.scalars(select(Project)).all() == []

        # --- organisation members: the whole organisation ------------
        for subject in (world.owner_a, world.admin_a, world.analyst_a,
                        world.viewer_a):
            with database.open_request_session(subject) as session:
                assert {row.id for row in session.scalars(
                    select(Project)).all()} == {
                    world.project_a1, world.project_a2,
                }
                assert {row.id for row in session.scalars(
                    select(Organisation)).all()} == {world.org_a}
                assert session.scalars(select(AuditEvent)).all() != []

        # a row carrying another organisation's id cannot be written:
        # WITH CHECK refuses the insert, and the re-tenanted update
        _refused(world.owner_a, lambda session: session.add(
            Client(
                id=uuid.uuid4(), organisation_id=world.org_b, name="X")))
        _refused(world.owner_a, lambda session: session.add(
            Project(
                id=uuid.uuid4(), organisation_id=world.org_b,
                client_id=world.client_b, title="X")))
        _refused(world.owner_a, lambda session: session.add(
            AuditEvent(
                id=uuid.uuid4(), organisation_id=world.org_b,
                action="x", object_type="project")))
        _refused(world.owner_a, lambda session: session.execute(text(
            "UPDATE public.projects SET organisation_id = :b"
            " WHERE id = :i"),
            {"b": world.org_b, "i": world.project_a1}))
        # ... and another organisation's row is invisible to a write:
        # zero rows, silently
        _touches_no_rows(
            world.owner_a,
            "UPDATE public.projects SET title = 'X' WHERE id = :i",
            {"i": world.project_b1})

        # --- a viewer reads everything and writes nothing but audit --
        _refused(world.viewer_a, lambda session: session.add(
            Organisation(id=uuid.uuid4(), name="X", slug="x")))
        _refused(world.viewer_a, lambda session: session.add(
            OrgMember(
                id=uuid.uuid4(), organisation_id=world.org_a,
                user_id=uuid.uuid4(), role="viewer")))
        _refused(world.viewer_a, lambda session: session.add(
            Client(
                id=uuid.uuid4(), organisation_id=world.org_a, name="X")))
        _refused(world.viewer_a, lambda session: session.add(
            Project(
                id=uuid.uuid4(), organisation_id=world.org_a,
                client_id=world.client_a, title="X")))
        _refused(world.viewer_a, lambda session: session.add(
            ProjectMember(
                id=uuid.uuid4(), organisation_id=world.org_a,
                project_id=world.project_a1, user_id=uuid.uuid4())))
        for statement, params in (
            ("UPDATE public.organisations SET name = 'X' WHERE id = :i",
             {"i": world.org_a}),
            ("UPDATE public.clients SET name = 'X'"
             " WHERE organisation_id = :o", {"o": world.org_a}),
            ("UPDATE public.projects SET title = 'X'"
             " WHERE organisation_id = :o", {"o": world.org_a}),
            ("DELETE FROM public.projects WHERE organisation_id = :o",
             {"o": world.org_a}),
        ):
            _touches_no_rows(world.viewer_a, statement, params)
        # an organisation member may append to the audit trail (§4:
        # insert and read, for every member) — and still not edit it
        _refused(world.viewer_a, lambda session: session.execute(text(
            "UPDATE public.audit_events SET action = 'x'")))
        _refused(world.viewer_a, lambda session: session.execute(text(
            "DELETE FROM public.audit_events")))

        # --- an analyst writes the working tables, not the org ones --
        _refused(world.analyst_a, lambda session: session.add(
            OrgMember(
                id=uuid.uuid4(), organisation_id=world.org_a,
                user_id=uuid.uuid4(), role="viewer")))
        _touches_no_rows(
            world.analyst_a,
            "UPDATE public.organisations SET name = 'X' WHERE id = :i",
            {"i": world.org_a})
        _touches_no_rows(
            world.analyst_a,
            "DELETE FROM public.org_members WHERE organisation_id = :o",
            {"o": world.org_a})
        session = _request_session(world.analyst_a)
        try:
            client = Client(
                id=uuid.uuid4(), organisation_id=world.org_a, name="Made")
            session.add(client)
            session.flush()  # the INSERT passes the analyst policy
            client.name = "Remade"
            session.flush()  # the UPDATE passes it too
        finally:
            session.rollback()
            session.close()

        # --- the audit trail is append-only for every role -----------
        for statement in (
            "UPDATE public.audit_events SET action = 'x'",
            "DELETE FROM public.audit_events",
            "TRUNCATE public.audit_events",
        ):
            _refused(world.owner_a, lambda session, s=statement:
                     session.execute(text(s)))
            _refused(world.analyst_a, lambda session, s=statement:
                     session.execute(text(s)))
        session = _request_session(world.owner_a)
        try:
            session.add(AuditEvent(
                id=uuid.uuid4(), organisation_id=world.org_a,
                action="trap.owner.append", object_type="project",
                object_id=str(world.project_a1)))
            session.flush()  # a member appends; rollback keeps the db clean
        finally:
            session.rollback()
            session.close()
    finally:
        _purge_two_org_world(world)


# The non-superuser login role this test creates: hosted Supabase's
# postgres shape — LOGIN, BYPASSRLS, member of authenticated, and no
# superuser privilege anywhere.
_SERVICE_ROLE_SHAPE = "wo04s2_service_shape"


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the non-superuser service-role proof needs the Postgres leg",
)
def test_service_role_shape_without_superuser() -> None:
    """A non-superuser BYPASSRLS service role runs everything, no superuser.

    Hosted Supabase's ``postgres`` is not a superuser: it holds
    ``BYPASSRLS`` and membership in ``authenticated``. A role with
    exactly that shape — created here, cleaned up afterwards — seeds
    through ``SessionLocal`` (writes under ``FORCE ROW LEVEL SECURITY``
    without superuser), runs request sessions through
    ``RequestSessionLocal`` (``SET LOCAL ROLE authenticated`` needs the
    membership) and reads through the ``SECURITY DEFINER`` helpers, and
    the traps still trap: the service role sees both organisations, the
    request sessions see one, a client sees exactly their project.
    """
    from app.core import database
    from app.models import Project

    _upgrade_shared_database()
    url = the_bootstrap.TEST_DATABASE_URL
    admin_engine = create_engine(url)
    service_url = make_url(url).set(
        username=_SERVICE_ROLE_SHAPE).render_as_string(hide_password=False)
    world: _TwoOrgWorld | None = None
    try:
        with admin_engine.begin() as connection:
            connection.execute(text(
                f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles"
                f"  WHERE rolname = '{_SERVICE_ROLE_SHAPE}') THEN"
                f"  EXECUTE format('CREATE ROLE %I LOGIN BYPASSRLS',"
                f"   '{_SERVICE_ROLE_SHAPE}');"
                f" END IF; END $$"
            ))
            # the shape's own privileges: membership for SET ROLE, and
            # the table DML an owner-shaped role holds (the tables
            # themselves stay owned by the migration role; the policies
            # never apply to it, BYPASSRLS sees to that)
            connection.execute(text(
                f'GRANT authenticated TO "{_SERVICE_ROLE_SHAPE}"'))
            connection.execute(text(
                f'GRANT USAGE ON SCHEMA public TO "{_SERVICE_ROLE_SHAPE}"'))
            connection.execute(text(
                f'GRANT SELECT, INSERT, UPDATE, DELETE'
                f' ON ALL TABLES IN SCHEMA public TO "{_SERVICE_ROLE_SHAPE}"'
            ))

        database.configure_database(service_url)
        world = _seed_two_org_world()  # SessionLocal as the service role
        with database.SessionLocal() as session:
            # BYPASSRLS, not superuser: every organisation's rows are
            # visible to the service path under FORCE ROW LEVEL SECURITY
            assert session.execute(text(
                "SELECT count(*) FROM public.projects")).scalar_one() == 3
            assert session.execute(text(
                "SELECT count(*) FROM public.organisations"
            )).scalar_one() == 2

        # the request path as the same login role: SET LOCAL ROLE
        # authenticated (the membership at work), the claim, and the
        # policies with their SECURITY DEFINER helpers
        with database.open_request_session(world.owner_a) as session:
            _assert_request_identity(session, world.owner_a)
            assert {row.id for row in session.scalars(
                select(Project)).all()} == {
                world.project_a1, world.project_a2,
            }
            role = session.execute(text(
                "SELECT portal_rls.active_org_role(:o, :u)"),
                {"o": world.org_a, "u": world.owner_a},
            ).scalar_one()
            assert role == "owner"

        # and the trap still traps for the client shape
        with database.open_request_session(world.client_user_a1) as session:
            assert {row.id for row in session.scalars(
                select(Project)).all()} == {world.project_a1}
    finally:
        database.reset_engine()
        database.configure_database(url)
        if world is not None:
            _purge_two_org_world(world)
        with admin_engine.begin() as connection:
            connection.execute(text(
                f'DROP OWNED BY "{_SERVICE_ROLE_SHAPE}"'))
            connection.execute(text(
                f'DROP ROLE IF EXISTS "{_SERVICE_ROLE_SHAPE}"'))
        admin_engine.dispose()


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
    documented_dml = _authenticated_dml_by_table()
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
                # anon holds nothing, at every step, forever
                for privilege in _ALL_TABLE_PRIVILEGES:
                    assert _scalar(
                        url,
                        "SELECT has_table_privilege("
                        "'anon', :table, :privilege)",
                        table=f"public.{table}", privilege=privilege,
                    ) is False, (
                        f"anon holds {privilege} on {table}"
                        f" at revision {revision.revision}"
                    )
                # authenticated holds exactly the documented matrix at
                # every step — never TRUNCATE, REFERENCES, TRIGGER,
                # MAINTAIN, and never UPDATE or DELETE on audit_events.
                # Every revision applies the same global package, so
                # the upgrade path cannot drift below it either. A
                # table no module documents a grant for (the limiter's)
                # must hold nothing at all.
                allowed = set(documented_dml.get(table, "").split(", "))
                for privilege in _ALL_TABLE_PRIVILEGES:
                    holds = _scalar(
                        url,
                        "SELECT has_table_privilege("
                        "'authenticated', :table, :privilege)",
                        table=f"public.{table}", privilege=privilege,
                    )
                    assert holds is (privilege in allowed), (
                        f"authenticated on {table} at revision"
                        f" {revision.revision}: {privilege} holds"
                        f" {holds}, documented {sorted(allowed)}"
                    )
            # Alembic's bookkeeping table, present from the first
            # upgrade on: forced under row-level security, no policy,
            # and no client role holding any privilege on it
            if _rls_flags(url, "alembic_version") is not None:
                assert _rls_flags(url, "alembic_version") == (True, True), (
                    "alembic_version is not forced under row-level"
                    f" security at revision {revision.revision}"
                )
                for role in ("anon", "authenticated"):
                    for privilege in _ALL_TABLE_PRIVILEGES:
                        assert _scalar(
                            url,
                            "SELECT has_table_privilege("
                            ":role, :table, :privilege)",
                            role=role, table="public.alembic_version",
                            privilege=privilege,
                        ) is False, (
                            f"{role} holds {privilege} on alembic_version"
                            f" at revision {revision.revision}"
                        )
        assert existing == tenant_tables, (
            "after the head revision every tenant table must exist"
            f", found {sorted(existing)}"
        )

        # 0002's downgrade is a real one: the policies go, the grants
        # return to fail-closed, the private schema drops — and the
        # upgrade applies it all again cleanly. This downgrade path,
        # not the step-through above, is where the fail-closed state
        # lives: a fresh upgrade of 0001 applies today's whole package.
        command.downgrade(config, "0001")
        assert _scalar(
            url, "SELECT count(*) FROM pg_policies"
                 " WHERE schemaname = 'public'"
        ) == 0, "policies survived the 0002 downgrade"
        assert _scalar(
            url, "SELECT count(*) FROM pg_namespace"
                 " WHERE nspname = 'portal_rls'"
        ) == 0, "the private schema survived the 0002 downgrade"
        # 0003's downgrade dropped the discovery tables; exactly the
        # foundation six remain, and authenticated holds nothing on any
        # of them — fail-closed, all the way down
        remaining = {
            name for name in tenant_tables
            if _rls_flags(url, name) is not None
        }
        assert remaining == FOUNDATION_TABLES, (
            "after the 0002 downgrade the tenant tables must be exactly"
            f" the foundation six, found {sorted(remaining)}"
        )
        for table in sorted(remaining):
            for privilege in _ALL_TABLE_PRIVILEGES:
                assert _scalar(
                    url,
                    "SELECT has_table_privilege("
                    "'authenticated', :table, :privilege)",
                    table=f"public.{table}", privilege=privilege,
                ) is False, (
                    f"authenticated holds {privilege} on {table} after"
                    " the 0002 downgrade"
                )
        command.upgrade(config, "head")

        # alembic_version stays fail-closed through the whole cycle too
        for role in ("anon", "authenticated"):
            for privilege in _ALL_TABLE_PRIVILEGES:
                assert _scalar(
                    url,
                    "SELECT has_table_privilege(:role, :table, :privilege)",
                    role=role, table="public.alembic_version",
                    privilege=privilege,
                ) is False, (
                    f"{role} holds {privilege} on alembic_version after"
                    " the downgrade cycle"
                )
        assert _scalar(
            url, "SELECT count(*) FROM pg_policies"
                 " WHERE schemaname = 'public'"
        ) == sum(
            len(specs)
            for module in _policy_modules()
            for specs in module.POLICIES.values()
        ), "the re-applied policy package is incomplete"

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
        # situation — is levelled by apply_rls itself, on every table
        # it covers: the planted TRUNCATE is revoked, and what remains
        # is exactly the documented matrix, no more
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
                    allowed = set(
                        documented_dml.get(table, "").split(", ")
                    )
                    for privilege in _ALL_TABLE_PRIVILEGES:
                        holds = connection.execute(
                            text("SELECT has_table_privilege("
                                 "'authenticated', :table, :privilege)"),
                            {"table": f"public.{table}",
                             "privilege": privilege},
                        ).scalar_one()
                        assert holds is (privilege in allowed), (
                            f"apply_rls left authenticated on {table}"
                            f" with {privilege}={holds}, documented"
                            f" {sorted(allowed)}"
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
        # name is what cleans it up afterwards. The downgrade runs
        # first: at head the S2 policies depend on auth.uid(), and
        # dropping the function under them is refused.
        command.downgrade(config, "base")
        _reclaim_auth_schema(url, "wo04_sentinel_owner")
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
        # It also runs before the reclaims, because at head the S2
        # policies depend on auth.uid() and a reclaim's DROP FUNCTION is
        # refused under them.
        command.downgrade(config, "base")
        _reclaim_auth_schema(url, "wo04_sentinel_owner")
        _reclaim_auth_schema(url, "wo04_external_owner")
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


# The JUnit report the Postgres leg writes and its guard reads.
GUARD_REPORT = "/tmp/pytest-postgres.xml"


def _ci_job(workflow: str, name: str) -> str:
    """Return one job's block from the workflow source.

    Args:
        workflow: The workflow file's text.
        name: The job id, e.g. ``backend``.

    Returns:
        The job's block, from its key line to the next job's.

    Raises:
        AssertionError: When the job is not in the workflow.
    """
    match = re.search(
        rf"(?ms)^  {name}:\n(?P<body>.*?)(?=^  [a-z][a-z0-9-]*:|\Z)",
        workflow,
    )
    assert match, f"the workflow has no {name} job"
    return match.group("body")


def _ci_step(workflow: str, title: str) -> str:
    """Return one step's block from the workflow source.

    Args:
        workflow: The workflow file's text.
        title: The step's name, as written after ``- name:``.

    Returns:
        The step's block, up to the next step of the same job.

    Raises:
        AssertionError: When the step is not in the workflow.
    """
    start = workflow.find(f"- name: {title}\n")
    assert start >= 0, f"the workflow has no step named {title!r}"
    block: list[str] = []
    for line in workflow[start:].splitlines(keepends=True):
        if block and line.startswith("      - "):
            break
        block.append(line)
    return "".join(block)


def _extract_guard_script(workflow: str) -> str:
    """Return the Python heredoc the workflow's guard step runs.

    Args:
        workflow: The workflow file's text.

    Returns:
        The exact script the step feeds to ``python -`` on stdin, so a
        test can run the shipped bytes rather than a copy of them.

    Raises:
        AssertionError: When the workflow carries no guard heredoc.
    """
    lines = workflow.splitlines()
    body: list[str] = []
    collecting = False
    for line in lines:
        if line.strip() == "python - <<'PYEOF'":
            collecting = True
            continue
        if collecting:
            if line.strip() == "PYEOF":
                return textwrap.dedent("\n".join(body))
            body.append(line)
    raise AssertionError("the workflow carries no PYEOF guard script")


def _junit_xml(
        tests: str, skipped: str, skip_name: str | None = None) -> str:
    """Return one synthetic JUnit report.

    Args:
        tests: The suite's ``tests`` attribute.
        skipped: The suite's ``skipped`` attribute.
        skip_name: When set, one testcase carries a ``<skipped/>`` child
            with this name.

    Returns:
        The report as XML text.
    """
    cases = '<testcase classname="tests.test_wo04" name="test_ac_4"/>'
    if skip_name is not None:
        cases += (
            '<testcase classname="tests.test_wo04"'
            f' name="{skip_name}"><skipped type="pytest.skip"/></testcase>'
        )
    return (
        '<testsuites><testsuite name="pytest"'
        f' tests="{tests}" skipped="{skipped}" failures="0" errors="0"'
        f'>{cases}</testsuite></testsuites>'
    )


def _run_guard(
        script: str, report: Path, expect_failure: bool) -> str:
    """Run the extracted guard script against one report file.

    Args:
        script: The script extracted from the workflow.
        report: The JUnit XML file to point it at.
        expect_failure: Whether the run must exit non-zero.

    Returns:
        The script's combined output.
    """
    script_file = report.with_suffix(".guard.py")
    script_file.write_text(script, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(script_file), str(report)],
        capture_output=True, text=True, timeout=60,
    )
    combined = result.stdout + result.stderr
    if expect_failure:
        assert result.returncode != 0, (
            f"the guard accepted a report it must refuse:\n{combined}"
        )
    else:
        assert result.returncode == 0, (
            f"the guard refused a clean report:\n{combined}"
        )
    return combined


def test_ac_8(tmp_path: Path) -> None:
    """AC-8: the Postgres leg cannot skip, and production needs the database.

    The workflow's Postgres matrix leg writes a JUnit report and gains
    a guard step — only on that leg — that parses the report with the
    standard library and fails naming every skipped test, and when no
    test ran at all; the guard script itself, extracted from the
    workflow and run against synthetic reports, refuses skips and empty
    runs. The workflow keeps everything WO-02 pinned: trust
    authentication, the single ``PORTAL_TEST_DATABASE_URL``, the
    read-only token, the timeouts. The docker job boots the production
    image with a ``PORTAL_DATABASE_URL`` and no database running. And
    on the application side, ``database_url`` is required in
    production: boot without it fails closed, naming the setting.
    """
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8")

    # the Postgres leg writes the report, and only that leg writes one
    assert f"--junitxml={GUARD_REPORT}" in workflow
    assert workflow.count("--junitxml") == 1

    # the guard step: Postgres leg only, stdlib only, exits non-zero
    guard_step = _ci_step(workflow, "Refuse any skipped test on the Postgres leg")
    assert "if: matrix.database == 'postgres'" in guard_step
    assert "xml.etree.ElementTree" in guard_step
    assert "sys.exit" in guard_step
    assert GUARD_REPORT in guard_step

    # the invariants WO-02 pinned stay true after the edit
    backend = _ci_job(workflow, "backend")
    assert backend.count("PORTAL_TEST_DATABASE_URL") == 1
    assert "POSTGRES_HOST_AUTH_METHOD: trust" in backend
    assert "POSTGRES_PASSWORD" not in workflow
    for job in ("backend", "docker"):
        block = _ci_job(workflow, job)
        assert "permissions:" in block and "contents: read" in block, job
        assert "timeout-minutes:" in block, job

    # the docker job boots the image with a URL and no database
    docker = _ci_job(workflow, "docker")
    assert (
        "-e PORTAL_DATABASE_URL=postgresql://postgres@localhost:5432"
        "/portal_check" in docker
    ), "the docker job does not hand the production image a database URL"

    # the shipped guard script, run as bytes against synthetic reports
    script = _extract_guard_script(workflow)
    passed = tmp_path / "passed.xml"
    passed.write_text(_junit_xml(tests="25", skipped="0"), encoding="utf-8")
    _run_guard(script, passed, expect_failure=False)
    skipped = tmp_path / "skipped.xml"
    skipped.write_text(
        _junit_xml(
            tests="25", skipped="1",
            skip_name="test_ac_6_postgres"),
        encoding="utf-8")
    outcome = _run_guard(script, skipped, expect_failure=True)
    assert "test_ac_6_postgres" in outcome, (
        f"the guard refused the run but named no skipped test:\n{outcome}"
    )
    empty = tmp_path / "empty.xml"
    empty.write_text(_junit_xml(tests="0", skipped="0"), encoding="utf-8")
    outcome = _run_guard(script, empty, expect_failure=True)
    assert "tests=0" in outcome, (
        f"the guard refused the empty run without saying why:\n{outcome}"
    )

    # the application side: production requires the database setting
    from app.core.config import (
        Settings,
        SettingsError,
        validate_required_for_production,
    )

    assert frozenset({"database_url"}) == Settings.REQUIRED_IN_PRODUCTION, (
        "database_url must be required in production now that S2 ships"
        " the factories that connect to it"
    )
    with pytest.raises(SettingsError, match="database_url"):
        validate_required_for_production(
            Settings(_env_file=None, env="production", database_url=None))
    assert validate_required_for_production(
        Settings(_env_file=None, env="production",
                 database_url="sqlite:///./prod.db")) is None

    # a real boot process without it fails closed, naming the setting.
    # The process runs from an empty directory, not backend/: Settings
    # reads a ``.env`` relative to the working directory, and a
    # developer's backend/.env would satisfy the requirement there.
    result = subprocess.run(
        [sys.executable, "-c",
         "from app.core.config import get_settings; get_settings()"],
        cwd=tmp_path,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(BACKEND)},
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode != 0, (
        "a production boot without PORTAL_DATABASE_URL succeeded"
    )
    assert "database_url" in result.stderr, result.stderr

    # the example environment documents the setting, with no secret
    example = (BACKEND / ".env.example").read_text(encoding="utf-8")
    assert "PORTAL_DATABASE_URL=sqlite:///./dev.db" in example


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


# ----------------------------------------------------------------------
# A failed statement's values never reach a log line
# ----------------------------------------------------------------------
#
# Invariant 8 forbids personal data in logs. A statement that fails — a
# client's message, an invitation's address — must not write the row it
# carried into a log record's message or traceback, on either database,
# through any engine the application builds. The tests below hold the
# three surfaces of that promise — the engine, the engine's own logging
# and a route's 500 — and then that no second engine is ever built
# without it. Their imports sit inside the functions, like every other
# test in this module.

#: The value every test in this section looks for in a log record:
#: invented, unlike any other fixture in the suite, and long enough that
#: no honest message holds it by accident.
LOG_LEAK_VALUE = "quayside-lantern-4c7e-91f3"
LOG_LEAK_EMAIL = f"{LOG_LEAK_VALUE}@example.com"

#: The scratch table's insert, on both databases.
_LOG_PROBE_INSERT = (
    "INSERT INTO wo04_log_probe (id, note, email)"
    " VALUES (:id, :note, :email)")

#: Two routines for the Postgres leg: one raises a message it builds from
#: the statement's value, the other a static explanation with a stated
#: SQLSTATE — the shape of the row-level-security guard triggers in
#: ``app/core/rls/discovery_policies.py``.
_LOG_PROBE_RAISE = """
CREATE OR REPLACE FUNCTION wo04_log_probe_raise(value text)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'refused value: %', value;
END $$"""
_LOG_PROBE_GUARD = """
CREATE OR REPLACE FUNCTION wo04_log_probe_guard()
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'a project member may change only the'
                   ' confirmation columns of a requirement'
        USING ERRCODE = '42501';
END $$"""


def _traceback_text(error: BaseException) -> str:
    """Return the traceback a logging formatter writes for *error*.

    The chain included: an exception raised ``from`` another prints the
    cause's own text, so a cause is searched as well as the error.

    Args:
        error: The exception a log record carries.

    Returns:
        What ``JsonFormatter`` writes under ``exception``.
    """
    import logging

    return logging.Formatter().formatException(
        (type(error), error, error.__traceback__))


def _texts_a_log_can_carry(error: BaseException) -> list[str]:
    """Return every text a log record can hold for *error*.

    Two forms, because the application wraps: the error itself, and the
    same error chained under a later one. The rate limiter raises
    ``RateLimiterUnavailable`` from the database error, and there the
    outer error's text is clean while only the chained traceback shows
    the inner one.

    Args:
        error: The exception that reached a handler.

    Returns:
        The error's text, its formatted traceback, and the traceback of
        a later error raised from it.
    """
    try:
        raise RuntimeError("the state could not be written") from error
    except RuntimeError as wrapped:
        chained = _traceback_text(wrapped)
    return [str(error), _traceback_text(error), chained]


def _assert_no_statement_values(texts: list[str], what: str) -> None:
    """Fail when a text a log can carry holds a statement's values.

    Args:
        texts: The forms to search.
        what: The failure being searched, for the assertion's message.
    """
    for form in texts:
        offending = [
            line for line in form.splitlines()
            if LOG_LEAK_VALUE in line or "parameters:" in line
        ]
        assert not offending, f"{what} reached a log record: {offending}"


def test_failed_statement_hides_its_values() -> None:
    """A failed statement's error carries no bound value, on either database.

    Through the engine the application's own factory builds, a real
    statement fails three ways with a value nobody could mistake bound
    to it: a unique violation, a not-null violation and a check
    constraint. Neither the error's text nor the traceback a logging
    formatter writes for it — alone or chained under a later error —
    holds the value or a ``parameters:`` section, while the SQL text and
    the error's type stay, and the driver error keeps its SQLSTATE and
    the diagnostics callers read.

    On Postgres, where the driver's message carries the server's own
    lines, the same holds for a value the server cannot parse (its
    message quotes the value), for a routine that raises a message built
    from the value, and for a NUL the driver refuses on its way to the
    server; and a routine that raises a static explanation with a
    stated SQLSTATE — the guard triggers' shape — keeps that
    explanation.
    """
    import sqlite3

    from sqlalchemy.exc import DataError

    from app.core import database

    database.configure_database(the_bootstrap.TEST_DATABASE_URL)
    engine = database.get_engine()
    postgres = engine.dialect.name == "postgresql"
    try:
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE IF EXISTS wo04_log_probe"))
            connection.execute(text(
                "CREATE TABLE wo04_log_probe (id INTEGER PRIMARY KEY,"
                " note TEXT NOT NULL, email TEXT UNIQUE, ident UUID,"
                " CHECK (id > 0))"))
            connection.execute(text(
                "INSERT INTO wo04_log_probe (id, note, email)"
                " VALUES (1, 'first', :email)"), {"email": LOG_LEAK_EMAIL})

        for what, values, sqlstate, named in (
            ("a unique violation",
             {"id": 2, "note": "second", "email": LOG_LEAK_EMAIL},
             "23505", ("constraint_name", "wo04_log_probe_email_key")),
            ("a not-null violation",
             {"id": 4, "note": None, "email": f"second.{LOG_LEAK_EMAIL}"},
             "23502", ("column_name", "note")),
            ("a check constraint",
             {"id": -1, "note": LOG_LEAK_VALUE, "email": None},
             "23514", ("constraint_name", "wo04_log_probe_id_check")),
        ):
            with (
                pytest.raises(IntegrityError) as caught,
                engine.begin() as connection,
            ):
                connection.execute(text(_LOG_PROBE_INSERT), values)
            error = caught.value
            _assert_no_statement_values(
                _texts_a_log_can_carry(error), what)
            # the failure stays diagnosable: the statement's SQL is kept
            assert type(error) is IntegrityError
            assert "[SQL: INSERT INTO wo04_log_probe" in str(error)
            if postgres:
                # the text changed and nothing else: the driver error
                # keeps its SQLSTATE and the diagnostics a caller reads
                assert error.orig.sqlstate == sqlstate
                assert getattr(error.orig.diag, named[0]) == named[1]
                # the server's secondary lines are gone, not left empty
                assert "DETAIL" not in str(error)
            else:
                # SQLite's own messages carry no value: left as they are
                assert type(error.orig) is sqlite3.IntegrityError
                assert "constraint failed" in str(error.orig)

        if postgres:
            # the server quotes a value it cannot parse in its own message
            with (
                pytest.raises(DataError) as caught,
                engine.begin() as connection,
            ):
                connection.execute(text(
                    "INSERT INTO wo04_log_probe (id, note, ident)"
                    " VALUES (5, 'fifth', :ident)"),
                    {"ident": LOG_LEAK_VALUE})
            error = caught.value
            _assert_no_statement_values(
                _texts_a_log_can_carry(error),
                "a value the server cannot parse")
            assert error.orig.diag.sqlstate == "22P02"
            # the code stays in the log: the message is what goes
            assert "22P02" in str(error)

            with engine.begin() as connection:
                connection.execute(text(_LOG_PROBE_RAISE))
                connection.execute(text(_LOG_PROBE_GUARD))
            with (
                pytest.raises(DBAPIError) as caught,
                engine.begin() as connection,
            ):
                connection.execute(
                    text("SELECT wo04_log_probe_raise(:value)"),
                    {"value": LOG_LEAK_VALUE})
            error = caught.value
            _assert_no_statement_values(
                _texts_a_log_can_carry(error), "a routine's message")
            assert error.orig.diag.sqlstate == "P0001"
            assert "P0001" in str(error)

            # a routine stating its SQLSTATE keeps its explanation; only
            # the server's context line goes
            with (
                pytest.raises(DBAPIError) as caught,
                engine.begin() as connection,
            ):
                connection.execute(text("SELECT wo04_log_probe_guard()"))
            error = caught.value
            assert error.orig.diag.sqlstate == "42501"
            assert ("a project member may change only the"
                    " confirmation columns") in str(error)
            assert "CONTEXT" not in _traceback_text(error)

            # a NUL the driver refuses: its own message names the fault
            with (
                pytest.raises(DataError) as caught,
                engine.begin() as connection,
            ):
                connection.execute(text(
                    "INSERT INTO wo04_log_probe (id, note)"
                    " VALUES (6, :note)"),
                    {"note": f"client words {LOG_LEAK_VALUE}\x00 tail"})
            error = caught.value
            _assert_no_statement_values(
                _texts_a_log_can_carry(error), "a NUL in a text value")
            assert "NUL" in str(error)
    finally:
        with engine.begin() as connection:
            if postgres:
                connection.execute(text(
                    "DROP FUNCTION IF EXISTS wo04_log_probe_guard()"))
                connection.execute(text(
                    "DROP FUNCTION IF EXISTS wo04_log_probe_raise(text)"))
            connection.execute(text("DROP TABLE IF EXISTS wo04_log_probe"))
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)


def test_engine_log_lines_hide_statement_values(
        caplog: pytest.LogCaptureFixture) -> None:
    """The engine's own log lines carry no statement value.

    SQLAlchemy's engine logs every statement it runs together with an
    excerpt of the bound parameters whenever its logger is enabled —
    what ``echo=True`` does, and what a logging configuration can do to
    the process's engine. Through the application's engine the
    parameter line carries no value: with ``sqlalchemy.engine`` at
    INFO, a statement that binds the value logs its SQL text and
    neither the value nor a parameter excerpt.
    """
    import logging

    from app.core import database

    database.configure_database(the_bootstrap.TEST_DATABASE_URL)
    try:
        caplog.clear()
        with (
            caplog.at_level(logging.INFO, logger="sqlalchemy.engine"),
            database.get_engine().connect() as connection,
        ):
            connection.execute(text("SELECT :value AS probe"),
                               {"value": LOG_LEAK_VALUE})
        messages = [record.getMessage() for record in caplog.records]
        assert any(message.startswith("SELECT") for message in messages), (
            "the engine logged no statement: the echo path was not"
            " exercised")
        # the parameter line follows every statement, on the same logger
        assert any(message.startswith("[") for message in messages), (
            "the engine logged no parameter line: the echo path was not"
            " exercised")
        assert not any(LOG_LEAK_VALUE in message for message in messages), (
            "the engine's own log line carries a statement's value")
    finally:
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)


@dataclasses.dataclass(frozen=True)
class _LogRouteWorld:
    """One organisation, its analyst and one project to invite into."""

    organisation_id: uuid.UUID
    analyst_id: uuid.UUID
    project_id: uuid.UUID


def _enter_log_route_world(tmp_path: Path) -> _LogRouteWorld:
    """Prepare the database and seed one organisation with an analyst.

    The suite's database on the Postgres leg, migrated to head; a
    throwaway file on the SQLite leg, created from the models — the
    request path runs on worker threads, and an in-memory SQLite
    database is one database per thread.

    Args:
        tmp_path: The test's directory, for the SQLite file.

    Returns:
        The seeded world's ids.
    """
    from app.core import database
    from app.models import Base, Client, Organisation, OrgMember, Project

    url = (
        the_bootstrap.TEST_DATABASE_URL if the_bootstrap.IS_POSTGRES
        else f"sqlite:///{tmp_path / 'wo04_log_route.db'}")
    database.configure_database(url)
    if the_bootstrap.IS_POSTGRES:
        command.upgrade(_alembic_config(url), "head")
    else:
        Base.metadata.create_all(database.get_engine())
    world = _LogRouteWorld(uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    with database.SessionLocal() as session:
        session.add(Organisation(
            id=world.organisation_id, name="Log probe",
            slug=f"log-probe-{uuid.uuid4().hex}"))
        session.flush()
        client_id = uuid.uuid4()
        session.add(Client(
            id=client_id, organisation_id=world.organisation_id,
            name="Log probe client"))
        session.flush()
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=world.organisation_id,
            user_id=world.analyst_id, role="analyst"))
        session.add(Project(
            id=world.project_id, organisation_id=world.organisation_id,
            client_id=client_id, title="Log probe project"))
        session.commit()
    return world


def _leave_log_route_world(world: _LogRouteWorld) -> None:
    """Delete the world's rows and hand the process back.

    Args:
        world: The world ``_enter_log_route_world`` seeded.
    """
    from audit_scratch import purge_audit_events
    from sqlalchemy import delete

    from app.core import database
    from app.models import (
        AuditEvent,
        Client,
        Invitation,
        Organisation,
        OrgMember,
        Project,
    )

    # the append-only guard refuses the delete otherwise: this is the
    # one way a test empties the audit table (tests/audit_scratch.py)
    purge_audit_events(delete(AuditEvent).where(
        AuditEvent.organisation_id == world.organisation_id))
    with database.SessionLocal() as session:
        for model in (Invitation, Project, OrgMember, Client):
            session.execute(delete(model).where(
                model.organisation_id == world.organisation_id))
        session.execute(delete(Organisation).where(
            Organisation.id == world.organisation_id))
        session.commit()
    database.reset_engine()
    database.configure_database(the_bootstrap.TEST_DATABASE_URL)


def _client_verified_as(user_id: uuid.UUID) -> the_bootstrap.TestClient:
    """Return a client for the factory app whose verified subject is *user_id*.

    Token verification is the one dependency replaced: the subject is
    handed to the principal resolver directly, and everything after it
    — the membership rows, the request session, row-level security — is
    the application's own.

    Args:
        user_id: The subject the dependencies see as verified.

    Returns:
        A client that answers 500s instead of re-raising them.
    """
    from app.auth import dependencies
    from app.main import create_app

    application = create_app()
    application.dependency_overrides[
        dependencies.get_verified_subject] = lambda: user_id
    return the_bootstrap.TestClient(
        application, raise_server_exceptions=False)


def _invitation_insert_failure(
        error_class: type[Exception]) -> Callable[..., None]:
    """Return a listener that fails the invitation insert at the driver.

    A ``before_cursor_execute`` listener: every other statement runs,
    and the one statement that carries the address dies with a real
    ``OperationalError`` — the class a dropped connection, a cancelled
    statement or a lock timeout arrives as — so the error takes the
    engine's own path from the cursor to the handler.

    Args:
        error_class: The dialect's own operational error.

    Returns:
        The listener.
    """
    def fail_insert(
            connection: object, cursor: object, statement: str,
            parameters: object, context: object, executemany: bool) -> None:
        """Raise at the invitation insert; let every other statement run.

        Args:
            connection: The connection the statement runs on, unused.
            cursor: The cursor, unused.
            statement: The statement about to run.
            parameters: Its bound values, unused.
            context: The execution context, unused.
            executemany: Whether it is a batch, unused.
        """
        if statement.lstrip().upper().startswith("INSERT INTO INVITATIONS"):
            raise error_class("forced: the statement failed")

    return fail_insert


def test_insert_failure_logs_no_row_values(
        tmp_path: Path, caplog: pytest.LogCaptureFixture,
        log_capture: the_bootstrap.CaptureHandler) -> None:
    """The application's own path: a failed insert logs the failure, not the row.

    Through the invitation route, with a database error forced at the
    invitation's insert while the request carries an invented address.
    The route answers 500 and the handler writes the line that says a
    failure happened — ``unhandled exception`` at ERROR with its
    traceback — and no record's message or traceback, in ``caplog`` or
    in the JSON line production would write, carries the address or a
    ``parameters:`` section. The traceback still names the statement and
    the fault, and the same request succeeds once the fault is gone.
    """
    import json
    import logging

    from sqlalchemy import event

    from app.core import database
    from app.core.config import get_settings

    world = _enter_log_route_world(tmp_path)
    engine = database.get_engine()
    fail_insert = _invitation_insert_failure(
        engine.dialect.dbapi.OperationalError)
    event.listen(engine, "before_cursor_execute", fail_insert)
    saved_base = os.environ.get("PORTAL_INVITATION_URL_BASE")
    os.environ["PORTAL_INVITATION_URL_BASE"] = "https://portal.example.com"
    get_settings.cache_clear()
    try:
        client = _client_verified_as(world.analyst_id)
        path = f"/api/v1/admin/projects/{world.project_id}/invitations"
        caplog.clear()
        log_capture.lines.clear()
        response = client.post(path, json={"email": LOG_LEAK_EMAIL})
        assert response.status_code == 500, response.text
        assert response.json() == {
            "error": {
                "code": "internal_error",
                "message": "Internal server error.",
            },
            "request_id": response.headers["X-Request-Id"],
        }
        assert LOG_LEAK_VALUE not in response.text

        # the line that says a failure happened is still written
        failures = [
            record for record in caplog.records
            if record.getMessage() == "unhandled exception"]
        assert [record.levelno for record in failures] == [logging.ERROR]
        assert [record.name for record in failures] == ["app.main"]
        texts: list[str] = []
        for record in caplog.records:
            texts.append(record.getMessage())
            if record.exc_info:
                texts.append(
                    logging.Formatter().formatException(record.exc_info))
        _assert_no_statement_values(texts, "the failed invitation insert")
        failure_text = logging.Formatter().formatException(
            failures[0].exc_info)
        assert "INSERT INTO invitations" in failure_text
        assert "forced: the statement failed" in failure_text

        # the JSON line production would write: the same traceback,
        # under ``exception``, and the same silence
        error_lines = [
            line for line in log_capture.lines
            if json.loads(line)["level"] == "ERROR"]
        assert len(error_lines) == 1, log_capture.lines
        written = json.loads(error_lines[0])
        assert written["message"] == "unhandled exception"
        assert "INSERT INTO invitations" in written["exception"]
        _assert_no_statement_values(error_lines, "the failed invitation")

        # the control: the fault gone, the same request is answered 201
        event.remove(engine, "before_cursor_execute", fail_insert)
        response = client.post(path, json={"email": LOG_LEAK_EMAIL})
        assert response.status_code == 201, response.text
        assert response.json()["email"] == LOG_LEAK_EMAIL
    finally:
        if event.contains(engine, "before_cursor_execute", fail_insert):
            event.remove(engine, "before_cursor_execute", fail_insert)
        if saved_base is None:
            os.environ.pop("PORTAL_INVITATION_URL_BASE", None)
        else:
            os.environ["PORTAL_INVITATION_URL_BASE"] = saved_base
        get_settings.cache_clear()
        _leave_log_route_world(world)


def test_every_application_engine_hides_statement_values() -> None:
    """Every engine the application builds hides its statements' values.

    Parsed, not text-matched, over ``backend/app``, ``backend/alembic``
    and ``backend/scripts``: exactly one ``create_engine`` call exists,
    in ``app/core/database.py``, and it passes ``hide_parameters=True``.
    The process engine and the migration environment both come from
    that builder, so a second engine cannot appear without the
    protection — an engine built anywhere else, or this one built
    without the flag, fails here.
    """
    sources = sorted((BACKEND / "app").rglob("*.py"))
    sources += sorted((BACKEND / "alembic").rglob("*.py"))
    sources += sorted((BACKEND / "scripts").rglob("*.py"))
    offenders: list[str] = []
    built: list[str] = []
    for path in sources:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            function = node.func
            is_builder = (
                (isinstance(function, ast.Name)
                 and function.id == "create_engine")
                or (isinstance(function, ast.Attribute)
                    and function.attr == "create_engine"))
            if not is_builder:
                continue
            where = f"{path.relative_to(BACKEND)}:{node.lineno}"
            built.append(where)
            hidden = any(
                keyword.arg == "hide_parameters"
                and isinstance(keyword.value, ast.Constant)
                and keyword.value.value is True
                for keyword in node.keywords)
            if not hidden:
                offenders.append(f"{where}: built without hide_parameters")
            if str(path.relative_to(BACKEND)) != "app/core/database.py":
                offenders.append(f"{where}: built outside app/core/database.py")
    assert built, "no create_engine call found under the searched paths"
    assert not offenders, (
        "engines the application builds without hiding statement values:"
        f" {offenders}")


#: One migration, for a throwaway script location, that fails with a
#: bound value: it inserts into a table that does not exist.
_LOG_PROBE_REVISION = '''"""Fail with a bound value."""
from alembic import op
import sqlalchemy as sa

revision = "wo04_log_probe"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Insert into a table that does not exist."""
    op.get_bind().execute(
        sa.text("INSERT INTO wo04_no_such_table (note) VALUES (:note)"),
        {"note": "quayside-lantern-4c7e-91f3"})
'''


def test_migration_environment_hides_statement_values(
        tmp_path: Path) -> None:
    """The migration environment's engine hides a failed statement's values.

    A throwaway script location holds the repository's own ``env.py``
    and one migration that inserts a value into a table that does not
    exist. Running it fails, and the error's text and its formatted
    traceback hold neither the value nor a ``parameters:`` section.
    """
    import shutil

    script_dir = tmp_path / "alembic_log_probe"
    (script_dir / "versions").mkdir(parents=True)
    shutil.copy(
        BACKEND / "alembic" / "env.py", script_dir / "env.py")
    shutil.copy(
        BACKEND / "alembic" / "script.py.mako",
        script_dir / "script.py.mako")
    (script_dir / "versions" / "wo04_log_probe.py").write_text(
        _LOG_PROBE_REVISION, encoding="utf-8")
    config = _alembic_config(f"sqlite:///{tmp_path / 'alembic_log_probe.db'}")
    config.set_main_option("script_location", str(script_dir))

    with pytest.raises(DBAPIError) as caught:
        command.upgrade(config, "head")
    error = caught.value
    assert isinstance(error.orig, Exception)
    assert "no such table: wo04_no_such_table" in str(error.orig)
    _assert_no_statement_values(
        _texts_a_log_can_carry(error), "a failed migration statement")
