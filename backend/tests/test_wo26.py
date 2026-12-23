"""WO-26 S1: an append-only audit log, one record seam, and its read.

The contract tests of BUILD-ORDER.md §WO-26 for slice S1 — AC-1, AC-2,
AC-4 and AC-5. Slice S2 (AC-3, the pinned list of actions proved
through the API) is not this file's.

What each criterion is held to, and where:

* AC-1 — ``test_ac_1`` reads the policy module's own statements (both
  legs); ``test_ac_1_postgres`` runs every statement that could change
  history — update, delete, truncate, the upsert and merge paths, a
  truncate cascading from a referenced table — as every role that
  could issue it; ``test_ac_1_session_api_postgres`` does the same
  through the session API, reads the catalog, and proves the guard
  cannot be silenced by a replication role, switched off by the request
  role, or left off by a planted grant.
* AC-2 — ``test_ac_2`` is the seam's contract; ``test_ac_2_one_door``
  scans the application's syntax tree for a second door into the table
  and proves the scanner sees each kind first; ``test_ac_2_writers``
  drives every writer of today through the API and the CLI.
* AC-4 — ``test_ac_4`` is the seam's refusal of an address, a token and
  free text, with an acceptance on the other side of each rule;
  ``test_ac_4_actions`` runs the actions with canary content and scans
  every column, after proving the scanner goes red on a planted canary.
* AC-5 — ``test_ac_5`` (who reads, the filters, the foreign project),
  ``test_ac_5_paging``, ``test_ac_5_validation`` and
  ``test_ac_5_export``.

Fixtures are invented: no network, no key, no real address.
"""

from __future__ import annotations

import ast
import base64
import csv
import dataclasses
import datetime
import inspect
import io
import json
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import conftest as the_bootstrap
import jwt as pyjwt
import pytest
from audit_scratch import guard_armed, purge_audit_events
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
APP_DIR = BACKEND / "app"
VERSIONS_DIR = BACKEND / "alembic" / "versions"

# The fixture Supabase project. The URL is never contacted: the JWKS
# fetcher and the Admin API seam are in-memory stubs.
SUPABASE_URL = "https://portal-wo26-test.supabase.co"
ISSUER = f"{SUPABASE_URL}/auth/v1"
AUDIENCE = "authenticated"
_NOW = int(time.time())
# Deliberately not key-shaped: no suite file carries a literal that
# looks like a real secret.
SERVICE_KEY_SENTINEL = "service-key-set-for-test"
INVITATION_BASE = "https://portal.example.com"
INVITEE = "first.client@example.com"

# The guard, by the names the policy module gives it.
GUARD = "audit_events_append_only_guard"
GUARD_FUNCTION = "refuse_audit_events_change"
#: The word the guard's refusal carries, and no other refusal does.
GUARD_TEXT = "append-only"
MIGRATION = "0010_audit_log_seam.py"
AUDIT = "/api/v1/admin/audit"
EXPORT = "/api/v1/admin/audit/export"
#: The non-superuser, non-owner role the third-party refusal cases use.
THIRD_ROLE = "wo26_third_shape"

#: The page's keys, and every item's.
PAGE_KEYS = ["has_newer", "has_older", "items", "next_after", "next_before"]
ITEM_KEYS = [
    "action", "actor_type", "actor_user_id", "created_at", "details",
    "id", "object_id", "object_type", "project_id", "request_id",
]
CSV_HEADER = [
    "created_at", "id", "actor_type", "actor_user_id", "action",
    "object_type", "object_id", "project_id", "request_id", "details",
]
#: The page-size limits, in the order a client meets them.
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
#: The most events one export holds; above it the export is refused.
EXPORT_MAX_ROWS = 10_000

_T0 = datetime.datetime(
    2026, 12, 1, 12, 0, 0, tzinfo=datetime.UTC)
_SECOND = datetime.timedelta(seconds=1)

# The canaries AC-4 hunts for: an address, a token-shaped string and a
# sentence. The address is split into its two halves as well, so a
# detail that kept either half would fail too.
CANARY_EMAIL = "canary.person@example.com"
CANARY_TOKEN = "Xk7CanaryTokenShape0123456789AbCdEfGhIjKlMnOp"
CANARY_SENTENCE = "the client said the budget is confidential and left"
CANARIES: tuple[str, ...] = (
    CANARY_EMAIL, "canary.person", "example.com",
    CANARY_TOKEN, CANARY_SENTENCE,
)


# --------------------------------------------------------------------------
# Key pair and token minting, all in memory (the WO-06 pattern)
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _SigningKey:
    """One test signing key: its id, private key and public JWK."""

    kid: str
    private: Any
    jwk: dict[str, Any]


def _ec_key(kid: str) -> _SigningKey:
    """Return a fresh EC P-256 signing key pair as a JWKS entry."""
    private = ec.generate_private_key(ec.SECP256R1())
    jwk = pyjwt.algorithms.ECAlgorithm.to_jwk(private.public_key(), as_dict=True)
    jwk.update({"kid": kid, "alg": "ES256", "use": "sig"})
    return _SigningKey(kid, private, jwk)


_EC_KEY = _ec_key("wo26-ec-1")


class _StubJwks:
    """An in-memory JWKS fetcher that never opens a socket."""

    def __call__(self, url: str, timeout: float) -> dict[str, Any]:
        """Return the one test key set forever."""
        return {"keys": [_EC_KEY.jwk]}


def _mint(user: uuid.UUID) -> str:
    """Return one valid ES256 access token for *user*."""
    payload: dict[str, Any] = {
        "iat": _NOW, "exp": _NOW + 3600, "sub": str(user),
        "iss": ISSUER, "aud": AUDIENCE, "role": "authenticated",
    }
    return pyjwt.encode(
        payload, _EC_KEY.private, algorithm="ES256",
        headers={"kid": _EC_KEY.kid})


def _verifier() -> object:
    """Return a ``JWTVerifier`` wired to the in-memory JWKS stub."""
    from app.core.security import JWTVerifier

    return JWTVerifier(SUPABASE_URL, fetch=_StubJwks())


def _client() -> TestClient:
    """Return a client for the factory app with the stub verifier."""
    from app.auth import dependencies
    from app.main import create_app

    application = create_app()
    application.dependency_overrides[
        dependencies.get_jwt_verifier] = _verifier
    return TestClient(application, raise_server_exceptions=False)


def _auth(token: str) -> dict[str, str]:
    """Return the Authorization header carrying *token*."""
    return {"Authorization": f"Bearer {token}"}


def _bearer(user: uuid.UUID) -> dict[str, str]:
    """Return the Authorization header for *user*'s fresh token."""
    return _auth(_mint(user))


def _assert_error_shape(
    response: object, *, status: int, code: str,
) -> dict[str, Any]:
    """Assert one response is the WO-02 error shape with the given code.

    Args:
        response: The ``TestClient`` response to judge.
        status: The exact status code expected.
        code: The machine error code expected in the body.

    Returns:
        The parsed JSON body, for further assertions.
    """
    assert response.status_code == status, (
        f"expected {status}, got {response.status_code}: {response.text}")
    body = response.json()
    assert sorted(body) == ["error", "request_id"], body
    assert sorted(body["error"]) == ["code", "message"], body
    assert body["error"]["code"] == code, body
    assert body["request_id"] == response.headers["X-Request-Id"]
    return body


# --------------------------------------------------------------------------
# The database world: two organisations, every membership shape
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _World:
    """Every id the two-organisation world seeds."""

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


def _alembic_config(url: str) -> object:
    """Return an Alembic configuration pinned to one database URL."""
    from alembic.config import Config

    config = Config(str(BACKEND / "alembic.ini"))
    config.attributes["sqlalchemy_url"] = url
    return config


def _migrate(url: str) -> None:
    """Prepare the schema at *url*: migrations on Postgres, DDL on SQLite."""
    from alembic import command
    from app.core import database
    from app.models import Base

    database.configure_database(url)
    if the_bootstrap.IS_POSTGRES:
        command.upgrade(_alembic_config(url), "head")
    else:
        Base.metadata.create_all(database.get_engine())


def _url(tmp_path: Path, name: str) -> str:
    """Return the suite's database on Postgres, a scratch file on SQLite."""
    if the_bootstrap.IS_POSTGRES:
        return the_bootstrap.TEST_DATABASE_URL
    return f"sqlite:///{tmp_path / f'wo26_{name}.db'}"


def _seed_world() -> _World:
    """Seed the two-organisation world through the service factory."""
    from app.core import database
    from app.models import Client, Organisation, OrgMember, Project, ProjectMember

    world = _World(
        org_a=uuid.uuid4(), org_b=uuid.uuid4(),
        owner_a=uuid.uuid4(), admin_a=uuid.uuid4(),
        analyst_a=uuid.uuid4(), viewer_a=uuid.uuid4(),
        suspended_a=uuid.uuid4(), owner_b=uuid.uuid4(),
        client_a=uuid.uuid4(), client_b=uuid.uuid4(),
        project_a1=uuid.uuid4(), project_a2=uuid.uuid4(),
        project_b1=uuid.uuid4(), client_user_a1=uuid.uuid4(),
        suspended_client_a1=uuid.uuid4(),
    )
    with database.SessionLocal() as session:
        session.add(Organisation(
            id=world.org_a, name="Alpha",
            slug=f"alpha-{uuid.uuid4().hex}"))
        session.add(Organisation(
            id=world.org_b, name="Beta",
            slug=f"beta-{uuid.uuid4().hex}"))
        session.flush()
        for user, role, status in (
            (world.owner_a, "owner", "active"),
            (world.admin_a, "admin", "active"),
            (world.analyst_a, "analyst", "active"),
            (world.viewer_a, "viewer", "active"),
            (world.suspended_a, "viewer", "suspended"),
        ):
            session.add(OrgMember(
                id=uuid.uuid4(), organisation_id=world.org_a,
                user_id=user, role=role, status=status))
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
        session.commit()
    return world


def _assert_table_empty(model: object) -> None:
    """Fail when *model*'s table holds a row."""
    from app.core import database

    with database.SessionLocal() as session:
        remaining = session.execute(
            select(func.count()).select_from(model)).scalar_one()
    assert remaining == 0, (
        f"{model.__tablename__} still holds {remaining} row(s) after cleanup")


def _purge_world(world: _World) -> None:
    """Delete everything the world seeded, and prove nothing remains."""
    from app.core import database
    from app.models import (
        AuditEvent,
        Client,
        Invitation,
        Organisation,
        OrgMember,
        Project,
        ProjectMember,
        RateLimitBucket,
    )

    orgs = (world.org_a, world.org_b)
    # the guard refuses the delete otherwise: this is the one way a test
    # empties the audit table (tests/audit_scratch.py)
    purge_audit_events(delete(AuditEvent).where(
        AuditEvent.organisation_id.in_(orgs)))
    with database.SessionLocal() as session:
        for model in (Invitation, ProjectMember, Project, Client, OrgMember):
            session.execute(delete(model).where(
                model.organisation_id.in_(orgs)))
        session.execute(delete(Organisation).where(
            Organisation.id.in_(orgs)))
        session.execute(delete(RateLimitBucket))
        session.commit()
    for model in (Organisation, OrgMember, Client, Project, ProjectMember,
                  Invitation, AuditEvent):
        _assert_table_empty(model)


@contextmanager
def _database_world(tmp_path: Path, name: str) -> Iterator[_World]:
    """Prepare the database, seed the world, and leave nothing behind.

    Args:
        tmp_path: The test's scratch directory (SQLite leg).
        name: The database's file name on the SQLite leg.

    Yields:
        The seeded world.
    """
    from app.core import database

    _migrate(_url(tmp_path, name))
    world = _seed_world()
    try:
        yield world
    finally:
        _purge_world(world)
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)


@contextmanager
def _empty_database(tmp_path: Path, name: str) -> Iterator[None]:
    """Prepare an empty database: tables, no rows.

    Args:
        tmp_path: The test's scratch directory (SQLite leg).
        name: The database's file name on the SQLite leg.
    """
    from app.core import database

    _migrate(_url(tmp_path, name))
    try:
        yield
    finally:
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)


def _rows(url: str, statement: str, **params: object) -> list[tuple]:
    """Run one statement on *url* and return every row it yields."""
    from sqlalchemy import create_engine

    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return [tuple(row) for row in connection.execute(
                text(statement), params)]
    finally:
        engine.dispose()


def _scalar(url: str, statement: str, **params: object) -> object:
    """Run one statement on *url* and return its single value."""
    return _rows(url, statement, **params)[0][0]


def _columns(url: str) -> list[str]:
    """Return the audit table's column names, on the suite's dialect."""
    if the_bootstrap.IS_POSTGRES:
        rows = _rows(
            url,
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = 'audit_events'")
    else:
        from app.core import database

        with database.SessionLocal() as session:
            rows = [(row[1],) for row in session.execute(
                text("PRAGMA table_info(audit_events)"))]
    return [row[0] for row in rows]


def _append(**columns: object) -> uuid.UUID:
    """Insert one audit row through the service path; return its id.

    The columns a probe always names have defaults here; every keyword
    overrides one.
    """
    from app.core import database
    from app.models import AuditEvent

    event_id = columns.pop("id", uuid.uuid4())
    columns.setdefault("action", "probe.created")
    columns.setdefault("object_type", "probe")
    columns.setdefault("details", {})
    with database.SessionLocal() as session:
        session.add(AuditEvent(id=event_id, **columns))
        session.commit()
    return event_id


def _snapshot(event_id: uuid.UUID) -> dict[str, Any] | None:
    """Return every column of one audit row, or ``None`` when it is gone."""
    from app.core import database
    from app.models import AuditEvent

    with database.SessionLocal() as session:
        event = session.get(AuditEvent, event_id)
        if event is None:
            return None
        return {column.name: getattr(event, column.name)
                for column in AuditEvent.__table__.columns}


def _events(organisation_id: uuid.UUID) -> list[dict[str, Any]]:
    """Return one organisation's audit rows as dicts, oldest first."""
    from app.core import database
    from app.models import AuditEvent

    with database.SessionLocal() as session:
        rows = session.scalars(
            select(AuditEvent)
            .where(AuditEvent.organisation_id == organisation_id)
            .order_by(AuditEvent.created_at, AuditEvent.id)
        ).all()
        return [
            {column.name: getattr(row, column.name)
             for column in AuditEvent.__table__.columns}
            for row in rows
        ]


# --------------------------------------------------------------------------
# AC-1 — the database keeps the record honest
# --------------------------------------------------------------------------


def test_ac_1() -> None:
    """AC-1, the statements: one guard, every event, armed always.

    The policy module that owns ``audit_events`` declares its guard by
    name; the statements it applies drop the trigger if it exists,
    create it once for ``UPDATE``, ``DELETE`` and ``TRUNCATE`` —
    statement-level, so a statement is refused whatever rows it would
    touch — and arm it to fire whatever the replication role is. The
    function raises with SQLSTATE ``42501``, reads no row, is a
    ``SECURITY DEFINER`` function with an empty ``search_path``, and is
    executable by nobody but its owner: firing a trigger needs no
    EXECUTE privilege, so none is granted. The request role's grant is
    ``SELECT, INSERT`` and nothing else; the module's ``remove`` takes
    the guard away before anything that depends on it, and the
    migration applies the package after its columns exist and takes
    the guard away before it drops them.
    """
    from app.core.rls import member_policies

    assert member_policies.DML_GRANTS["audit_events"] == "SELECT, INSERT", (
        "the request role holds more than INSERT and SELECT"
    )
    assert member_policies.TRIGGERS == {"audit_events": GUARD}, (
        "the member-policy module must name exactly one guard,"
        f" on audit_events: {member_policies.TRIGGERS}"
    )
    statements = member_policies.trigger_statements("audit_events")
    assert statements == (
        f'DROP TRIGGER IF EXISTS "{GUARD}" ON public."audit_events"',
        f'CREATE TRIGGER "{GUARD}" BEFORE UPDATE OR DELETE OR TRUNCATE'
        ' ON public."audit_events" FOR EACH STATEMENT EXECUTE FUNCTION'
        f" portal_rls.{GUARD_FUNCTION}()",
        f'ALTER TABLE public."audit_events" ENABLE ALWAYS TRIGGER "{GUARD}"',
    ), statements

    definition = member_policies.TRIGGER_FUNCTIONS["audit_events"]
    for expected in (
        f"CREATE OR REPLACE FUNCTION portal_rls.{GUARD_FUNCTION}()",
        "RETURNS trigger", "LANGUAGE plpgsql", "SECURITY DEFINER",
        "SET search_path = ''", "RAISE EXCEPTION",
        "ERRCODE = '42501'", "TG_OP",
    ):
        assert expected in definition, f"the guard lacks: {expected}"
    # the refusal names the operation and nothing of any row
    assert not any(token in definition for token in ("OLD.", "NEW.")), (
        "the guard reads a row: it must refuse the statement, not judge it"
    )

    privileges = member_policies.trigger_function_statements()
    assert privileges == (
        definition,
        f"REVOKE ALL ON FUNCTION portal_rls.{GUARD_FUNCTION}()"
        " FROM PUBLIC, anon",
    ), privileges

    removal = inspect.getsource(member_policies.remove_audit_guard)
    assert 'DROP TRIGGER IF EXISTS' in removal, removal
    assert 'TRIGGERS["audit_events"]' in removal, removal
    assert "DROP FUNCTION IF EXISTS" in removal, removal
    # the trigger before the function: a function a trigger depends on
    # cannot drop first
    assert removal.index("DROP TRIGGER IF EXISTS") < removal.index(
        "DROP FUNCTION IF EXISTS"), removal
    assert "remove_audit_guard" in inspect.getsource(member_policies.remove)

    # the migration: the columns, the rule and the package in one
    # transaction; the guard, then the rule and the columns, back out
    source = (VERSIONS_DIR / MIGRATION).read_text(encoding="utf-8")
    tree = ast.parse(source)
    bodies = {
        node.name: node for node in tree.body
        if isinstance(node, ast.FunctionDef)
    }
    assert set(bodies) >= {"upgrade", "downgrade"}, sorted(bodies)

    def _calls(function: ast.FunctionDef) -> list[str]:
        """Return the names of the calls *function* makes, in source order."""
        calls: list[tuple[int, str]] = []
        for node in ast.walk(function):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Attribute):
                calls.append((node.lineno, node.func.attr))
            elif isinstance(node.func, ast.Name):
                calls.append((node.lineno, node.func.id))
        return [name for _line, name in sorted(calls)]

    upgrade_calls = _calls(bodies["upgrade"])
    assert upgrade_calls.count("add_column") == 2, upgrade_calls
    assert "create_check_constraint" in upgrade_calls, upgrade_calls
    assert upgrade_calls.index("apply_rls") > max(
        upgrade_calls.index(name)
        for name in ("add_column", "create_check_constraint")
    ), (
        "the upgrade must apply the policy package after the columns exist:"
        f" {upgrade_calls}"
    )
    downgrade_calls = _calls(bodies["downgrade"])
    assert downgrade_calls.index("remove_audit_guard") < min(
        downgrade_calls.index(name)
        for name in ("drop_constraint", "drop_column")
    ), downgrade_calls
    assert 'revision = "0010"' in source, "the chain is not 0009 -> 0010"
    assert 'down_revision = "0009"' in source, "the chain is not 0009 -> 0010"


#: Every statement that could change history, by name.
_HISTORY_STATEMENTS: dict[str, str] = {
    "UPDATE": "UPDATE public.audit_events SET action = 'tampered.x'"
              " WHERE id = :id",
    "UPDATE_NO_ROWS": "UPDATE public.audit_events SET action = 'tampered.x'"
                      " WHERE false",
    "DELETE": "DELETE FROM public.audit_events WHERE id = :id",
    "DELETE_NO_ROWS": "DELETE FROM public.audit_events WHERE false",
    "TRUNCATE": "TRUNCATE public.audit_events",
    "TRUNCATE_CASCADE": "TRUNCATE public.projects CASCADE",
    "UPSERT": "INSERT INTO public.audit_events (id, organisation_id,"
              " action, object_type, details, created_at)"
              " VALUES (:id, :org, 'probe.created', 'probe', '{}', now())"
              " ON CONFLICT (id) DO UPDATE SET action = 'tampered.x'",
    "MERGE_UPDATE": "MERGE INTO public.audit_events a"
                    " USING (VALUES (:id)) AS s(id) ON a.id = s.id"
                    " WHEN MATCHED THEN UPDATE SET action = 'tampered.x'",
    "MERGE_DELETE": "MERGE INTO public.audit_events a"
                    " USING (VALUES (:id)) AS s(id) ON a.id = s.id"
                    " WHEN MATCHED THEN DELETE",
}

#: Who issues the statement: the request role as it really is; the
#: request role with the privileges of an update-capable table planted
#: on it, so the guard and not the grant is what refuses; the table
#: owner (the service path); and a third role — not the owner, not a
#: superuser — holding every privilege a hand-grant could give it.
_ROLES = (
    "authenticated", "authenticated_planted", "owner", "third",
)


@contextmanager
def _as(role: str, url: str, subject: uuid.UUID) -> Iterator[Session]:
    """Open a session that runs as *role*.

    Args:
        role: One of ``_ROLES``.
        url: The scratch database's URL.
        subject: The subject the request roles act as.

    Yields:
        A session; it is rolled back and closed on exit, whatever
        happened inside.
    """
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    from app.core import database

    engine = None
    if role.startswith("authenticated"):
        session = database.bind_request_subject(
            database.RequestSessionLocal(), subject)
    elif role == "owner":
        session = database.SessionLocal()
    else:
        service_url = make_url(url).set(
            username=THIRD_ROLE).render_as_string(hide_password=False)
        engine = create_engine(service_url)
        session = Session(engine)
    try:
        yield session
    finally:
        session.rollback()
        session.close()
        if engine is not None:
            engine.dispose()


def _plant(role: str, url: str) -> None:
    """Hand *role* everything a hand-grant could, on the audit table."""
    from sqlalchemy import create_engine

    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            if role == "third":
                connection.execute(text(
                    f'DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles'
                    f"  WHERE rolname = '{THIRD_ROLE}') THEN"
                    f"  EXECUTE format('CREATE ROLE %I LOGIN BYPASSRLS',"
                    f"   '{THIRD_ROLE}');"
                    f" END IF; END $$"))
                connection.execute(text(
                    f'GRANT USAGE ON SCHEMA public TO "{THIRD_ROLE}"'))
                grantee = f'"{THIRD_ROLE}"'
            else:
                grantee = "authenticated"
            connection.execute(text(
                "GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE"
                f" ON TABLE public.audit_events TO {grantee}"))
    finally:
        engine.dispose()


def _unplant(role: str, url: str) -> None:
    """Take back what ``_plant`` gave, and prove the grant is level again."""
    from sqlalchemy import create_engine

    from app.core.rls import apply_rls

    engine = create_engine(url)
    try:
        if role == "third":
            with engine.begin() as connection:
                connection.execute(text(f'DROP OWNED BY "{THIRD_ROLE}"'))
                connection.execute(text(
                    f'DROP ROLE IF EXISTS "{THIRD_ROLE}"'))
        else:
            with engine.begin() as connection:
                apply_rls(connection)
    finally:
        engine.dispose()
    holds = _rows(
        url,
        "SELECT privilege_type FROM information_schema.role_table_grants"
        " WHERE grantee = 'authenticated' AND table_schema = 'public'"
        " AND table_name = 'audit_events' ORDER BY privilege_type")
    assert [row[0] for row in holds] == ["INSERT", "SELECT"], (
        "authenticated holds more than INSERT and SELECT on audit_events"
        f" after levelling: {holds}"
    )


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the append-only proof needs the Postgres leg",
)
@pytest.mark.parametrize("statement", sorted(_HISTORY_STATEMENTS))
@pytest.mark.parametrize("role", _ROLES)
def test_ac_1_postgres(role: str, statement: str) -> None:
    """AC-1, live: one role issues one statement, and history stands.

    For every role that could issue it and every statement that could
    change history: the statement is refused — by the missing privilege
    for the request role as it really is, by the guard for every role
    that holds the privilege, the table owner included — and the row is
    afterwards exactly what it was when it was inserted. A truncate
    aimed at a referenced table takes nothing with it.
    """
    from app.core import database
    from app.models import Project

    url = the_bootstrap.TEST_DATABASE_URL
    _migrate(url)
    world = _seed_world()
    event_id = _append(
        organisation_id=world.org_a, project_id=world.project_a1,
        action="probe.created", object_type="probe",
        object_id=str(world.project_a1), details={"fields": "title"})
    params = {"id": event_id, "org": world.org_a}
    if role in ("authenticated_planted", "third"):
        _plant(role, url)
    try:
        if role == "third":
            # the privilege is really there, and the role may not so much
            # as enter the guard's schema: what refuses below is the guard
            for privilege in ("UPDATE", "DELETE", "TRUNCATE"):
                assert _scalar(
                    url,
                    "SELECT has_table_privilege(:role, :table, :privilege)",
                    role=THIRD_ROLE, table="public.audit_events",
                    privilege=privilege) is True, privilege
            assert _scalar(
                url, "SELECT has_function_privilege(:role, :function,"
                     " 'EXECUTE')",
                role=THIRD_ROLE,
                function=f"portal_rls.{GUARD_FUNCTION}()") is False
        before = _snapshot(event_id)
        assert before is not None, "the probe row was not inserted"
        with _as(role, url, world.owner_a) as session, pytest.raises(DBAPIError) as refused:
            session.execute(text(_HISTORY_STATEMENTS[statement]), params)
        original = str(refused.value.orig)
        assert getattr(refused.value.orig, "sqlstate", None) == "42501", (
            f"{role} / {statement} was refused for another reason: {original}"
        )
        # the cascade statement names another table first, so a role
        # without privileges on it is refused before the cascade ever
        # reaches the audit table — a refusal all the same; the owner,
        # who may truncate the named table, is refused by the guard
        # itself, which is the deeper proof
        if role == "authenticated" or statement == "TRUNCATE_CASCADE":
            acceptable = (GUARD_TEXT, "permission denied")
        else:
            acceptable = (GUARD_TEXT,)
        assert any(text in original.lower() for text in acceptable), (
            f"{role} / {statement} was refused by neither"
            f" {acceptable}: {original}"
        )
        assert _snapshot(event_id) == before, (
            f"{role} / {statement} changed the row"
        )
        with database.SessionLocal() as session:
            assert session.get(Project, world.project_a1) is not None, (
                f"{role} / {statement} removed the project the row names"
            )
    finally:
        if role in ("authenticated_planted", "third"):
            _unplant(role, url)
        _purge_world(world)
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the append-only proof needs the Postgres leg",
)
def test_ac_1_session_api_postgres() -> None:
    """AC-1 through the session API, the catalog, and what cannot silence it.

    Through the session API — an attribute change and a flush, a
    delete, an ``update()`` and a ``delete()`` statement — the owner's
    own session is refused. The catalog holds exactly one guard, armed
    to fire always; ``session_replication_role = replica`` cannot
    silence it, and the test shows why by doing the same delete under
    the guard's default mode, inside a transaction it rolls back. The
    request role cannot switch the guard off, and ``apply_rls`` levels
    a planted grant and re-arms a guard someone disabled.
    """
    from sqlalchemy import create_engine

    from app.core import database
    from app.core.rls import apply_rls
    from app.models import AuditEvent

    url = the_bootstrap.TEST_DATABASE_URL
    _migrate(url)
    world = _seed_world()
    event_id = _append(
        organisation_id=world.org_a, project_id=world.project_a1)
    engine = create_engine(url)
    try:
        before = _snapshot(event_id)
        assert before is not None, "the probe row was not inserted"
        assert guard_armed(), "the guard is not armed at head"

        def _edit(session: Session) -> None:
            """Change one attribute of the row and flush."""
            event = session.get(AuditEvent, event_id)
            assert event is not None
            event.action = "tampered.updated"
            session.flush()

        def _remove(session: Session) -> None:
            """Mark the row deleted and flush."""
            event = session.get(AuditEvent, event_id)
            assert event is not None
            session.delete(event)
            session.flush()

        attempts: tuple[tuple[str, Callable[[Session], object]], ...] = (
            ("an attribute change", _edit),
            ("session.delete", _remove),
            ("update()", lambda session: session.execute(
                update(AuditEvent).where(AuditEvent.id == event_id)
                .values(action="tampered.updated"))),
            ("delete()", lambda session: session.execute(
                delete(AuditEvent).where(AuditEvent.id == event_id))),
        )
        for what, attempt in attempts:
            with (pytest.raises(DBAPIError) as refused,
                  database.SessionLocal() as session):
                attempt(session)
            original = str(refused.value.orig).lower()
            assert GUARD_TEXT in original, (
                f"{what} was not refused by the guard: {original}")
        assert _snapshot(event_id) == before, "the session API changed the row"

        # the catalog: one guard, armed always, on the one table
        triggers = _rows(
            url,
            "SELECT tgname, tgenabled, pg_get_triggerdef(t.oid),"
            " n.nspname, c.relname, c.relkind"
            " FROM pg_trigger t"
            " JOIN pg_class c ON c.oid = t.tgrelid"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE NOT tgisinternal AND t.tgfoid ="
            f" 'portal_rls.{GUARD_FUNCTION}()'::regprocedure")
        assert len(triggers) == 1, triggers
        name, enabled, definition, schema, table, kind = triggers[0]
        assert (name, enabled, schema, table, kind) == (
            GUARD, "A", "public", "audit_events", "r"), triggers[0]
        # the catalog renders the events in its own order; all three
        # must be there, statement-level, before the operation
        assert definition.index("BEFORE") < definition.index("DELETE"), (
            definition)
        for event in ("DELETE", "UPDATE", "TRUNCATE"):
            assert event in definition, definition
        assert "FOR EACH STATEMENT" in definition, definition
        on_table = _rows(
            url,
            "SELECT tgname FROM pg_trigger"
            " WHERE tgrelid = 'public.audit_events'::regclass"
            " AND NOT tgisinternal")
        assert on_table == [(GUARD,)], (
            f"audit_events carries a trigger the policy module does not"
            f" declare: {on_table}"
        )
        functions = _rows(
            url,
            "SELECT p.prosecdef, p.proconfig, r.rolbypassrls"
            " FROM pg_proc p JOIN pg_roles r"
            "   ON r.rolname = pg_get_userbyid(p.proowner)"
            f" WHERE p.oid = 'portal_rls.{GUARD_FUNCTION}()'::regprocedure")
        assert len(functions) == 1, "the guard function is missing"
        assert functions[0][0] is True, "the guard is not SECURITY DEFINER"
        assert functions[0][2] is True, (
            "the guard's owner does not bypass row-level security")
        assert any(item.startswith("search_path=")
                   for item in (functions[0][1] or [])), functions[0][1]
        for client in ("anon", "authenticated"):
            assert _scalar(
                url, "SELECT has_function_privilege(:role, :function,"
                     " 'EXECUTE')",
                role=client, function=f"portal_rls.{GUARD_FUNCTION}()",
            ) is False, f"{client} may execute the guard"

        # a replication role cannot silence it: ENABLE ALWAYS
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                connection.execute(text(
                    "SET LOCAL session_replication_role = replica"))
                with pytest.raises(DBAPIError) as refused:
                    connection.execute(text(
                        "DELETE FROM public.audit_events WHERE id = :id"),
                        {"id": event_id})
                assert GUARD_TEXT in str(refused.value.orig).lower()
            finally:
                transaction.rollback()
            # and why ALWAYS: under the guard's default mode the same
            # delete goes through — here inside a transaction that is
            # rolled back, the guard's state with it
            transaction = connection.begin()
            try:
                connection.execute(text(
                    "ALTER TABLE public.audit_events"
                    f' ENABLE TRIGGER "{GUARD}"'))
                connection.execute(text(
                    "SET LOCAL session_replication_role = replica"))
                result = connection.execute(text(
                    "DELETE FROM public.audit_events WHERE id = :id"),
                    {"id": event_id})
                assert result.rowcount == 1, (
                    "the comparison no longer shows why the guard is"
                    " armed to fire always")
            finally:
                transaction.rollback()
        assert _snapshot(event_id) == before, (
            "the rolled-back comparison changed the row"
        )
        assert guard_armed(), (
            "the rolled-back comparison left the guard disarmed"
        )

        # the request role cannot switch the guard off: it owns nothing
        with (database.open_request_session(world.owner_a) as session,
              pytest.raises(DBAPIError) as refused):
            session.execute(text(
                "ALTER TABLE public.audit_events"
                f' DISABLE TRIGGER "{GUARD}"'))
        assert "must be owner" in str(refused.value.orig).lower(), (
            refused.value.orig
        )
        assert guard_armed()

        # levelling: a planted grant is revoked and a disabled guard is
        # re-armed by the same entry point every migration runs
        with engine.begin() as connection:
            connection.execute(text(
                "GRANT UPDATE, DELETE, TRUNCATE ON TABLE public.audit_events"
                " TO authenticated"))
            connection.execute(text(
                "ALTER TABLE public.audit_events"
                f' DISABLE TRIGGER "{GUARD}"'))
        assert not guard_armed(), "the planted disable did not take"
        with engine.begin() as connection:
            apply_rls(connection)
        assert guard_armed(), "apply_rls did not re-arm the guard"
        _unplant("authenticated_planted", url)
        with pytest.raises(DBAPIError), database.SessionLocal() as session:
            session.execute(text(
                "DELETE FROM public.audit_events WHERE id = :id"),
                {"id": event_id})
        assert _snapshot(event_id) == before
    finally:
        engine.dispose()
        _purge_world(world)
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)


# --------------------------------------------------------------------------
# AC-2 — one seam, and the only door
# --------------------------------------------------------------------------

#: The seam, the one module that constructs the model.
_SEAM = "app/audit/recorder.py"
#: The one module that reads the model for a route.
_READERS = frozenset({"app/audit/reader.py"})
#: The model's own definition and its re-export.
_MODEL_FILES = frozenset({"app/models/tenants.py", "app/models/__init__.py"})
#: The policy modules that must spell the table out, to emit SQL about it.
_TABLE_FILES = frozenset({
    "app/core/rls/member_policies.py", "app/core/rls/foundation.py",
})
#: The calls a statement or a session write a model through.
_WRITE_CALLS = frozenset({
    "add", "add_all", "merge", "insert", "delete", "update",
    "bulk_insert_mappings", "bulk_save_objects", "bulk_update_mappings",
})


def _docstrings(tree: ast.AST) -> set[int]:
    """Return the ids of every docstring node in *tree*."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef
                       | ast.AsyncFunctionDef):
            first = node.body[0] if node.body else None
            if (isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                found.add(id(first.value))
    return found


def _bindings(tree: ast.AST) -> tuple[set[str], set[str]]:
    """Return the names *tree* binds to the audit model and to its module.

    Returns:
        The local names bound straight to the class (``from app.models
        import AuditEvent as AE`` binds ``AE``) and the local names
        bound to the module that holds it (``from app import models``).
    """
    aliases: set[str] = set()
    roots: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        for alias in node.names:
            if node.module in ("app.models", "app.models.tenants") \
                    and alias.name == "AuditEvent":
                aliases.add(alias.asname or alias.name)
            elif node.module == "app" and alias.name == "models":
                roots.add(alias.asname or alias.name)
    return aliases, roots


def _offences(source: str) -> set[str]:
    """Return every kind of door into the audit table *source* holds.

    Args:
        source: One module's text.

    Returns:
        The kinds of finding, as a set; empty for an innocent module.
    """
    tree = ast.parse(source)
    prose = _docstrings(tree)
    aliases, roots = _bindings(tree)
    found: set[str] = set()

    def _is_model(node: ast.AST) -> bool:
        """Return whether *node* is a name that resolves to the model."""
        if isinstance(node, ast.Name):
            return node.id == "AuditEvent" or node.id in aliases
        if isinstance(node, ast.Attribute):
            return node.attr in roots | {"AuditEvent"}
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if _imports_model(node):
                found.add("imports the model")
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and id(node) not in prose:
            lowered = node.value.lower()
            if "audit_events" in lowered:
                found.add("names the table in a string")
            if "auditevent" in lowered:
                found.add("names the model in a string")
        if isinstance(node, ast.Call):
            if _is_model(node.func):
                found.add("constructs the model")
            called = (node.func.attr if isinstance(node.func, ast.Attribute)
                      else getattr(node.func, "id", ""))
            if called in _WRITE_CALLS:
                written = [*node.args, *(keyword.value for keyword in node.keywords)]
                if any(_is_model(inner) for arg in written
                       for inner in ast.walk(arg)):
                    found.add("writes through a session call")
        elif _is_model(node):
            found.add("mentions the model")
    return found


def _imports_model(node: ast.ImportFrom) -> bool:
    """Return whether the import *node* binds a name to the audit model."""
    return node.module in ("app.models", "app.models.tenants") and any(
        alias.name == "AuditEvent" for alias in node.names)


def _constructions(source: str) -> int:
    """Return how many times *source* calls the audit model's class."""
    tree = ast.parse(source)
    aliases, _roots = _bindings(tree)
    return sum(
        1 for node in ast.walk(tree)
        if isinstance(node, ast.Call) and (
            (isinstance(node.func, ast.Name)
             and node.func.id in aliases | {"AuditEvent"})
            or (isinstance(node.func, ast.Attribute)
                and node.func.attr == "AuditEvent")
        )
    )


def _verdict(path: str, source: str) -> list[str]:
    """Judge one application module for doors into the audit table.

    Args:
        path: The module's path under ``backend/``.
        source: The module's text.

    Returns:
        Every finding, as lines naming the path.
    """
    kinds = _offences(source)
    if path == _SEAM:
        allowed = {"imports the model", "mentions the model",
                   "constructs the model", "writes through a session call"}
    elif path in _MODEL_FILES:
        allowed = kinds - {"writes through a session call"}
    elif path in _READERS:
        allowed = {"imports the model", "mentions the model"}
    elif path in _TABLE_FILES:
        allowed = {"names the table in a string"}
    else:
        allowed = set()
    findings = sorted(kinds - allowed)
    if path == _SEAM and _constructions(source) != 1:
        findings.append("the seam constructs the model more than once")
    return [f"{path}: {finding}" for finding in findings]


def _scan_app() -> list[str]:
    """Return every door into the audit table the application has."""
    findings: list[str] = []
    walked = 0
    for path in sorted(APP_DIR.rglob("*.py")):
        walked += 1
        relative = path.relative_to(BACKEND).as_posix()
        findings.extend(
            _verdict(relative, path.read_text(encoding="utf-8")))
    assert walked >= 60, f"the scan walked only {walked} modules"
    return findings


def test_ac_2_one_door() -> None:
    """AC-2's second half: the seam is the only door into the table.

    The scanner reads the syntax tree of every module under ``app/``:
    a construction of the model, a session or statement call that
    writes it, an import of it, the table's name inside a string — raw
    SQL, an implicit concatenation, a ``Table()`` — anywhere but the
    seam, the model files, the two policy modules that must spell the
    table out and the one reader, is a finding. Before it judges the
    application it proves it sees each kind: every planted snippet is
    flagged, every innocent one is not.
    """
    planted: tuple[tuple[str, str], ...] = (
        ("from app.models import AuditEvent\n"
         "session.add(AuditEvent(action='x.y'))\n", "constructs the model"),
        ("from app.models import AuditEvent as AE\n"
         "session.add(AE(action='x.y'))\n", "constructs the model"),
        ("from app import models as m\n"
         "session.add(m.AuditEvent(action='x.y'))\n", "constructs the model"),
        ("from app import models\n"
         "session.execute(insert(models.AuditEvent).values(action='x'))\n",
         "writes through a session call"),
        ("session.execute(text('INSERT INTO audit_events (id)"
         " VALUES (1)'))\n", "names the table in a string"),
        ("session.execute(text('INSERT INTO audit'\n"
         "                         '_events (id) VALUES (1)'))\n",
         "names the table in a string"),
        ("t = Table('audit_events', metadata, autoload_with=engine)\n"
         "session.execute(t.insert())\n", "names the table in a string"),
        ("t = Table('AuditEvent', metadata, autoload_with=engine)\n",
         "names the model in a string"),
        ("from app.models import AuditEvent\n"
         "session.bulk_insert_mappings(AuditEvent, [{'action': 'x'}])\n",
         "writes through a session call"),
        ("from app.models import AuditEvent\n", "imports the model"),
        ("from app.models.tenants import AuditEvent\n", "imports the model"),
        ("session.merge(AuditEvent(action='x.y'))\n", "constructs the model"),
        ("class Holder:\n    model = AuditEvent\n", "mentions the model"),
    )
    for snippet, expected in planted:
        assert expected in _offences(snippet), (
            f"the scanner is blind to {expected!r}: {snippet!r}")

    innocent: tuple[str, ...] = (
        "client = Client(name='x')\nsession.add(client)\n",
        "from app.audit.recorder import record\n"
        "record(session, organisation_id=org, actor_type='system',\n"
        "       action='project.created', object_type='project')\n",
        "def handler() -> None:\n"
        "    \"\"\"The audit_events table is append-only.\"\"\"\n",
        "logger.info('audit trail written')\n",
        "from app.models import Client, Project\n"
        "session.execute(insert(Project).values(title='x'))\n",
        "from sqlalchemy import Table\n"
        "t = Table('clients', metadata, autoload_with=engine)\n",
    )
    for snippet in innocent:
        assert _offences(snippet) == set(), (
            f"the scanner flags an innocent module: {snippet!r}")

    assert _scan_app() == [], (
        "the application has a second door into audit_events")

    from app.audit import recorder

    assert not hasattr(recorder, "record_event"), (
        "the seam answers to two names: record() is the one")
    calls_seen = 0
    for writer in (
        "app/api/v1/admin_clients.py", "app/api/v1/admin_projects.py",
        "app/api/v1/admin_invitations.py", "app/api/v1/invitations.py",
        "app/cli.py",
    ):
        source = (BACKEND / writer).read_text(encoding="utf-8")
        assert "record_event" not in source, f"{writer} still calls the old seam"
        calls = [
            node for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name) and node.func.id == "record"
        ]
        assert calls, f"{writer} no longer records"
        calls_seen += len(calls)
        for call in calls:
            keywords = {keyword.arg for keyword in call.keywords}
            assert {"actor_type", "organisation_id", "action",
                    "object_type"} <= keywords, (
                f"{writer} has a record() call without the contract's fields")
            assert "request_id" not in keywords, (
                f"{writer} chooses a request id: only the seam reads it")
    assert calls_seen == 9, (
        f"the writers make {calls_seen} record() calls, not the nine they"
        " always made")


def test_ac_2(tmp_path: Path) -> None:
    """AC-2: the seam's contract — who, what, and the request's own id.

    ``record()`` is keyword-only after the session and takes exactly
    the contract's fields; the request id is not among them, because
    the seam reads it and a caller can choose neither it nor another
    request's. Actor types are a closed set — a person in an
    organisation, a client, a job, the system — and a person's id is
    required where a job's or the system's is refused. A refused call
    stages nothing, so a write whose event cannot be written fails
    whole. The database holds the same rule in a check constraint, on
    both dialects.
    """
    from app.audit import recorder
    from app.core import database
    from app.core import logging as app_logging
    from app.main import _REQUEST_ID_PATTERN
    from app.models import AuditEvent

    signature = inspect.signature(recorder.record)
    positional = [
        name for name, parameter in signature.parameters.items()
        if parameter.kind in (parameter.POSITIONAL_ONLY,
                              parameter.POSITIONAL_OR_KEYWORD)
    ]
    assert positional == ["session"], (
        f"every field after the session must be keyword-only: {positional}")
    assert set(signature.parameters) - {"session"} == {
        "organisation_id", "actor_type", "action", "object_type",
        "object_id", "project_id", "actor_user_id", "details",
    }, sorted(signature.parameters)
    assert frozenset({
        "org_member", "client", "job", "system"}) == recorder.ACTOR_TYPES, recorder.ACTOR_TYPES
    assert recorder._REQUEST_ID_PATTERN.pattern == _REQUEST_ID_PATTERN.pattern

    with _database_world(tmp_path, "seam") as world:
        good: dict[str, Any] = {
            "organisation_id": world.org_a, "project_id": world.project_a1,
            "actor_type": "org_member", "actor_user_id": world.owner_a,
            "action": "project.created", "object_type": "project",
            "object_id": str(world.project_a1),
            "details": {"fields": "title,status", "attempts": 2, "ok": True,
                        "none": None}}

        def _stored(**overrides: object) -> dict[str, Any]:
            """Record one event and return the row as stored, or refuse."""
            with database.SessionLocal() as session:
                event = recorder.record(session, **{**good, **overrides})
                session.flush()
                row = session.scalars(
                    select(AuditEvent).where(AuditEvent.id == event.id)
                ).one()
                stored = {column.name: getattr(row, column.name)
                          for column in AuditEvent.__table__.columns}
                session.rollback()
            return stored

        def _refused(overrides: dict[str, Any]) -> str:
            """Require the seam to refuse; return the refusal's text."""
            with database.SessionLocal() as session:
                staged = len(session.new)
                with pytest.raises(recorder.AuditRefused) as refused:
                    recorder.record(session, **{**good, **overrides})
                assert len(session.new) == staged, (
                    "a refused call staged a row")
                assert session.execute(
                    select(func.count()).select_from(AuditEvent)
                ).scalar_one() == 0, "a refused call wrote a row"
                recorder.record(session, **good)  # the session is still whole
                session.rollback()
            return str(refused.value)

        assert app_logging.get_request_id() is None, (
            "a test starts inside no request")
        stored = _stored()
        assert stored["request_id"] is None, (
            "an event recorded outside a request carries a request id")
        assert stored["actor_type"] == "org_member"
        assert stored["actor_user_id"] == world.owner_a
        assert stored["organisation_id"] == world.org_a
        assert stored["project_id"] == world.project_a1
        assert stored["action"] == "project.created"
        assert stored["object_type"] == "project"
        assert stored["object_id"] == str(world.project_a1)
        assert stored["details"] == {
            "fields": "title,status", "attempts": 2, "ok": True, "none": None}
        for actor_type in ("client", "job", "system"):
            user = world.owner_a if actor_type == "client" else None
            row = _stored(actor_type=actor_type, actor_user_id=user)
            assert (row["actor_type"], row["actor_user_id"]) == (
                actor_type, user)

        app_logging.bind_request_id("req-7f3a9c")
        try:
            assert _stored()["request_id"] == "req-7f3a9c"
            for bad in ("has spaces", "x" * 65, "tab\there"):
                app_logging.bind_request_id(bad)
                with (pytest.raises(recorder.AuditRefused),
                      database.SessionLocal() as session):
                    recorder.record(session, **good)
                app_logging.bind_request_id("req-7f3a9c")
                assert _events(world.org_a) == [], (
                    f"the request id {bad!r} left a row behind")
            assert _stored()["request_id"] == "req-7f3a9c"
        finally:
            app_logging.bind_request_id(None)

        refusals: dict[str, dict[str, Any]] = {
            "an unknown actor type": {"actor_type": "wizard"},
            "a person without an id": {"actor_user_id": None},
            "a client without an id": {
                "actor_type": "client", "actor_user_id": None},
            "a job that is also a person": {
                "actor_type": "job", "actor_user_id": world.owner_a},
            "the system that is also a person": {
                "actor_type": "system", "actor_user_id": world.owner_a},
            "an action of another object type": {"action": "client.created"},
            "an action outside the naming scheme": {"action": "Created"},
            "an object id with a space": {"object_id": "two words"},
            "an empty action": {"action": ""},
        }
        for what, overrides in refusals.items():
            message = _refused(overrides)
            assert message, f"the refusal of {what} says nothing"
        # the refusal names the field and the rule, never a value: it
        # ends in a log line
        message = _refused({"details": {"note": CANARY_SENTENCE}})
        assert "note" in message and CANARY_SENTENCE not in message, message

        # the database holds the same rule, whatever wrote the row
        for bad in ({"actor_type": "wizard"},
                    {"actor_type": "job", "actor_user_id": world.owner_a},
                    {"actor_type": "client"},
                    {"actor_type": "system",
                     "actor_user_id": world.owner_a}):
            with pytest.raises(IntegrityError), database.SessionLocal() as session:
                session.add(AuditEvent(
                    organisation_id=world.org_a,
                    action="probe.created", object_type="probe", **bad))
                session.flush()
        # and admits every shape the seam writes, plus the rows that
        # predate the columns
        for shape in ({"actor_type": "org_member",
                       "actor_user_id": world.owner_a},
                      {"actor_type": "client", "actor_user_id": world.owner_a},
                      {"actor_type": "job"}, {"actor_type": "system"},
                      {"actor_type": None, "actor_user_id": world.owner_a},
                      {"actor_type": None}):
            with database.SessionLocal() as session:
                session.add(AuditEvent(
                    organisation_id=world.org_a,
                    action="probe.created", object_type="probe", **shape))
                session.rollback()


# --------------------------------------------------------------------------
# AC-2, the writers: stubs for the routes that reach outside
# --------------------------------------------------------------------------


class _StubAdmin:
    """The Admin-API seam as a test double: no socket is ever opened."""

    def __init__(self, user_id: uuid.UUID) -> None:
        """Serve *user_id* for every email, recording every call."""
        self.user_id = user_id
        self.calls: list[str] = []

    def __call__(self, email: str, settings: object = None) -> uuid.UUID:
        """Return the configured user id, recording the email."""
        self.calls.append(email)
        return self.user_id


class _StubConfirmations:
    """The confirmation seam as a test double: no socket is ever opened."""

    def __init__(self, emails: dict[uuid.UUID, str]) -> None:
        """Serve *emails* per user id."""
        self.emails = emails

    def __call__(self, user_id: uuid.UUID,
                 settings: object = None) -> str | None:
        """Return the user's confirmed address, or ``None``."""
        return self.emails.get(user_id)


@contextmanager
def _app_settings() -> Iterator[None]:
    """Pin the invitation base and generous limiter budgets, then restore."""
    import os

    from app.core.config import get_settings

    values = {
        "PORTAL_INVITATION_URL_BASE": INVITATION_BASE,
        "PORTAL_RATE_LIMIT_ADDRESS_MAX": "1000",
        "PORTAL_RATE_LIMIT_ADDRESS_WINDOW_SECONDS": "600",
        "PORTAL_RATE_LIMIT_TOKEN_MAX": "1000",
        "PORTAL_RATE_LIMIT_TOKEN_WINDOW_SECONDS": "600",
    }
    saved: dict[str, str | None] = {}
    try:
        for name, value in values.items():
            saved[name] = os.environ.get(name)
            os.environ[name] = value
        get_settings.cache_clear()
        yield
    finally:
        for name, previous in saved.items():
            if previous is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = previous
        get_settings.cache_clear()


@contextmanager
def _stub_confirmations(
    emails: dict[uuid.UUID, str],
) -> Iterator[None]:
    """Point the acceptance route at a stub for one block.

    Args:
        emails: The confirmed addresses served per user id.
    """
    from app.api.v1 import invitations
    from app.invitations import confirmations

    patch = pytest.MonkeyPatch()
    patch.setattr(invitations, "get_confirmed_email", _StubConfirmations(emails))
    confirmations.reset_confirmation_cache()
    try:
        yield
    finally:
        patch.undo()
        confirmations.reset_confirmation_cache()


def _run_cli(
    argv: list[str], *, settings: object, admin: Callable[..., uuid.UUID],
) -> tuple[int, str]:
    """Run the CLI in-process; return its exit status and all output."""
    import contextlib

    from app.cli import main

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        try:
            status: int = main(  # type: ignore[arg-type]
                argv, settings=settings, admin=admin)
        except SystemExit as exit_request:  # pragma: no cover - defensive
            status = 1 if exit_request.code is None else int(exit_request.code)
    return status, buffer.getvalue()


def _token_from_url(url: str) -> str:
    """Return the token one invitation URL carries."""
    prefix = INVITATION_BASE + "/invite/"
    assert url.startswith(prefix), "the invitation URL carries another base"
    token = url[len(prefix):]
    assert len(token) == 43, "the invitation URL does not carry a token"
    return token


BOOTSTRAP_NAME = "Northwind Analysis"


def _drive_writers(
    client: TestClient,
    world: _World,
    *,
    client_name: str,
    contact_email: str | None,
    project_title: str,
    project_description: str | None,
    patch_title: str,
    invitee_email: str,
    second_email: str,
) -> dict[str, Any]:
    """Run every writer route once, with the given content.

    Args:
        client: The API client, inside ``_app_settings``.
        world: The seeded world; organisation A's analyst writes.
        client_name: The client's name.
        contact_email: The client's contact address, or ``None``.
        project_title: The project's title.
        project_description: The project's description, or ``None``.
        patch_title: The title the patch writes.
        invitee_email: The address the first invitations name.
        second_email: The address of the invitation that is revoked.

    Returns:
        ``seen`` — every successful response's ``X-Request-Id``, in
        order; ``invitee`` — the user that accepted; ``tokens`` — the
        two superseding invitations' raw tokens; ``invitee_email``.
    """
    analyst = _bearer(world.analyst_a)
    seen: list[str] = []

    def _ok(response: object) -> object:
        """Require success and remember the response's request id."""
        assert response.status_code in (200, 201), response.text
        assert response.headers["X-Request-Id"]
        seen.append(response.headers["X-Request-Id"])
        return response

    created = _ok(client.post(
        "/api/v1/admin/clients", headers={
            **analyst, "X-Request-Id": "client-chosen-id"},
        json={"name": client_name, "contact_email": contact_email},
    )).json()["id"]
    project = _ok(client.post(
        "/api/v1/admin/projects", headers=analyst,
        json={"client_id": created, "title": project_title,
              "description": project_description},
    )).json()["id"]
    _ok(client.patch(
        f"/api/v1/admin/projects/{project}", headers=analyst,
        json={"title": patch_title},
    ))
    invitations = f"/api/v1/admin/projects/{project}/invitations"
    first = _token_from_url(_ok(client.post(
        invitations, headers=analyst, json={"email": invitee_email},
    )).json()["invitation_url"])
    second = _token_from_url(_ok(client.post(
        invitations, headers=analyst, json={"email": invitee_email},
    )).json()["invitation_url"])
    assert first != second
    invitee = uuid.uuid4()
    with _stub_confirmations({invitee: invitee_email}):
        _ok(client.post(
            "/api/v1/invitations/accept", headers=_bearer(invitee),
            json={"token": second},
        ))
    _ok(client.post(
        invitations, headers=analyst, json={"email": second_email},
    ))
    listed = client.get(invitations, headers=analyst).json()
    pending = next(row["id"] for row in listed if row["email"] == second_email)
    _ok(client.post(f"{invitations}/{pending}/revoke", headers=analyst))
    return {"seen": seen, "invitee": invitee, "tokens": (first, second),
            "invitee_email": invitee_email}


def _drop_bootstrap_organisations() -> None:
    """Delete the organisations the bootstrap created, and theirs only."""
    from app.core import database
    from app.models import AuditEvent, Organisation, OrgMember

    with database.SessionLocal() as session:
        ids = list(session.scalars(
            select(Organisation.id).where(Organisation.name == BOOTSTRAP_NAME)))
    if not ids:
        return
    purge_audit_events(delete(AuditEvent).where(
        AuditEvent.organisation_id.in_(ids)))
    with database.SessionLocal() as session:
        session.execute(delete(OrgMember).where(
            OrgMember.organisation_id.in_(ids)))
        session.execute(delete(Organisation).where(
            Organisation.id.in_(ids)))
        session.commit()
    with database.SessionLocal() as session:
        remaining = session.execute(
            select(func.count()).select_from(Organisation).where(
                Organisation.name == BOOTSTRAP_NAME)).scalar_one()
    assert remaining == 0, "a bootstrap organisation survived its cleanup"


def test_ac_2_writers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-2, the writers: every write still leaves exactly one event.

    Every writer of today runs — the bootstrap, a client created, a
    project created and patched, invitations created, superseded,
    revoked and accepted — and each leaves the events it always left,
    now with the actor's type and the request's own id: equal to the
    ``X-Request-Id`` the response carried, never the id the client
    sent. The bootstrap's event has the system as its actor, no user
    and no request. A write whose event cannot be written does not
    happen, and leaves no event of its own.
    """
    from app.api.v1 import admin_clients
    from app.core import database
    from app.core.config import Settings
    from app.models import Client, Organisation

    with _database_world(tmp_path, "writers") as world, _app_settings():
        client = _client()
        analyst = _bearer(world.analyst_a)

        try:
            driven = _drive_writers(
                client, world, client_name="Northwind", contact_email=None,
                project_title="First project", project_description=None,
                patch_title="Renamed project", invitee_email=INVITEE,
                second_email="second.client@example.com")
            seen = driven["seen"]
            invitee = driven["invitee"]
            first, second = driven["tokens"]

            rows = _events(world.org_a)
            assert [row["action"] for row in rows] == [
                "client.created", "project.created", "project.updated",
                "project.updated", "invitation.created",
                "invitation.revoked", "invitation.created",
                "invitation.accepted", "invitation.created",
                "invitation.revoked",
            ], [row["action"] for row in rows]
            expected: list[tuple[str, Any, str | None]] = [
                ("client.created", world.analyst_a, seen[0]),
                ("project.created", world.analyst_a, seen[1]),
                ("project.updated", world.analyst_a, seen[2]),
                ("project.updated", world.analyst_a, seen[3]),
                ("invitation.created", world.analyst_a, seen[3]),
                ("invitation.revoked", world.analyst_a, seen[4]),
                ("invitation.created", world.analyst_a, seen[4]),
                ("invitation.accepted", invitee, seen[5]),
                ("invitation.created", world.analyst_a, seen[6]),
                ("invitation.revoked", world.analyst_a, seen[7]),
            ]
            assert len(seen) == 8, seen
            for row, (action, actor, request_id) in zip(
                    rows, expected, strict=True):
                assert row["action"] == action
                assert row["actor_user_id"] == actor, (row, action)
                assert row["actor_type"] == (
                    "client" if action == "invitation.accepted"
                    else "org_member"), (row, action)
                assert row["request_id"] == request_id, (row, action)
                assert row["organisation_id"] == world.org_a
            assert "client-chosen-id" not in {
                row["request_id"] for row in rows}
            assert len(set(seen)) == len(seen), (
                "two requests wore the same id")
            for secret in (first, second):
                assert all(secret not in json.dumps(row, default=str)
                           for row in rows), "an invitation token was stored"

            # a write whose event cannot be written does not happen
            def _broken(*args: object, **kwargs: object) -> None:
                """Fail the write exactly where the event belongs."""
                raise RuntimeError("audit insert unavailable")

            monkeypatch.setattr(admin_clients, "record", _broken)
            before = len(rows)
            response = client.post(
                "/api/v1/admin/clients", headers=analyst,
                json={"name": "Vanishing client"})
            _assert_error_shape(response, status=500, code="internal_error")
            monkeypatch.undo()
            assert len(_events(world.org_a)) == before, (
                "a failed write left an event")
            with database.SessionLocal() as session:
                assert session.execute(
                    select(func.count()).select_from(Client).where(
                        Client.name == "Vanishing client")
                ).scalar_one() == 0, "a write without its event happened"

            # the bootstrap: the system, no user, and no request to name
            owner_user = uuid.uuid4()
            status, output = _run_cli(
                ["bootstrap-owner", "--email", "owner@example.test",
                 "--org", BOOTSTRAP_NAME],
                settings=Settings(
                    supabase_service_key=SERVICE_KEY_SENTINEL,
                    supabase_url=SUPABASE_URL, env="test"),
                admin=_StubAdmin(owner_user))
            assert status == 0, output
            del client
            with database.SessionLocal() as session:
                bootstrapped = session.scalars(
                    select(Organisation.id).where(
                        Organisation.name == BOOTSTRAP_NAME)).all()
            assert len(bootstrapped) == 1, bootstrapped
            events = _events(bootstrapped[0])
            assert [row["action"] for row in events] == [
                "organisation.bootstrapped"]
            (event,) = events
            assert event["actor_type"] == "system"
            assert event["actor_user_id"] is None
            assert event["request_id"] is None
            assert event["details"] == {"owner_user_id": str(owner_user)}
            assert event["object_type"] == "organisation"
            assert event["object_id"] == str(bootstrapped[0])
        finally:
            _drop_bootstrap_organisations()


# --------------------------------------------------------------------------
# AC-4 — details hold identifiers and verdicts
# --------------------------------------------------------------------------

#: What the seam accepts, each row a shape a writer of today sends or a
#: job will send: status names, a role, a field list, ids, verdicts.
_ACCEPTED_DETAILS: tuple[dict[str, Any], ...] = (
    {"fields": "title,status"},
    {"fields": "description"},
    {"status_from": "draft", "status_to": "invited"},
    {"role": "client"},
    {"reason": "superseded"},
    {"owner_user_id": "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"},
    # a uuid that happens to hold no letter is an id like any other
    {"owner_user_id": "01234567-8901-4234-8901-234567890123"},
    {"expiry_days": 14, "superseded": 2},
    {"ok": True, "found": False, "none": None},
    {"slug": "alpha-org", "key": "req_123", "zero": "0"},
    {"verdict": "passed", "job": "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"},
)

#: What it refuses, each with what the value is.
_REFUSED_DETAILS: tuple[tuple[str, dict[str, Any]], ...] = (
    ("an address", {"contact_email": CANARY_EMAIL}),
    ("an address as a value", {"note": CANARY_EMAIL}),
    ("a token", {"token": CANARY_TOKEN}),
    ("a token of dots", {"token": "aaaa.bbbb.cccc"}),
    ("a sentence", {"note": CANARY_SENTENCE}),
    ("a message", {"message": "call me at four"}),
    ("a requirement statement", {
        "statement": "The Portal shall never store card numbers"}),
    ("document contents", {"text": "Chapter 1.\nIt begins."}),
    ("a name", {"client": "Anna Lindqvist"}),
    ("a nested map", {"meta": {"key": "value"}}),
    ("a list", {"items": ["a", "b"]}),
    ("a float", {"cost": 1.5}),
    ("a card-shaped number", {"card": "4242424242424242"}),
    ("a card-shaped integer", {"card": 4242424242424242}),
    ("a card-shaped number in groups", {"card": "4242-4242-4242-4242"}),
    ("a personal number", {"note": "19121212-1212"}),
    ("a phone number in groups", {"note": "070_123_45_67"}),
    ("an address as a key", {CANARY_EMAIL: True}),
    ("a word past the identifier cap", {"key": "a" * 37}),
    ("a value past the cap", {"fields": ",".join(f"f{i}" for i in range(40))}),
    ("an empty value", {"key": ""}),
    ("a key with a space", {"two words": "value"}),
    ("an upper-case key", {"Key": "value"}),
    ("a key that starts with a digit", {"1key": "value"}),
    ("a control character", {"key": "a\tb"}),
    ("a new line", {"key": "a\nb"}),
    ("a non-ASCII word", {"place": "öresund"}),
    ("a formula", {"key": "=1+1"}),
    ("a path", {"path": "/etc/passwd"}),
    ("a url", {"url": "https://portal.example.com/x"}),
    ("an empty key", {"": "value"}),
    ("too many keys", {f"key_{number}": "value" for number in range(64)}),
)

#: The other text fields, which take an identifier and nothing else.
_REFUSED_FIELDS: tuple[tuple[str, Any], ...] = (
    ("object_id", CANARY_EMAIL), ("object_id", CANARY_TOKEN),
    ("object_id", CANARY_SENTENCE), ("object_id", "a" * 300),
    ("object_id", "4242-4242-4242-4242"),
    ("action", CANARY_SENTENCE), ("action", CANARY_EMAIL),
    ("action", "project."), ("action", ".created"), ("action", ""),
    ("object_type", "some type"), ("object_type", "Project"),
    ("object_type", ""), ("action", "a" * 101),
)


@contextmanager
def _seam(tmp_path: Path, name: str) -> Iterator[tuple[Any, dict[str, Any]]]:
    """Yield the seam and one valid call, inside a seeded database.

    Args:
        tmp_path: The test's scratch directory.
        name: The SQLite file's name.

    Yields:
        The seam's module and a valid ``record()`` call as a dict.
    """
    from app.audit import recorder

    with _database_world(tmp_path, name) as world:
        yield recorder, {
            "organisation_id": world.org_a,
            "project_id": world.project_a1,
            "actor_type": "org_member", "actor_user_id": world.owner_a,
            "action": "project.created", "object_type": "project",
            "object_id": str(world.project_a1), "details": {}}


def _recorded_through(
    recorder: object, call: dict[str, Any],
) -> dict[str, Any]:
    """Send one call through the seam and return the row as stored."""
    from app.core import database
    from app.models import AuditEvent

    with database.SessionLocal() as session:
        event = recorder.record(session, **call)
        session.flush()
        row = session.scalars(
            select(AuditEvent).where(AuditEvent.id == event.id)).one()
        stored = {column.name: getattr(row, column.name)
                  for column in AuditEvent.__table__.columns}
        session.rollback()
    return stored


def _refused_by_seam(recorder: object, call: dict[str, Any]) -> str:
    """Require the seam to refuse one call; return the refusal's text."""
    from app.core import database
    from app.models import AuditEvent

    with database.SessionLocal() as session:
        staged = len(session.new)
        with pytest.raises(recorder.AuditRefused) as refused:
            recorder.record(session, **call)
        assert len(session.new) == staged, "a refused call staged a row"
        assert session.execute(
            select(func.count()).select_from(AuditEvent)
        ).scalar_one() == 0, "a refused call wrote a row"
    return str(refused.value)


def test_ac_4(tmp_path: Path) -> None:
    """AC-4 at the seam: identifiers and verdicts go in, nothing else does.

    The seam refuses — raises, so the write it describes fails whole —
    what looks like an address, a token or free text, in every typed
    field and in every detail value; each rule is paired with the
    shape it exists to let through. The refusal names the field and
    the rule, never the value: it ends in a log line.
    """
    with _seam(tmp_path, "details") as (seam, call):
        assert frozenset({
            "org_member", "client", "job", "system"}) == seam.ACTOR_TYPES
        for details in _ACCEPTED_DETAILS:
            stored = _recorded_through(seam, {**call, "details": details})
            assert stored["details"] == details, details
        assert _recorded_through(seam, call)["details"] == {}
        for identifier in (
            str(uuid.uuid4()), "01234567-8901-4234-8901-234567890123",
            "alpha", "alpha-org", "a" * 255, "0", "req_1",
        ):
            stored = _recorded_through(seam, {**call, "object_id": identifier})
            assert stored["object_id"] == identifier, identifier
        for action, object_type in (
            ("project.created", "project"), ("client.created", "client"),
            ("organisation.bootstrapped", "organisation"),
            ("requirement_status.changed", "requirement_status"),
        ):
            stored = _recorded_through(seam, {
                **call, "action": action, "object_type": object_type})
            assert (stored["action"], stored["object_type"]) == (
                action, object_type)

        for what, details in _REFUSED_DETAILS:
            message = _refused_by_seam(seam, {**call, "details": details})
            assert message, f"the refusal of {what} says nothing"
            for needle in (*CANARIES, "Anna Lindqvist", "4242424242424242",
                           "4242-4242", "19121212", "/etc/passwd"):
                assert needle not in message, (
                    f"the refusal of {what} carries a value: {message}")
        for field, value in _REFUSED_FIELDS:
            message = _refused_by_seam(seam, {**call, field: value})
            assert field in message, (
                f"the refusal of {field}={value!r} names no field: {message}")
            for needle in CANARIES:
                assert needle not in message, (
                    f"the refusal of {field} carries a value: {message}")
        # the caller's map is copied, never kept: a change after the call
        # does not reach the row
        details = {"fields": "title"}
        stored = _recorded_through(seam, {**call, "details": details})
        details["fields"] = "status"
        assert stored["details"] == {"fields": "title"}


def _leaks(events: list[dict[str, Any]], needles: tuple[str, ...]) -> list[str]:
    """Return every ``column`` of *events* that carries a needle.

    Args:
        events: Audit rows as dicts, every column.
        needles: The strings that must appear in none of them.

    Returns:
        One ``column: needle`` line per finding; empty when clean.
    """
    found: list[str] = []
    for event in events:
        for column, value in event.items():
            rendered = (
                json.dumps(value, ensure_ascii=False, default=str)
                if isinstance(value, dict | list) else str(value))
            lowered = rendered.lower()
            found.extend(
                f"{column}: {needle}" for needle in needles
                if needle.lower() in lowered)
    return found


def test_ac_4_actions(tmp_path: Path) -> None:
    """AC-4 through the actions: canaries go in, none comes out.

    Every writer of today runs with canary content — an address in the
    client and in the invitation, a token-shaped title, sentences in
    the project — and no column of any event holds any of it: not the
    details, not the object id, not the request id. The raw invitation
    tokens and their digests appear nowhere either. Before it judges
    the actions, the test plants a canary by hand and requires the
    scan to go red: a scanner that cannot see a leak proves nothing.
    """
    import hashlib

    from app.models import AuditEvent

    with _database_world(tmp_path, "canaries") as world, _app_settings():
        # the scanner sees a planted leak, column by column
        planted = {
            "details": _append(organisation_id=world.org_a,
                               details={"note": CANARY_SENTENCE}),
            "object_id": _append(organisation_id=world.org_a,
                                 object_id=CANARY_EMAIL),
            "request_id": _append(
                organisation_id=world.org_a, actor_type="job",
                request_id=CANARY_TOKEN),
        }
        leaks = _leaks(_events(world.org_a), CANARIES)
        purge_audit_events(delete(AuditEvent).where(
            AuditEvent.id.in_(planted.values())))
        assert sorted(leaks) == [
            "details: the client said the budget is confidential and left",
            "object_id: canary.person",
            "object_id: canary.person@example.com",
            "object_id: example.com",
            "request_id: " + CANARY_TOKEN,
        ], leaks
        assert _events(world.org_a) == []

        driven = _drive_writers(
            _client(), world, client_name=CANARY_SENTENCE,
            contact_email=CANARY_EMAIL, project_title=CANARY_TOKEN,
            project_description=CANARY_SENTENCE, patch_title=CANARY_TOKEN,
            invitee_email=CANARY_EMAIL, second_email="quiet.person@example.org")
        tokens = driven["tokens"]
        assert len(driven["seen"]) == 8, driven["seen"]
        rows = _events(world.org_a)
        assert len(rows) == 10, [row["action"] for row in rows]
        secrets = CANARIES + tuple(tokens) + tuple(
            hashlib.sha256(token.encode()).hexdigest() for token in tokens)
        assert _leaks(rows, secrets) == [], _leaks(rows, secrets)
        # what the rows hold instead: the fields' names and the verdicts
        updated = [row["details"] for row in rows
                   if row["action"] == "project.updated"]
        assert updated == [{"fields": "title"}, {"fields": "status",
                                                 "status_from": "draft",
                                                 "status_to": "invited"}], updated
        accepted = [row["details"] for row in rows
                    if row["action"] == "invitation.accepted"]
        assert accepted == [{"role": "client"}], accepted
        revoked = [row["details"] for row in rows
                   if row["action"] == "invitation.revoked"]
        assert revoked == [{"reason": "superseded"}, {}], revoked


# --------------------------------------------------------------------------
# AC-5 — the organisation's read and export
# --------------------------------------------------------------------------


def _page(response: object) -> dict[str, Any]:
    """Assert the response is one audit page and return its body."""
    assert response.status_code == 200, response.text
    body = response.json()
    assert sorted(body) == PAGE_KEYS, sorted(body)
    for item in body["items"]:
        assert sorted(item) == ITEM_KEYS, sorted(item)
    return body


def _ids(body: dict[str, Any]) -> list[str]:
    """Return a page's item ids, in the page's order."""
    return [item["id"] for item in body["items"]]


def test_ac_5(tmp_path: Path) -> None:
    """AC-5: who reads, what the filters narrow to, and the fixed order.

    Every organisation member role reads their organisation's trail —
    and only it: another organisation's events are invisible, not
    filtered-out rows. A project member is refused at the gate, a
    suspended member and a member of nowhere too, and an unverified
    caller at 401. Each filter narrows alone and combined; a filter
    naming another organisation's project answers one 404, because an
    empty page would assert nothing happened for a project the caller
    cannot see. The rows are newest first with the id as tiebreaker,
    and a row from before the seam shows its unknowns as null, never
    as a made-up value.
    """
    with _database_world(tmp_path, "read") as world:
        client = _client()
        # six events: three on project a1, one on a2, two at the
        # organisation level; one of them predates the seam
        legacy = _append(
            organisation_id=world.org_a, project_id=world.project_a1,
            actor_user_id=world.owner_a, created_at=_T0)
        rows: dict[str, uuid.UUID] = {"legacy": legacy}
        for name, stamp, project, actor, action, obj in (
            ("invite", _T0 + _SECOND, world.project_a1, world.analyst_a,
             "invitation.created", "invitation"),
            ("status", _T0 + 2 * _SECOND, world.project_a1, world.admin_a,
             "project.updated", "project"),
            ("client", _T0 + 3 * _SECOND, None, world.analyst_a,
             "client.created", "client"),
            ("second", _T0 + 4 * _SECOND, world.project_a2, world.owner_a,
             "project.created", "project"),
            ("newest", _T0 + 5 * _SECOND, world.project_a1, world.viewer_a,
             "project.created", "project"),
        ):
            rows[name] = _append(
                organisation_id=world.org_a, project_id=project,
                actor_user_id=actor, action=action, object_type=obj,
                actor_type="org_member", request_id="req-" + name,
                created_at=stamp)
        foreign = _append(
            organisation_id=world.org_b, project_id=world.project_b1,
            actor_user_id=world.owner_b, action="project.created",
            object_type="project", actor_type="org_member",
            created_at=_T0 + 6 * _SECOND)
        expected_desc = [
            rows["newest"], rows["second"], rows["client"],
            rows["status"], rows["invite"], rows["legacy"],
        ]

        # --- who reads ----------------------------------------------------
        for member in ("owner_a", "admin_a", "analyst_a", "viewer_a"):
            body = _page(client.get(
                AUDIT, headers=_bearer(getattr(world, member))))
            assert _ids(body) == [str(row) for row in expected_desc], member
            assert body["next_before"] is None and body["has_older"] is False
            assert body["next_after"] is None and body["has_newer"] is False
        body = _page(client.get(AUDIT, headers=_bearer(world.owner_b)))
        assert _ids(body) == [str(foreign)]

        _assert_error_shape(
            client.get(AUDIT, headers=_bearer(world.client_user_a1)),
            status=403, code="forbidden")
        _assert_error_shape(
            client.get(AUDIT, headers=_bearer(world.suspended_a)),
            status=403, code="not_a_member")
        _assert_error_shape(
            client.get(AUDIT, headers=_bearer(uuid.uuid4())),
            status=403, code="not_a_member")
        _assert_error_shape(
            client.get(AUDIT), status=401, code="unauthorized")

        # the legacy row tells the truth about what it does not know
        owner = _bearer(world.owner_a)
        legacy_item = next(
            item for item in _page(client.get(
                AUDIT, headers=owner,
                params={"actor_user_id": str(world.owner_a)}))["items"]
            if item["id"] == str(legacy))
        assert legacy_item["actor_type"] is None
        assert legacy_item["request_id"] is None

        # --- the filters, each alone and combined ------------------------
        cases: dict[str, dict[str, str]] = {
            "project": {"project_id": str(world.project_a1)},
            "actor": {"actor_user_id": str(world.analyst_a)},
            "action": {"action": "project.created"},
            "range": {"from": (_T0 + _SECOND).isoformat(),
                      "to": (_T0 + 4 * _SECOND).isoformat()},
            "from-alone": {"from": (_T0 + 3 * _SECOND).isoformat()},
            "to-alone": {"to": (_T0 + 3 * _SECOND).isoformat()},
            "project-and-action": {
                "project_id": str(world.project_a1),
                "action": "project.created"},
            "actor-and-range": {
                "actor_user_id": str(world.analyst_a),
                "from": (_T0 + _SECOND).isoformat()},
        }
        results: dict[str, list[str]] = {
            "project": ["newest", "status", "invite", "legacy"],
            "actor": ["client", "invite"],
            "action": ["newest", "second"],
            "range": ["client", "status", "invite"],
            "from-alone": ["newest", "second", "client"],
            "to-alone": ["status", "invite", "legacy"],
            "project-and-action": ["newest"],
            "actor-and-range": ["client", "invite"],
        }
        for name, params in cases.items():
            body = _page(client.get(AUDIT, headers=owner, params=params))
            assert _ids(body) == [str(rows[key]) for key in results[name]], (
                name, _ids(body))

        # the timezone a date means: the same wall-clock digits in
        # +01:00 name an instant an hour earlier, and the range
        # follows the instant — every row is admitted
        wall = (_T0 + 3 * _SECOND - datetime.timedelta(hours=1)).astimezone(
            datetime.timezone(datetime.timedelta(hours=1)))
        assert wall.isoformat().startswith("2026-12-01T12:00:03+01:00")
        body = _page(client.get(
            AUDIT, headers=owner, params={"from": wall.isoformat()}))
        assert _ids(body) == [str(row) for row in expected_desc]

        # an empty result is a page, not an error
        body = _page(client.get(AUDIT, headers=owner, params={
            "action": "requirement_status.changed"}))
        assert body["items"] == []
        assert body["next_before"] is None and body["next_after"] is None
        assert body["has_older"] is False and body["has_newer"] is False

        # --- the foreign project: one 404, never an empty page -----------
        for project in (world.project_b1, uuid.uuid4()):
            response = client.get(AUDIT, headers=owner, params={
                "project_id": str(project)})
            _assert_error_shape(response, status=404, code="not_found")


def test_ac_5_paging(tmp_path: Path) -> None:
    """AC-5: paging walks the whole trail exactly once, both ways.

    Pages walk older with ``before`` and newer with ``after``; no row
    appears twice and none goes missing, including while new events
    arrive mid-walk — the cursor is a position, so what arrived above
    the walk cannot shift it. A page of one works, the last page has
    no further cursor, and the tiebreaker keeps one order for rows
    that share a timestamp.
    """
    with _database_world(tmp_path, "paging") as world:
        client = _client()
        owner = _bearer(world.owner_a)
        stamps = [_T0 + count * _SECOND for count in range(7)]
        ids = [_append(organisation_id=world.org_a,
                       actor_type="org_member", actor_user_id=world.owner_a,
                       action="probe.created", object_type="probe",
                       request_id=f"req-{count}", created_at=stamp)
               for count, stamp in enumerate(stamps)]
        # two rows sharing one timestamp: the id tiebreaker orders them
        tie_stamp = _T0 + 7 * _SECOND
        tie_first = _append(
            organisation_id=world.org_a, actor_type="org_member",
            actor_user_id=world.owner_a, created_at=tie_stamp)
        tie_second = _append(
            organisation_id=world.org_a, actor_type="org_member",
            actor_user_id=world.owner_a, created_at=tie_stamp)
        newest_first = sorted(
            [*ids, tie_first, tie_second],
            key=lambda row: (stamps[ids.index(row)]
                             if row in ids else tie_stamp, row),
            reverse=True)

        body = _page(client.get(AUDIT, headers=owner, params={"limit": "3"}))
        assert _ids(body) == [str(row) for row in newest_first[:3]]
        assert body["has_newer"] is False and body["next_after"] is None
        assert body["has_older"] is True and body["next_before"]

        # new events arrive above the walk: the before-walk stands
        late = _append(organisation_id=world.org_a, actor_type="org_member",
                       actor_user_id=world.owner_a,
                       created_at=_T0 + 20 * _SECOND)
        walked: list[str] = _ids(body)
        cursor = body["next_before"]
        while cursor:
            body = _page(client.get(AUDIT, headers=owner, params={
                "limit": "3", "before": cursor}))
            walked.extend(_ids(body))
            cursor = body["next_before"]
        assert walked == [str(row) for row in newest_first], walked
        assert late not in {uuid.UUID(item) for item in walked}

        # and back up: an after-walk from the oldest page meets the late
        # event without losing or repeating anything
        oldest = _page(client.get(AUDIT, headers=owner, params={
            "limit": "2", "before": _cursor_of(
                client, owner, stamps[1] + _SECOND)}))
        upward: list[str] = _ids(oldest)
        cursor = oldest["next_after"]
        while cursor:
            body = _page(client.get(AUDIT, headers=owner, params={
                "limit": "2", "after": cursor}))
            upward.extend(_ids(body))
            cursor = body["next_after"]
        everything = [str(late)] + [str(row) for row in newest_first]
        assert set(upward) == set(everything), "the after-walk lost a row"
        assert len(upward) == len(everything), "the after-walk repeated a row"

        # a step up from the lower of two rows that share an instant meets
        # the other one: the id decides upwards as it does downwards
        lower, upper = sorted((tie_first, tie_second))
        at_lower = _page(client.get(AUDIT, headers=owner, params={
            "limit": "1", "before": _forged_cursor(
                {"t": tie_stamp.isoformat(), "i": str(upper)})}))
        assert _ids(at_lower) == [str(lower)], at_lower
        step = _page(client.get(AUDIT, headers=owner, params={
            "limit": "1", "after": at_lower["next_after"]}))
        assert _ids(step) == [str(upper)], step

        # a page of one, and the last page
        singles: list[str] = []
        cursor = None
        while True:
            params = {"limit": "1"}
            if cursor:
                params["before"] = cursor
            body = _page(client.get(AUDIT, headers=owner, params=params))
            singles.extend(_ids(body))
            cursor = body["next_before"]
            if cursor is None:
                break
        assert singles == [str(late)] + [str(row) for row in newest_first]

        # the limit's own edges live in the validation test


def _cursor_of(client: TestClient, owner: dict[str, str],
               instant: datetime.datetime) -> str:
    """Return the ``before`` cursor that points just below *instant*.

    Args:
        client: The API client.
        owner: The caller's headers.
        instant: The point the cursor is sought below.

    Returns:
        The cursor of the newest row strictly below *instant*.
    """
    body = _page(client.get(AUDIT, headers=owner, params={
        "limit": "1", "to": instant.isoformat()}))
    return body["next_before"]


#: A well-formed id no row carries, for cursors a caller makes up.
_ID = "00000000-0000-4000-8000-000000000000"


def _forged_cursor(payload: dict[str, object]) -> str:
    """Return a cursor in the reader's own encoding, holding *payload*."""
    return base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode()).decode()


def test_ac_5_validation(tmp_path: Path) -> None:
    """AC-5: every parameter is validated — capped, typed, closed.

    An unknown query parameter, a bad uuid, an over-long or empty
    action, a naive or date-only timestamp, a range that runs
    backwards, a page size outside its bounds or not a number, a
    garbage cursor, and both cursors at once are each a 422 naming
    the field. The page size the route admits runs from 1 to its cap.
    """
    with _database_world(tmp_path, "validation") as world:
        client = _client()
        owner = _bearer(world.owner_a)
        _append(organisation_id=world.org_a, created_at=_T0)
        bad: dict[str, dict[str, str]] = {
            "an unknown parameter": {"horse": "pale"},
            "a bad project id": {"project_id": "not-a-uuid"},
            "a bad actor id": {"actor_user_id": "0000"},
            "an empty action": {"action": ""},
            "an over-long action": {"action": "a" * 101},
            "a naive from": {"from": "2026-12-01T12:00:00"},
            "a date-only from": {"from": "2026-12-01"},
            "a naive to": {"to": "2026-12-02T12:00:00"},
            "a reversed range": {
                "from": (_T0 + _SECOND).isoformat(),
                "to": _T0.isoformat()},
            "page size zero": {"limit": "0"},
            "page size negative": {"limit": "-1"},
            "page size past the cap": {"limit": str(MAX_LIMIT + 1)},
            "page size past all bounds": {"limit": "10000"},
            "a page size that is not a number": {"limit": "many"},
            "a garbage cursor": {"before": "%%%not-a-cursor%%%"},
            "both cursors": {"before": "whatever", "after": "whatever"},
            # Values that hold a valid part, or that only fail further
            # in: each would otherwise reach the database or the clock.
            "an action around a valid name": {"action": "!!a.b!!"},
            "an action holding a NUL": {"action": "a.b\x00c"},
            "a from before the first UTC instant": {
                "from": "0001-01-01T00:00:00+14:00"},
            "a to past the last UTC instant": {
                "to": "9999-12-31T23:59:59-14:00"},
            "a cursor before the first UTC instant": {
                "before": _forged_cursor(
                    {"t": "0001-01-01T00:00:00+14:00", "i": _ID})},
            "a cursor past the last UTC instant": {
                "after": _forged_cursor(
                    {"t": "9999-12-31T23:59:59-14:00", "i": _ID})},
            "a cursor whose id is a number": {
                "before": _forged_cursor({"t": _T0.isoformat(), "i": 5})},
            "a cursor nested past any parser": {
                "before": base64.urlsafe_b64encode(b"[" * 30_000).decode()},
            "an over-long cursor": {"before": "A" * 257},
            "a bad format on the export": {"format": "pdf"},
        }
        for what, params in bad.items():
            response = client.get(AUDIT, headers=owner, params=params)
            body = _assert_error_shape(
                response, status=422, code="validation_error")
            field = next(iter(params))
            assert field in body["error"]["message"], (
                f"the refusal of {what} names no field: {body}")
        # The export takes the same filters, so it refuses the same values.
        for what in ("an action holding a NUL",
                     "a from before the first UTC instant",
                     "a to past the last UTC instant"):
            _assert_error_shape(
                client.get(EXPORT, headers=owner,
                           params={"format": "csv", **bad[what]}),
                status=422, code="validation_error")
        response = client.get(EXPORT, headers=owner, params={
            "format": "pdf"})
        _assert_error_shape(
            response, status=422, code="validation_error")

        for limit in ("1", str(DEFAULT_LIMIT), str(MAX_LIMIT)):
            _page(client.get(AUDIT, headers=owner,
                             params={"limit": limit}))


def _plant_export_rows(count: int, organisation_id: uuid.UUID) -> None:
    """Insert *count* probe rows in bulk, for the export's bound."""
    from app.core import database
    from app.models import AuditEvent

    rows = [
        {"id": uuid.uuid4(), "organisation_id": organisation_id,
         "action": "probe.created", "object_type": "probe",
         "details": {}, "actor_type": "org_member",
         "actor_user_id": uuid.UUID(int=1),
         "created_at": _T0 + datetime.timedelta(seconds=number)}
        for number in range(count)
    ]
    with database.SessionLocal() as session:
        session.execute(insert(AuditEvent), rows)
        session.commit()


def test_ac_5_export(tmp_path: Path) -> None:
    """AC-5: the export carries the same filter, safely, inside a bound.

    JSON and CSV carry exactly the rows the list's filter selects, and
    both arrive as an attachment a browser saves rather than shows. A
    value that would run as a formula in a spreadsheet is defused —
    the cell begins with a quote, per the OWASP CSV-injection page —
    and a non-ASCII identifier survives the CSV round-trip as UTF-8.
    Past the row cap the export is refused rather than truncated:
    a file that silently stops halfway is a false record.
    """
    from app.models import AuditEvent

    with _database_world(tmp_path, "export") as world:
        client = _client()
        owner = _bearer(world.owner_a)
        kept = _append(
            organisation_id=world.org_a, project_id=world.project_a1,
            actor_type="org_member", actor_user_id=world.owner_a,
            action="project.created", object_type="project",
            object_id=str(world.project_a1), request_id="req-export",
            details={"fields": "title,status"}, created_at=_T0)
        dropped = _append(
            organisation_id=world.org_a, actor_type="org_member",
            actor_user_id=world.owner_a,
            action="client.created", object_type="client",
            created_at=_T0 + _SECOND)
        # planted by hand: shapes the seam refuses, an old row could
        # still hold, and the exporter must not execute or mangle
        dangerous = _append(
            organisation_id=world.org_a, actor_type=None,
            action="probe.executed", object_type="probe",
            object_id="=1+1", request_id="@sum(a1:a9)",
            details={"plus": "+2+3", "minus": "-1-1", "at": "@ref",
                     "tab": "\tindent", "cr": "\rstart",
                     "unicode": "öresund-ånge", "quote": 'x"y'},
            created_at=_T0 + 2 * _SECOND)
        params = {"project_id": str(world.project_a1)}

        # --- JSON ---------------------------------------------------------
        response = client.get(EXPORT, headers=owner, params={
            **params, "format": "json"})
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith(
            "application/json")
        disposition = response.headers["content-disposition"]
        assert disposition.startswith("attachment; filename="), disposition
        assert '"' in disposition and "\\" not in disposition, disposition
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "no-store"
        payload = response.json()
        assert [item["id"] for item in payload] == [str(kept)], payload
        listed = _page(client.get(AUDIT, headers=owner, params=params))
        assert payload == listed["items"], (
            "the JSON export and the list disagree on the same filter")

        # --- CSV ----------------------------------------------------------
        response = client.get(EXPORT, headers=owner, params={
            **params, "format": "csv"})
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("text/csv")
        assert "charset=utf-8" in response.headers["content-type"]
        disposition = response.headers["content-disposition"]
        assert disposition.startswith("attachment; filename="), disposition
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "no-store"
        raw = response.content
        assert raw.decode("utf-8")  # the file is UTF-8 through and through
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8"), newline="")))
        assert rows[0] == CSV_HEADER, rows[0]
        assert len(rows) == 2, rows
        row = dict(zip(CSV_HEADER, rows[1], strict=True))
        assert row["id"] == str(kept)
        assert row["action"] == "project.created"
        assert row["request_id"] == "req-export"
        assert json.loads(row["details"]) == {"fields": "title,status"}

        # another organisation's project is the list's one 404, not an
        # empty file that would confirm nothing happened there
        for fmt in ("json", "csv"):
            _assert_error_shape(
                client.get(EXPORT, headers=owner, params={
                    "project_id": str(world.project_b1), "format": fmt}),
                status=404, code="not_found")

        # the dangerous row, on the export's own filter
        response = client.get(EXPORT, headers=owner, params={
            "action": "probe.executed", "format": "csv"})
        assert response.status_code == 200, response.text
        rows = list(csv.reader(
            io.StringIO(response.content.decode("utf-8"), newline="")))
        assert len(rows) == 2, rows
        row = dict(zip(CSV_HEADER, rows[1], strict=True))
        assert row["object_id"] == "'=1+1", row
        assert row["request_id"] == "'@sum(a1:a9)", row
        details = json.loads(row["details"])
        for key, field in (("+2+3", "plus"), ("-1-1", "minus"),
                           ("@ref", "at"), ("\tindent", "tab"),
                           ("\rstart", "cr")):
            assert details[field] == "'" + key, (field, details[field])
        assert details["unicode"] == "öresund-ånge", details
        assert details["quote"] == 'x"y', details
        for cell in rows[1]:
            assert not cell.startswith(("=", "+", "-", "@", "\t", "\r")), (
                "a cell would run as a formula: " + cell[:24])

        # the other gates: the export is the organisation's too
        _assert_error_shape(
            client.get(EXPORT, headers=_bearer(world.client_user_a1),
                       params={"format": "json"}),
            status=403, code="forbidden")
        _assert_error_shape(
            client.get(EXPORT), status=401, code="unauthorized")

        # --- the bound ----------------------------------------------------
        purge_audit_events(
            delete(AuditEvent).where(AuditEvent.id.in_(
                (kept, dropped, dangerous))))
        _plant_export_rows(EXPORT_MAX_ROWS, world.org_a)
        response = client.get(EXPORT, headers=owner, params={"format": "csv"})
        assert response.status_code == 200, response.text
        count = len(list(csv.reader(
            io.StringIO(response.content.decode("utf-8"), newline="")))) - 1
        assert count == EXPORT_MAX_ROWS, count
        _append(organisation_id=world.org_a, created_at=_T0 - _SECOND)
        body = _assert_error_shape(client.get(
            EXPORT, headers=owner, params={"format": "csv"}),
            status=422, code="export_too_large")
        assert "filter" in body["error"]["message"].lower(), body
        # narrowing brings it back inside the bound
        response = client.get(EXPORT, headers=owner, params={
            "format": "csv", "from": _T0.isoformat()})
        assert response.status_code == 200, response.text


# ----------------------------------------------------------------------
# The migration's own cycle
# ----------------------------------------------------------------------


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the migration cycle proof needs the Postgres leg",
)
def test_migration_0010_cycle_postgres() -> None:
    """The 0010 migration: the columns and the guard, both ways.

    From head, a downgrade to 0009 removes the guard, the rule and
    the columns cleanly; the upgrade restores them with the grants exact.
    A row that predates the migration takes the columns as NULLs —
    the record is never rewritten with a guess. A fresh database has
    the guard from the first revision, because every revision applies
    the whole policy package. There is exactly one head, and
    ``alembic check`` holds.
    """
    from alembic.script import ScriptDirectory

    from alembic import command
    from app.core import database

    url = the_bootstrap.TEST_DATABASE_URL
    config = _alembic_config(url)
    heads = ScriptDirectory.from_config(config).get_heads()
    assert len(heads) == 1, f"alembic has more than one head: {heads}"

    database.configure_database(url)

    def _columns_present() -> bool:
        """Return whether the audit table holds the seam's columns."""
        names = _rows(
            url,
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = 'audit_events'")
        return {row[0] for row in names} >= {"actor_type", "request_id"}

    def _guard_present() -> bool:
        """Return whether the audit table carries the append-only guard."""
        return bool(_rows(
            url,
            "SELECT 1 FROM pg_trigger"
            " WHERE tgrelid = 'public.audit_events'::regclass"
            " AND NOT tgisinternal"))

    def _grants_exact() -> None:
        """Assert the request role holds exactly INSERT and SELECT."""
        holds = _rows(
            url,
            "SELECT privilege_type FROM information_schema.role_table_grants"
            " WHERE grantee = 'authenticated' AND table_schema = 'public'"
            " AND table_name = 'audit_events' ORDER BY privilege_type")
        assert [row[0] for row in holds] == ["INSERT", "SELECT"], holds

    try:
        command.upgrade(config, "head")
        command.check(config)
        assert _columns_present() and _guard_present() and guard_armed()
        _grants_exact()

        # 0010's own downgrade, whatever revisions sit above it now:
        # the guard, the rule and the columns go
        command.downgrade(config, "0009")
        assert not _columns_present(), "the columns survived the downgrade"
        assert not _guard_present(), "the guard survived the downgrade"

        # a row that predates the migration takes the columns as NULLs
        from app.models import AuditEvent, Organisation

        with database.SessionLocal() as session:
            legacy_org = Organisation(
                id=uuid.uuid4(), name="WO-26 legacy",
                slug=f"wo26-legacy-{uuid.uuid4().hex[:12]}")
            session.add(legacy_org)
            session.flush()
            session.execute(text(
                "INSERT INTO public.audit_events"
                " (id, organisation_id, action, object_type, details,"
                "  created_at) VALUES (:id, :org, 'probe.legacy', 'probe',"
                "  '{}', :at)"), {
                    "id": uuid.uuid4(), "org": legacy_org.id, "at": _T0})
            session.commit()
            organisation_id = legacy_org.id
        command.upgrade(config, "head")
        legacy = _rows(
            url, "SELECT actor_type, request_id FROM public.audit_events"
                 " WHERE action = 'probe.legacy'")
        assert legacy == [(None, None)], legacy
        assert _columns_present() and _guard_present() and guard_armed()
        _grants_exact()
        # the guard refuses the owner's own delete: the row stands
        with pytest.raises(DBAPIError), database.SessionLocal() as session:
            session.execute(text(
                "DELETE FROM public.audit_events"
                " WHERE action = 'probe.legacy'"))
        assert _rows(
            url, "SELECT count(*) FROM public.audit_events"
                 " WHERE action = 'probe.legacy'") == [(1,)]
        purge_audit_events(delete(AuditEvent).where(
            AuditEvent.action == "probe.legacy"))
        assert _rows(
            url, "SELECT count(*) FROM public.audit_events"
                 " WHERE action = 'probe.legacy'") == [(0,)]
        with database.SessionLocal() as session:
            session.execute(delete(Organisation).where(
                Organisation.id == organisation_id))
            session.commit()

        # a fresh database: the guard from the first revision
        command.downgrade(config, "base")
        command.upgrade(config, "+1")
        assert _guard_present() and guard_armed(), (
            "a fresh database at revision 0001 carries no guard")
        command.upgrade(config, "head")
        assert _columns_present() and _guard_present() and guard_armed()
        _grants_exact()
        command.check(config)
    finally:
        command.upgrade(config, "head")
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)
