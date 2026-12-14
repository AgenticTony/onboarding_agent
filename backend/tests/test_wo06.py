"""Contract tests for WO-06 Slice S1: bootstrap, admin API, status machine.

``test_ac_1`` … ``test_ac_3`` mirror the acceptance criteria of
``BUILD-ORDER.md`` §WO-06 (Slice S1) one for one, at the exact node ids
the contract names. The application imports sit inside the test
functions on purpose: each criterion names its own missing thing, and
the red run must show each test failing for its own reason, not the
suite dying at collection.

What each criterion proves here:

* AC-1 — ``python -m app.cli bootstrap-owner`` creates the organisation
  and its owner membership through the stubbed Admin-API seam, exactly
  once however often it runs; without the service key it exits non-zero
  having written nothing and contacted nothing; an email that already
  belongs to another organisation is refused without naming either
  organisation's private data; the slug is derived, unique and capped.
* AC-2 — the six admin endpoints are organisation-members-only (a
  client principal gets 403 everywhere), reads open to every active
  role, writes closed to ``owner``/``admin``/``analyst`` with a viewer
  refused at 403 before any row or audit event exists; every successful
  write leaves exactly one audit event naming actor, organisation,
  object and action, in the same transaction (a failing audit insert
  rolls the write back); bodies are pydantic-strict with
  ``extra="forbid"``, column-length caps and email validation, and a
  foreign or missing project id is one indistinguishable 404.
* AC-3 — the project status table is one closed function whose full
  8x8 matrix is pinned here cell by cell (so no state can be added and
  no edge removed without this file changing), the eight values are the
  model's own ``CHECK`` values, and through ``PATCH`` a legal edge
  writes one event while an illegal edge answers 409 having written
  nothing at all — not the status, not ``updated_at``, not an event.

The Postgres leg additionally proves, inside ``test_ac_2``, what SQLite
cannot (invariant 9): the unscoped list shows one organisation's rows
only, and the database policies themselves refuse a viewer's write
while accepting an analyst's — the route's dependency and the policy
agree, live.
"""

from __future__ import annotations

import ast
import dataclasses
import re
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import conftest as the_bootstrap
import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from sqlalchemy import func, select

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"

# The fixture Supabase project. The URL is never contacted: the JWKS
# fetcher is an in-memory stub and the Admin API is a stub seam.
SUPABASE_URL = "https://portal-wo06-test.supabase.co"
ISSUER = f"{SUPABASE_URL}/auth/v1"
AUDIENCE = "authenticated"
_NOW = int(time.time())

# The sentinel a test passes as the service key. Deliberately not
# key-shaped: no suite file ever carries a literal that looks like a
# real secret.
SERVICE_KEY_SENTINEL = "service-key-set-for-test"

# The eight project states, pinned here so a ninth cannot appear in the
# module without this matrix changing (AC-3).
STATES = (
    "draft", "invited", "in_progress", "discovery_complete",
    "in_review", "approved", "handed_over", "archived",
)

# The full expected transition matrix, one pinned cell per (from, to).
_LEGAL: dict[str, tuple[str, ...]] = {
    "draft": ("invited", "archived"),
    "invited": ("in_progress", "archived"),
    "in_progress": ("discovery_complete", "archived"),
    "discovery_complete": ("in_review", "archived"),
    "in_review": ("approved", "in_progress", "archived"),
    "approved": ("handed_over", "archived"),
    "handed_over": ("archived",),
    "archived": (),
}


def _expected(source: str, target: str) -> bool:
    """Return the pinned matrix's verdict for one edge."""
    return target in _LEGAL[source]


# --------------------------------------------------------------------------
# Key pair and token minting, all in memory (the WO-05 pattern)
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _SigningKey:
    """One test signing key: its id, private key and public JWK."""

    kid: str
    alg: str
    private: Any
    jwk: dict[str, Any]


def _ec_key(kid: str) -> _SigningKey:
    """Return a fresh EC P-256 signing key pair as a JWKS entry."""
    private = ec.generate_private_key(ec.SECP256R1())
    jwk = pyjwt.algorithms.ECAlgorithm.to_jwk(private.public_key(), as_dict=True)
    jwk.update({"kid": kid, "alg": "ES256", "use": "sig"})
    return _SigningKey(kid, "ES256", private, jwk)


_EC_KEY = _ec_key("wo06-ec-1")


class _StubJwks:
    """An in-memory JWKS fetcher that counts every call it receives."""

    def __init__(self) -> None:
        """Serve the one test key set forever."""
        self.calls = 0

    def __call__(self, url: str, timeout: float) -> dict[str, Any]:
        """Return the test key set, recording the call."""
        self.calls += 1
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
    owner_b: uuid.UUID
    client_a: uuid.UUID
    client_b: uuid.UUID
    project_a1: uuid.UUID
    project_b1: uuid.UUID
    client_user_a1: uuid.UUID


def _alembic_config(url: str) -> object:
    """Return an Alembic configuration pinned to one database URL."""
    from alembic.config import Config

    config = Config(str(BACKEND / "alembic.ini"))
    config.attributes["sqlalchemy_url"] = url
    return config


def _seed_world() -> _World:
    """Seed the two-organisation world through the service factory."""
    from app.core import database
    from app.models import Client, Organisation, OrgMember, Project, ProjectMember

    world = _World(
        org_a=uuid.uuid4(), org_b=uuid.uuid4(),
        owner_a=uuid.uuid4(), admin_a=uuid.uuid4(),
        analyst_a=uuid.uuid4(), viewer_a=uuid.uuid4(),
        owner_b=uuid.uuid4(),
        client_a=uuid.uuid4(), client_b=uuid.uuid4(),
        project_a1=uuid.uuid4(), project_b1=uuid.uuid4(),
        client_user_a1=uuid.uuid4(),
    )
    with database.SessionLocal() as session:
        session.add(Organisation(
            id=world.org_a, name="Alpha",
            slug=f"alpha-{uuid.uuid4().hex}"))
        session.add(Organisation(
            id=world.org_b, name="Beta",
            slug=f"beta-{uuid.uuid4().hex}"))
        session.flush()
        for user, role in (
            (world.owner_a, "owner"),
            (world.admin_a, "admin"),
            (world.analyst_a, "analyst"),
            (world.viewer_a, "viewer"),
        ):
            session.add(OrgMember(
                id=uuid.uuid4(), organisation_id=world.org_a,
                user_id=user, role=role))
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
            id=world.project_b1, organisation_id=world.org_b,
            client_id=world.client_b, title="Beta one"))
        session.flush()
        session.add(ProjectMember(
            id=uuid.uuid4(), organisation_id=world.org_a,
            project_id=world.project_a1, user_id=world.client_user_a1))
        session.commit()
    return world


def _purge_world(world: _World) -> None:
    """Delete everything the world seeded, and prove nothing remains."""
    from sqlalchemy import delete

    from app.core import database
    from app.models import (
        AuditEvent,
        Client,
        Organisation,
        OrgMember,
        Project,
        ProjectMember,
    )

    with database.SessionLocal() as session:
        session.execute(delete(AuditEvent).where(
            AuditEvent.organisation_id.in_((world.org_a, world.org_b))))
        session.execute(delete(ProjectMember).where(
            ProjectMember.organisation_id.in_((world.org_a, world.org_b))))
        session.execute(delete(Project).where(
            Project.organisation_id.in_((world.org_a, world.org_b))))
        session.execute(delete(Client).where(
            Client.organisation_id.in_((world.org_a, world.org_b))))
        session.execute(delete(OrgMember).where(
            OrgMember.organisation_id.in_((world.org_a, world.org_b))))
        session.execute(delete(Organisation).where(
            Organisation.id.in_((world.org_a, world.org_b))))
        session.commit()
        for model in (Organisation, OrgMember, Client, Project,
                      ProjectMember, AuditEvent):
            remaining = session.execute(
                select(func.count()).select_from(model)
            ).scalar_one()
            assert remaining == 0, (
                f"{model.__tablename__} still holds {remaining} row(s)"
                " after cleanup"
            )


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


@contextmanager
def _database_world(tmp_path: Path) -> Iterator[_World]:
    """Prepare the database, seed the world, and leave nothing behind."""
    from app.core import database

    url = (
        the_bootstrap.TEST_DATABASE_URL
        if the_bootstrap.IS_POSTGRES
        else f"sqlite:///{tmp_path / 'wo06_world.db'}"
    )
    _migrate(url)
    world = _seed_world()
    try:
        yield world
    finally:
        _purge_world(world)
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)


@contextmanager
def _empty_database(tmp_path: Path, name: str = "empty") -> Iterator[None]:
    """Prepare an empty database: tables, no rows.

    Args:
        tmp_path: The test's scratch directory (SQLite leg).
        name: The database's file name on the SQLite leg, so separate
            blocks inside one test never share a file.
    """
    from app.core import database

    url = (
        the_bootstrap.TEST_DATABASE_URL
        if the_bootstrap.IS_POSTGRES
        else f"sqlite:///{tmp_path / f'wo06_{name}.db'}"
    )
    _migrate(url)
    try:
        yield
    finally:
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)


def _table_counts() -> dict[str, int]:
    """Count every table's rows through the service factory."""
    from app.core import database
    from app.models import Base

    with database.SessionLocal() as session:
        return {
            table.name: session.execute(
                select(func.count()).select_from(table)
            ).scalar_one()
            for table in Base.metadata.sorted_tables
        }


def _audit_rows(**filters: object) -> list[Any]:
    """Return every audit row matching *filters*, through the service path."""
    from app.core import database
    from app.models import AuditEvent

    with database.SessionLocal() as session:
        return list(session.scalars(
            select(AuditEvent).filter_by(**filters)
        ).all())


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


class _RefusingAdmin:
    """A seam double that fails the test the moment it is contacted."""

    def __call__(self, email: str, settings: object = None) -> uuid.UUID:
        """Refuse: the no-key path must never reach the Admin API."""
        raise AssertionError(
            "the Admin API seam was contacted although the service key"
            " was not set")


# --------------------------------------------------------------------------
# AC-1 — the bootstrap command
# --------------------------------------------------------------------------


def _run_cli(
    argv: list[str],
    *,
    settings: object,
    admin: Callable[..., uuid.UUID],
    capsys: pytest.CaptureFixture[str],
) -> tuple[int, str]:
    """Run the CLI in-process; return its exit status and all output."""
    from app.cli import main

    try:
        status: int = main(argv, settings=settings, admin=admin)  # type: ignore[arg-type]
    except SystemExit as exit_request:  # pragma: no cover - defensive
        code = exit_request.code
        status = 1 if code is None else int(code)
    captured = capsys.readouterr()
    return status, captured.out + captured.err


def test_ac_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """AC-1: idempotent bootstrap, refusing without the key before anything.

    The command creates the organisation, its owner membership and one
    audit event through the stubbed seam; a second run with the same
    email and organisation name changes nothing at all (no rows, no new
    event); with the service key unset it exits non-zero having written
    no row and contacted nothing; an email that already belongs to
    another organisation is refused with the first organisation
    untouched and neither organisation's private data in the message;
    the slug is derived from the name, unique under collision and
    capped at the column length.
    """
    from app.cli import main  # noqa: F401  # red-first: this module is this order's own
    from app.core import database
    from app.core.config import Settings
    from app.models import AuditEvent, Client, Organisation, OrgMember

    def _cli_org_ids() -> set[uuid.UUID]:
        """Return every organisation id the database holds right now."""
        with database.SessionLocal() as session:
            return set(session.scalars(select(Organisation.id)))

    def _drop_cli_organisations(target: set[uuid.UUID]) -> None:
        """Delete the organisations a CLI block created, and theirs only."""
        from sqlalchemy import delete

        with database.SessionLocal() as session:
            session.execute(delete(AuditEvent).where(
                AuditEvent.organisation_id.in_(target)))
            session.execute(delete(OrgMember).where(
                OrgMember.organisation_id.in_(target)))
            session.execute(delete(Organisation).where(
                Organisation.id.in_(target)))
            session.commit()

    email = "owner@example.test"
    org_name = "Northwind Analysis"
    owner_user = uuid.uuid4()

    def _settings(
        *, key: str | None = SERVICE_KEY_SENTINEL,
    ) -> Settings:
        return Settings(
            supabase_service_key=key, supabase_url=SUPABASE_URL, env="test")

    def _bootstrap(
        mail: str, name: str, admin: Callable[..., uuid.UUID],
    ) -> tuple[int, str]:
        """Run one bootstrap invocation and return status plus output."""
        return _run_cli(
            ["bootstrap-owner", "--email", mail, "--org", name],
            settings=_settings(), admin=admin, capsys=capsys)

    stub = _StubAdmin(owner_user)

    # No key: non-zero, nothing called, nothing written.
    with _empty_database(tmp_path, "nokey"):
        before = _table_counts()
        status, output = _run_cli(
            ["bootstrap-owner", "--email", email, "--org", org_name],
            settings=_settings(key=None), admin=_RefusingAdmin(), capsys=capsys)
        assert status != 0, "a missing service key must exit non-zero"
        assert _table_counts() == before, (
            "the bootstrap wrote something although the service key"
            " was not set"
        )
        assert SERVICE_KEY_SENTINEL not in output

    # No Supabase URL: fail closed the same way, nothing written.
    from app.core.config import Settings as _Settings

    with _empty_database(tmp_path, "nourl"):
        before = _table_counts()
        status, output = _run_cli(
            ["bootstrap-owner", "--email", email, "--org", org_name],
            settings=_Settings(
                supabase_service_key=None, supabase_url=None, env="test"),
            admin=_RefusingAdmin(), capsys=capsys)
        assert status != 0
        assert _table_counts() == before

    # A blank organisation name is refused: whitespace is not a name.
    with _empty_database(tmp_path, "blank"):
        before = _table_counts()
        status, output = _run_cli(
            ["bootstrap-owner", "--email", email, "--org", "   "],
            settings=_settings(), admin=_RefusingAdmin(), capsys=capsys)
        assert status != 0, output
        assert _table_counts() == before

    # The slug rule, unit-checked: Swedish transliterates rather than
    # vanishing (ADR-015), a long name caps without a dangling
    # hyphen, and a name with no Latin content still yields a slug.
    from app.organisations.slugs import slugify

    for name, expected in (
        ("Öresund Analys AB", "oresund-analys-ab"),
        ("Åre Byggtjänst", "are-byggtjanst"),
        ("Smålands årsstämma", "smalands-arsstamma"),
        ("Straße und Ähren", "strasse-und-ahren"),
        ("日本株式会社", "org"),
        ("  --Test--  Co  ", "test-co"),
    ):
        assert slugify(name) == expected, (name, slugify(name))
    assert slugify("Å" * 130) == "a" * 120
    assert len(slugify("ab-" * 50)) <= 120
    assert not slugify("ab-" * 50).endswith("-")

    with _empty_database(tmp_path, "happy"):
        pre_existing = _cli_org_ids()
        try:
            # The happy path: one organisation, one owner, one audit
            # event.
            status, output = _bootstrap(email, org_name, stub)
            assert status == 0, output
            assert stub.calls == [email]
            with database.SessionLocal() as session:
                organisations = list(session.scalars(select(Organisation)))
                assert len(organisations) == 1
                organisation = organisations[0]
                assert organisation.name == org_name
                assert organisation.slug == "northwind-analysis"
                members = list(session.scalars(select(OrgMember)))
                assert len(members) == 1
                assert members[0].user_id == owner_user
                assert members[0].organisation_id == organisation.id
                assert members[0].role == "owner"
                assert members[0].status == "active"
                assert len(list(session.scalars(select(Client)))) == 0
            events = _audit_rows(organisation_id=organisation.id)
            assert len(events) == 1, (
                "the bootstrap must leave one audit event")
            assert events[0].action == "organisation.bootstrapped"
            assert events[0].object_type == "organisation"
            assert events[0].object_id == str(organisation.id)
            assert events[0].actor_user_id is None, "the CLI has no user"
            assert events[0].project_id is None

            # Idempotent: same email, same organisation, nothing changes.
            status, output = _bootstrap(email, org_name, stub)
            assert status == 0, output
            with database.SessionLocal() as session:
                organisations = list(session.scalars(select(Organisation)))
                assert len(organisations) == 1
                assert organisations[0].id == organisation.id
                assert len(list(session.scalars(select(OrgMember)))) == 1
            assert len(_audit_rows()) == 1, (
                "the idempotent rerun wrote another audit event"
            )

            # A second owner with the same organisation name: a second
            # organisation whose slug is unique, not a clash.
            other_user = uuid.uuid4()
            status, output = _bootstrap(
                "second@example.test", org_name, _StubAdmin(other_user))
            assert status == 0, output
            with database.SessionLocal() as session:
                slugs = sorted(row[0] for row in session.execute(
                    select(Organisation.slug)))
            assert len(slugs) == 2, slugs
            assert slugs[0] == "northwind-analysis", slugs
            assert slugs[1].startswith("northwind-analysis-"), slugs

            # An email that already owns an organisation: refused, and
            # the refusal names neither organisation's private data.
            before_counts = _table_counts()
            status, output = _bootstrap(
                "second@example.test", "Somewhere Else",
                _StubAdmin(other_user))
            assert status != 0
            assert "northwind" not in output.lower(), output
            assert "somewhere" not in output.lower(), output
            assert SERVICE_KEY_SENTINEL not in output
            assert _table_counts() == before_counts, (
                "the refused bootstrap changed the database"
            )

            # An organisation name longer than the column is refused
            # outright — never truncated (SQLite would accept what
            # Postgres refuses; the refusal is the portable behaviour).
            before_counts = _table_counts()
            status, output = _bootstrap(
                "third@example.test", "N" * 300, _StubAdmin(uuid.uuid4()))
            assert status != 0, output
            assert _table_counts() == before_counts, (
                "the refused over-long-name bootstrap changed the database"
            )
            # A name of exactly the column's length bootstraps, and its
            # slug fills the slug column to its cap without exceeding it.
            status, output = _bootstrap(
                "third@example.test", "n" * 120, _StubAdmin(uuid.uuid4()))
            assert status == 0, output
            with database.SessionLocal() as session:
                long_slug = session.scalars(select(Organisation.slug).where(
                    Organisation.name == "n" * 120)).one()
            assert long_slug == "n" * 120, long_slug
            assert len(long_slug) <= 120, long_slug

            # A Swedish name transliterates end to end, through the
            # whole command.
            status, output = _bootstrap(
                "fifth@example.test", "Öresund Analys AB",
                _StubAdmin(uuid.uuid4()))
            assert status == 0, output
            with database.SessionLocal() as session:
                swedish_slug = session.scalars(select(Organisation.slug).where(
                    Organisation.name == "Öresund Analys AB")).one()
            assert swedish_slug == "oresund-analys-ab", swedish_slug

            # The slug race: the first derived candidate collides with
            # a slug committed after this run read the table, and the
            # insert's unique constraint refuses it — the retry derives
            # a fresh candidate and the bootstrap still succeeds.
            import app.cli as cli_module
            from app.organisations import slugs as slugs_module

            with database.SessionLocal() as session:
                session.add(Organisation(
                    id=uuid.uuid4(), name="Race Condition Seeded",
                    slug="race-condition-co"))
                session.commit()
            served: list[str] = []

            def _colliding_once(taken: object, base: str) -> str:
                """Serve the seeded slug first, then the real rule."""
                served.append(base)
                if len(served) == 1:
                    return "race-condition-co"
                return slugs_module.unique_slug(taken, base)

            monkeypatch_cli = pytest.MonkeyPatch()
            monkeypatch_cli.setattr(
                cli_module, "unique_slug", _colliding_once)
            try:
                status, output = _bootstrap(
                    "sixth@example.test", "Race Condition Co",
                    _StubAdmin(uuid.uuid4()))
                assert status == 0, output
                assert len(served) == 2, (
                    "the colliding slug was never retried")
            finally:
                monkeypatch_cli.undo()
            with database.SessionLocal() as session:
                race_slug = session.scalars(select(Organisation.slug).where(
                    Organisation.name == "Race Condition Co")).one()
            assert race_slug != "race-condition-co", race_slug
            assert race_slug.startswith("race-condition-co-"), race_slug

            # The key never reaches any output, success or refusal.
            status, output = _bootstrap(
                "fourth@example.test", "Quiet Co", _StubAdmin(uuid.uuid4()))
            assert status == 0
            assert SERVICE_KEY_SENTINEL not in output
        finally:
            _drop_cli_organisations(_cli_org_ids() - pre_existing)


def test_ac_1_seam() -> None:
    """AC-1, the seam's own HTTP half: offline, through a mock transport.

    The real Admin API client runs against an in-memory transport —
    still no socket: the lookup-then-create line, the 422
    discrimination (``user_already_exists`` re-reads, anything else is
    a validation refusal), the failure statuses, both headers
    carrying the service key, and no error message ever containing it.
    """
    import httpx2

    from app.integrations.supabase_admin import (
        SupabaseAdminClient,
        SupabaseAdminError,
    )

    owner = uuid.uuid4()
    seen: list[tuple[str, str]] = []
    seen_headers: list[object] = []

    def _client(handler: Callable[[object], object]) -> SupabaseAdminClient:
        """Return the seam wired to one mock transport handler."""
        return SupabaseAdminClient(
            SUPABASE_URL, SERVICE_KEY_SENTINEL,
            transport=httpx2.MockTransport(handler))

    def _scripted(
        first_page: list[dict[str, object]],
        later_pages: list[dict[str, object]],
        posts: list[tuple[int, dict[str, object]]],
    ) -> Callable[[object], object]:
        """Serve scripted list pages and create answers, in order."""
        state = {"first": True}

        def switching(request: object) -> object:
            """Answer list calls from the first page, then the later."""
            seen.append((request.method, str(request.url.path)))
            seen_headers.append(request.headers)
            if request.method == "GET":
                if state["first"]:
                    state["first"] = False
                    return httpx2.Response(200, json={"users": first_page})
                return httpx2.Response(200, json={"users": later_pages})
            status, body = posts.pop(0)
            return httpx2.Response(status, json=body)

        return switching

    def _user(uid: uuid.UUID, mail: str) -> dict[str, object]:
        """One listed user carrying the id and a matching email."""
        return {"id": str(uid), "email": mail}

    # The lookup finds the user: one GET, no POST.
    client = _client(_scripted([_user(owner, "race@example.test")], [], []))
    assert client.get_or_create_user_by_email("race@example.test") == owner
    assert seen == [("GET", "/auth/v1/admin/users")]
    assert seen_headers[0]["apikey"] == SERVICE_KEY_SENTINEL
    assert seen_headers[0]["authorization"] == (
        f"Bearer {SERVICE_KEY_SENTINEL}")

    # The list is empty and the create answers the user.
    created = uuid.uuid4()
    seen.clear()
    client = _client(_scripted(
        [], [], [(200, {"id": str(created)})]))
    assert client.get_or_create_user_by_email(
        "fresh@example.test") == created
    assert seen == [("GET", "/auth/v1/admin/users"),
                    ("POST", "/auth/v1/admin/users")]

    # A 422 that names the race re-reads and returns the user.
    seen.clear()
    client = _client(_scripted(
        [], [_user(owner, "race@example.test")],
        [(422, {"error_code": "user_already_exists"})]))
    assert client.get_or_create_user_by_email("race@example.test") == owner
    assert [step[0] for step in seen] == ["GET", "POST", "GET"]

    # A 422 that names anything else is a validation refusal, and the
    # message never carries the key.
    client = _client(_scripted(
        [], [],
        [(422, {"error_code": "validation_failed",
                "msg": "the address is not deliverable"})]))
    with pytest.raises(SupabaseAdminError) as refused:
        client.get_or_create_user_by_email("bad-address@example.test")
    assert SERVICE_KEY_SENTINEL not in str(refused.value)

    # A non-200 is a plain failure naming the status, never the key.
    def _unauthorized(request: object) -> object:
        """Refuse everything with 401."""
        return httpx2.Response(401, json={"msg": "Invalid API key"})

    client = _client(_unauthorized)
    with pytest.raises(SupabaseAdminError) as refused:
        client.get_or_create_user_by_email("anyone@example.test")
    assert "401" in str(refused.value)
    assert SERVICE_KEY_SENTINEL not in str(refused.value)


def test_ac_1_bootstrap_race_postgres(tmp_path: Path) -> None:
    """AC-1, the race: two bootstraps of one email, one organisation.

    Postgres only (the SQLite leg skips: the advisory lock is the
    proof here, and the Postgres leg runs every test). Two concurrent
    runs of the same email and name serialise on the per-user lock:
    both succeed, and the account ends with exactly one organisation,
    one owner membership and one audit event.
    """
    if not the_bootstrap.IS_POSTGRES:
        pytest.skip("the per-user lock is proven on the Postgres leg")
    from sqlalchemy import delete

    from app.cli import main
    from app.core import database
    from app.core.config import Settings
    from app.models import AuditEvent, Organisation, OrgMember

    settings = Settings(
        supabase_service_key=SERVICE_KEY_SENTINEL,
        supabase_url=SUPABASE_URL, env="test")
    owner = uuid.uuid4()
    stub = _StubAdmin(owner)
    name = "Race Owners"
    barrier = threading.Barrier(2)
    statuses: list[int] = []
    failures: list[BaseException] = []

    def _run() -> None:
        """One bootstrap, released by the barrier."""
        try:
            barrier.wait(timeout=30)
            statuses.append(main(
                ["bootstrap-owner", "--email", "race@example.test",
                 "--org", name],
                settings=settings, admin=stub))
        except SystemExit as exit_request:  # pragma: no cover - defensive
            statuses.append(int(exit_request.code or 1))
        except BaseException as error:
            failures.append(error)

    with _empty_database(tmp_path, "race"):
        threads = [threading.Thread(target=_run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        assert not failures, failures
        assert not any(thread.is_alive() for thread in threads), (
            "a bootstrap thread did not finish")
        assert statuses == [0, 0], statuses
        try:
            with database.SessionLocal() as session:
                organisations = list(session.scalars(
                    select(Organisation).where(Organisation.name == name)))
                assert len(organisations) == 1, (
                    "the racing bootstraps created two organisations")
                members = list(session.scalars(
                    select(OrgMember).where(OrgMember.user_id == owner)))
                assert len(members) == 1
                assert members[0].organisation_id == organisations[0].id
                assert members[0].role == "owner"
                events = list(session.scalars(select(AuditEvent).where(
                    AuditEvent.organisation_id == organisations[0].id)))
                assert len(events) == 1, (
                    "the idempotent loser of the race wrote an event too")
        finally:
            with database.SessionLocal() as session:
                session.execute(delete(AuditEvent).where(
                    AuditEvent.organisation_id.in_(
                        select(Organisation.id).where(
                            Organisation.name == name))))
                session.execute(delete(OrgMember).where(
                    OrgMember.user_id == owner))
                session.execute(delete(Organisation).where(
                    Organisation.name == name))
                session.commit()


# --------------------------------------------------------------------------
# AC-2 — the admin endpoints
# --------------------------------------------------------------------------


def _dependency_roles(path: Path, handler: str) -> tuple[str, ...]:
    """Return the roles one handler's ``require_org_member`` admits.

    Reads the route module's source: the roles handed to
    ``require_org_member(...)`` anywhere in the handler's signature.
    The policy-agreement proof compares these with the database
    policy's own role list, so a change on one side alone fails here.

    Args:
        path: The route module to read.
        handler: The handler function whose gate is extracted.

    Returns:
        The admitted roles, in source order; empty for any member.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == handler):
            continue
        for argument in list(node.args.args) + list(node.args.kwonlyargs):
            for element in ast.walk(argument.annotation or ast.Pass()):
                if (isinstance(element, ast.Call)
                        and isinstance(element.func, ast.Name)
                        and element.func.id == "Depends"
                        and element.args):
                    target = element.args[0]
                    if (isinstance(target, ast.Call)
                            and isinstance(target.func, ast.Name)
                            and target.func.id == "require_org_member"):
                        roles = tuple(
                            piece.value
                            for piece in target.args
                            if isinstance(piece, ast.Constant))
                        return roles
    raise AssertionError(f"{path.name}:{handler} declares no role gate")


def _policy_write_roles(table: str) -> frozenset[str]:
    """Return the roles the database's INSERT policy admits for *table*."""
    from app.core.rls import member_policies

    roles: set[str] = set()
    for spec in member_policies.POLICIES[table]:
        if spec.command != "INSERT" or not spec.with_check:
            continue
        roles.update(re.findall(r"'(\w+)'", spec.with_check))
    return frozenset(roles)


def test_ac_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    log_capture: object,
) -> None:
    """AC-2: members-only routes, the role split, validation, the audit seam.

    Reads are open to every active organisation role and writes are
    closed to ``owner``, ``admin`` and ``analyst`` — a split proven to
    agree with the database policy, from the source and, on Postgres,
    live against the catalog's own behaviour. A viewer's write is a 403
    that leaves no row and no audit event; a successful write leaves
    exactly one event naming actor, organisation, object and action, in
    the same transaction (a failing audit insert rolls the write back).
    Bodies are strict and closed: unknown fields, over-long values,
    malformed emails and values of the wrong type are 422s in the WO-02
    shape. A project-only principal gets 403 on every admin route. A
    foreign or missing project id is one indistinguishable 404.
    """
    from app.api.v1 import admin_clients  # red-first: this order's own routes
    from app.core import database
    from app.models import Client as ClientModel

    client = _client()

    with _database_world(tmp_path) as world:
        tokens = {
            user: _mint(user)
            for user in (
                world.owner_a, world.admin_a, world.analyst_a,
                world.viewer_a, world.owner_b, world.client_user_a1,
            )
        }

        # ------------------------------------------------ reads: any member
        for user in (world.owner_a, world.admin_a, world.analyst_a,
                     world.viewer_a):
            response = client.get(
                "/api/v1/admin/clients", headers=_auth(tokens[user]))
            assert response.status_code == 200, response.text
            response = client.get(
                "/api/v1/admin/projects", headers=_auth(tokens[user]))
            assert response.status_code == 200, response.text

        # The unscoped list is exactly the caller's organisation's, and
        # the other organisation's data is in no body (Postgres only:
        # SQLite has no row-level security, invariant 9).
        if the_bootstrap.IS_POSTGRES:
            clients_list = client.get(
                "/api/v1/admin/clients",
                headers=_auth(tokens[world.owner_a])).json()
            assert [row["name"] for row in clients_list] == ["Alpha client"]
            projects_list = client.get(
                "/api/v1/admin/projects",
                headers=_auth(tokens[world.owner_a])).json()
            assert [row["title"] for row in projects_list] == ["Alpha one"]
            beta_clients = client.get(
                "/api/v1/admin/clients",
                headers=_auth(tokens[world.owner_b])).json()
            assert [row["name"] for row in beta_clients] == ["Beta client"]
            beta_projects = client.get(
                "/api/v1/admin/projects",
                headers=_auth(tokens[world.owner_b])).json()
            assert [row["title"] for row in beta_projects] == ["Beta one"]
            assert "Beta" not in str(clients_list) + str(projects_list)

        # ------------------------------------------- writes: the role split
        viewer_events_before = len(_audit_rows())
        response = client.post(
            "/api/v1/admin/clients", headers=_auth(tokens[world.viewer_a]),
            json={"name": "Viewer Client", "contact_email": None})
        _assert_error_shape(response, status=403, code="forbidden")
        response = client.post(
            "/api/v1/admin/projects",
            headers=_auth(tokens[world.viewer_a]),
            json={"client_id": str(world.client_a), "title": "Viewer try"})
        _assert_error_shape(response, status=403, code="forbidden")
        with database.SessionLocal() as session:
            assert session.scalars(select(ClientModel).where(
                ClientModel.name == "Viewer Client")).first() is None
        assert len(_audit_rows()) == viewer_events_before, (
            "a refused write left an audit event behind"
        )

        # An analyst may create a client and a project.
        response = client.post(
            "/api/v1/admin/clients", headers=_auth(tokens[world.analyst_a]),
            json={"name": "Gamma client",
                  "contact_email": "contact@gamma.example"})
        assert response.status_code == 201, response.text
        gamma = response.json()
        assert sorted(gamma) == ["contact_email", "created_at", "id", "name"]
        assert gamma["name"] == "Gamma client"
        events = _audit_rows(object_id=gamma["id"])
        assert len(events) == 1
        assert events[0].action == "client.created"
        assert events[0].object_type == "client"
        assert events[0].actor_user_id == world.analyst_a
        assert events[0].organisation_id == world.org_a
        assert events[0].project_id is None

        response = client.post(
            "/api/v1/admin/projects", headers=_auth(tokens[world.analyst_a]),
            json={"client_id": gamma["id"], "title": "Gamma one",
                  "description": "First project"})
        assert response.status_code == 201, response.text
        gamma_project = response.json()
        assert gamma_project["status"] == "draft"
        assert gamma_project["title"] == "Gamma one"
        assert gamma_project["client_id"] == gamma["id"]
        events = _audit_rows(object_id=gamma_project["id"])
        assert len(events) == 1
        assert events[0].action == "project.created"
        assert events[0].actor_user_id == world.analyst_a
        assert events[0].organisation_id == world.org_a
        assert events[0].project_id == uuid.UUID(gamma_project["id"])

        # The owner may create too; the admin may patch.
        response = client.post(
            "/api/v1/admin/clients", headers=_auth(tokens[world.owner_a]),
            json={"name": "Delta client"})
        assert response.status_code == 201, response.text
        response = client.patch(
            f"/api/v1/admin/projects/{gamma_project['id']}",
            headers=_auth(tokens[world.admin_a]),
            json={"title": "Gamma one renamed"})
        assert response.status_code == 200, response.text
        assert response.json()["title"] == "Gamma one renamed"
        events = [row for row in _audit_rows(
            object_id=gamma_project["id"]) if row.action == "project.updated"]
        assert len(events) == 1
        assert events[0].actor_user_id == world.admin_a

        # -------------------------------------- the client-id rule (create)
        # A foreign or missing client id is one indistinguishable 404,
        # and the caller's own text never reaches a log line.
        log_capture.lines.clear()
        foreign_client_title = "Cross client attempt title"
        for client_id in (world.client_b, uuid.uuid4()):
            response = client.post(
                "/api/v1/admin/projects",
                headers=_auth(tokens[world.analyst_a]),
                json={"client_id": str(client_id),
                      "title": foreign_client_title,
                      "description": "Cross client attempt description"})
            _assert_error_shape(response, status=404, code="not_found")
        first_client = client.post(
            "/api/v1/admin/projects", headers=_auth(tokens[world.analyst_a]),
            json={"client_id": str(world.client_b),
                  "title": foreign_client_title}).json()
        second_client = client.post(
            "/api/v1/admin/projects", headers=_auth(tokens[world.analyst_a]),
            json={"client_id": str(uuid.uuid4()),
                  "title": foreign_client_title}).json()
        assert first_client["error"] == second_client["error"]
        assert not any(
            foreign_client_title in line for line in log_capture.lines
        ), "the refused create's title reached a log line"
        assert not any(
            "Cross client attempt description" in line
            for line in log_capture.lines
        ), "the refused create's description reached a log line"

        # ---------------------------------------------------- the 404 rule
        for foreign in (world.project_b1, uuid.uuid4()):
            for method, kwargs in (
                ("get", {}),
                ("patch", {"json": {"title": "Cross attempt"}}),
            ):
                response = getattr(client, method)(
                    f"/api/v1/admin/projects/{foreign}",
                    headers=_auth(tokens[world.owner_a]), **kwargs)
                _assert_error_shape(response, status=404, code="not_found")
        # foreign and missing answer identically: same error object,
        # only the per-request id differs
        first = client.get(
            f"/api/v1/admin/projects/{world.project_b1}",
            headers=_auth(tokens[world.owner_a])).json()
        second = client.get(
            f"/api/v1/admin/projects/{uuid.uuid4()}",
            headers=_auth(tokens[world.owner_a])).json()
        assert first["error"] == second["error"]

        # -------------------------------------------- the client principal
        for method, path, kwargs in (
            ("get", "/api/v1/admin/clients", {}),
            ("post", "/api/v1/admin/clients", {"json": {"name": "Nope"}}),
            ("get", "/api/v1/admin/projects", {}),
            ("post", "/api/v1/admin/projects",
             {"json": {"client_id": str(world.client_a),
                       "title": "Nope"}}),
            ("get", f"/api/v1/admin/projects/{world.project_a1}", {}),
            ("patch", f"/api/v1/admin/projects/{world.project_a1}",
             {"json": {"title": "Nope"}}),
            # a random id answers 403 too, not a 404 that would leak
            # existence to a probing client principal
            ("get", f"/api/v1/admin/projects/{uuid.uuid4()}", {}),
        ):
            response = getattr(client, method)(
                path, headers=_auth(tokens[world.client_user_a1]), **kwargs)
            _assert_error_shape(response, status=403, code="forbidden")

        # ------------------------------------------------------- validation
        gamma_id = str(gamma_project["id"])
        validation_cases = [
            ("/api/v1/admin/clients", {"name": "X" * 121}),
            ("/api/v1/admin/clients", {"name": "ok", "surprise": 1}),
            ("/api/v1/admin/clients",
             {"name": "ok", "contact_email": "not-an-email"}),
            ("/api/v1/admin/clients", {"name": 42}),
            ("/api/v1/admin/clients", {"name": "   "}),
            ("/api/v1/admin/projects",
             {"client_id": 123, "title": "t"}),
            ("/api/v1/admin/projects",
             {"client_id": gamma["id"], "title": "T" * 201}),
            ("/api/v1/admin/projects",
             {"client_id": gamma["id"], "title": "   "}),
            (f"/api/v1/admin/projects/{gamma_id}", {}),
            (f"/api/v1/admin/projects/{gamma_id}", {"nope": 1}),
            (f"/api/v1/admin/projects/{gamma_id}", {"title": None}),
            (f"/api/v1/admin/projects/{gamma_id}", {"status": None}),
        ]
        for path, body in validation_cases:
            method = "patch" if path.rstrip("/").endswith(
                gamma_id) else "post"
            response = getattr(client, method)(
                path, headers=_auth(tokens[world.analyst_a]), json=body)
            _assert_error_shape(
                response, status=422, code="validation_error")
        # An explicit null clears the description — the one nullable
        # field — while an absent one leaves it alone.
        response = client.patch(
            f"/api/v1/admin/projects/{gamma_id}",
            headers=_auth(tokens[world.analyst_a]),
            json={"description": None})
        assert response.status_code == 200, response.text
        assert response.json()["description"] is None
        response = client.patch(
            f"/api/v1/admin/projects/{gamma_id}",
            headers=_auth(tokens[world.analyst_a]),
            json={"title": "T2", "description": None})
        assert response.status_code == 200, response.text
        assert response.json()["title"] == "T2"
        assert response.json()["description"] is None

        # an empty POST body is a 422 as well
        response = client.post(
            "/api/v1/admin/clients", headers=_auth(tokens[world.analyst_a]))
        _assert_error_shape(response, status=422, code="validation_error")
        # a rejected email is echoed only to the caller who sent it
        # (WO-02's scalar rule); the log lines carry no personal data
        # at all — no request body, no email, ever
        response = client.post(
            "/api/v1/admin/clients", headers=_auth(tokens[world.analyst_a]),
            json={"name": "ok", "contact_email": "not-an-email"})
        _assert_error_shape(response, status=422, code="validation_error")
        assert not any(
            "not-an-email" in line for line in log_capture.lines
        ), "a rejected email reached a log line"

        # --------------------------------------- audit is atomic with writes
        from app.api.v1 import admin_clients

        def _broken_audit(*args: object, **kwargs: object) -> None:
            """Fail the write exactly where the audit insert belongs."""
            raise RuntimeError("audit insert unavailable")

        monkeypatch.setattr(admin_clients, "record_event", _broken_audit)
        rows_before = len(_audit_rows())
        response = client.post(
            "/api/v1/admin/clients", headers=_auth(tokens[world.analyst_a]),
            json={"name": "Vanishing client"})
        assert response.status_code == 500, response.text
        assert len(_audit_rows()) == rows_before
        with database.SessionLocal() as session:
            assert session.scalars(select(ClientModel).where(
                ClientModel.name == "Vanishing client")).first() is None
        monkeypatch.undo()

        # --------------------------- dependency and policy agree (source)
        analyst_roles = ("owner", "admin", "analyst")
        for module_name, handler in (
            ("admin_clients.py", "create_client"),
            ("admin_projects.py", "create_project"),
            ("admin_projects.py", "update_project"),
        ):
            declared = _dependency_roles(
                BACKEND / "app" / "api" / "v1" / module_name, handler)
            assert declared == analyst_roles, (
                f"{module_name}:{handler} declares {declared}, the policy"
                f" admits {sorted(_policy_write_roles('clients'))}"
            )
        for table in ("clients", "projects", "project_members"):
            assert _policy_write_roles(table) == frozenset(analyst_roles), (
                f"the {table} INSERT policy changed roles"
            )
        from app.core.rls import member_policies

        assert member_policies.DML_GRANTS["audit_events"] == "SELECT, INSERT"

        # ------------------------------- dependency and policy agree (live)
        if the_bootstrap.IS_POSTGRES:
            from sqlalchemy.exc import DBAPIError

            from app.core.database import open_request_session
            from app.models import Client as ClientRow

            def _probe(subject: uuid.UUID, row_id: uuid.UUID) -> None:
                """Insert one client row through a request session."""
                with open_request_session(subject) as session:
                    session.add(ClientRow(
                        id=row_id, organisation_id=world.org_a,
                        name="Policy probe"))
                    session.flush()

            probe_id = uuid.uuid4()
            with pytest.raises(DBAPIError):
                _probe(world.viewer_a, probe_id)
            with database.SessionLocal() as session:
                assert session.get(ClientRow, probe_id) is None
            probe_id = uuid.uuid4()
            _probe(world.analyst_a, probe_id)
            with database.SessionLocal() as session:
                assert session.get(ClientRow, probe_id) is not None


# --------------------------------------------------------------------------
# AC-3 — the project status state machine
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "target", "expected"),
    [
        pytest.param(
            source, target, _expected(source, target),
            id=f"{source}-{target}")
        for source in STATES for target in STATES
    ],
)
def test_ac_3(source: str, target: str, expected: bool) -> None:
    """AC-3: every cell of the closed transition matrix, and its closure.

    The matrix is pinned in this file: all 64 ``(from, to)`` pairs run
    through the one function, so removing an edge or adding a state
    turns cells of this test red. The module's own table must agree
    with the pin, its keys must be exactly the eight states, the
    eight values must be the model's own ``CHECK`` values, and nothing
    may leave ``archived``.

    Args:
        source: The status the project is in.
        target: The status the move names.
        expected: The pinned verdict for this edge.
    """
    from app.projects.statuses import STATES as MODULE_STATES
    from app.projects.statuses import (
        allowed_transitions,
        transition_allowed,
    )

    # The pinned matrix cell.
    assert transition_allowed(source, target) is expected
    # The module's own table agrees with the pin, cell for cell.
    table = allowed_transitions()
    assert (target in table[source]) is expected

    # The closed set: no ninth state, the table's keys are exactly the
    # states, and the values only name states.
    assert frozenset(MODULE_STATES) == frozenset(STATES)
    assert set(table) == set(STATES)
    for targets in table.values():
        assert targets <= frozenset(STATES)
    # Nothing leaves archived, and it is reachable from everywhere else.
    assert table["archived"] == frozenset()
    for state in STATES:
        if state != "archived":
            assert "archived" in table[state]
    # The review way-back edge exists, and only the forward edge and it
    # ever name in_progress as a target.
    assert "in_progress" in table["in_review"]
    in_progress_sources = {
        state for state in STATES if "in_progress" in table[state]}
    assert in_progress_sources == {"invited", "in_review"}

    # The eight values are the model's own CHECK values.
    from sqlalchemy import CheckConstraint

    from app.models import Project

    constraint = next(
        item for item in Project.__table__.constraints
        if isinstance(item, CheckConstraint)
        and item.name is not None and item.name.endswith("status_values"))
    check_values = frozenset(
        re.findall(r"'([a-z_]+)'", str(constraint.sqltext)))
    assert check_values == frozenset(STATES), check_values


def test_ac_3_route(tmp_path: Path) -> None:
    """AC-3, the route half: legal moves write once, illegal write nothing.

    ``PATCH`` may set the status only through the table: an illegal
    edge answers 409 having written nothing — not the status, not
    ``updated_at``, not an audit event — and a legal edge writes
    exactly one event carrying the move's from and to states.
    """
    from app.projects.statuses import transition_allowed  # noqa: F401  # red-first

    client = _client()
    with _database_world(tmp_path) as world:
        analyst = _mint(world.analyst_a)

        from app.core import database
        from app.models import Project as ProjectRow

        with _project_in_status(world) as project_id:

            def _row() -> tuple[str, Any]:
                with database.SessionLocal() as session:
                    fresh = session.get(ProjectRow, project_id)
                    assert fresh is not None
                    return fresh.status, fresh.updated_at

            # Illegal: draft -> approved.
            status_before, updated_before = _row()
            events_before = len(_audit_rows(object_id=str(project_id)))
            response = client.patch(
                f"/api/v1/admin/projects/{project_id}",
                headers=_auth(analyst), json={"status": "approved"})
            _assert_error_shape(response, status=409, code="conflict")
            status_after, updated_after = _row()
            assert status_after == status_before == "draft"
            assert updated_after == updated_before, (
                "an illegal transition touched updated_at"
            )
            assert len(_audit_rows(object_id=str(project_id))) == events_before

            # A status equal to the current one is not a move: the
            # patch succeeds, saves nothing, writes no event.
            events_before = len(_audit_rows(object_id=str(project_id)))
            response = client.patch(
                f"/api/v1/admin/projects/{project_id}",
                headers=_auth(analyst), json={"status": "draft"})
            assert response.status_code == 200, response.text
            assert response.json()["status"] == "draft"
            assert len(_audit_rows(object_id=str(project_id))) == events_before
            # …and it never refuses a patch that also saves fields: a
            # client re-sending the whole editable form must be able
            # to save the title while the status stays where it is.
            response = client.patch(
                f"/api/v1/admin/projects/{project_id}",
                headers=_auth(analyst),
                json={"title": "Renamed in place", "status": "draft"})
            assert response.status_code == 200, response.text
            assert response.json()["title"] == "Renamed in place"
            events = _audit_rows(
                object_id=str(project_id), action="project.updated")
            latest = events[-1]
            assert latest.details["fields"] == "title", latest.details
            assert "status_from" not in latest.details

            # Legal: draft -> invited, then archived from any state.
            moves_before = len([
                row for row in _audit_rows(
                    object_id=str(project_id), action="project.updated")
                if "status_to" in row.details])
            response = client.patch(
                f"/api/v1/admin/projects/{project_id}",
                headers=_auth(analyst), json={"status": "invited"})
            assert response.status_code == 200, response.text
            assert response.json()["status"] == "invited"
            moves = [row for row in _audit_rows(
                object_id=str(project_id), action="project.updated")
                if "status_to" in row.details]
            assert len(moves) == moves_before + 1
            assert moves[-1].details.get("status_from") == "draft"
            assert moves[-1].details.get("status_to") == "invited"
            response = client.patch(
                f"/api/v1/admin/projects/{project_id}",
                headers=_auth(analyst), json={"status": "archived"})
            assert response.status_code == 200, response.text
            assert response.json()["status"] == "archived"

            # Nothing leaves archived: every other state is a 409.
            for unreachable in ("draft", "invited", "in_progress",
                                "discovery_complete", "in_review",
                                "approved", "handed_over"):
                response = client.patch(
                    f"/api/v1/admin/projects/{project_id}",
                    headers=_auth(analyst), json={"status": unreachable})
                _assert_error_shape(response, status=409, code="conflict")
            assert _row()[0] == "archived"


def test_ac_3_patch_race_postgres(tmp_path: Path) -> None:
    """AC-3, the race: two concurrent patches, one legal history.

    Postgres only (the SQLite leg skips: the row lock is the proof
    here, and the Postgres leg runs every test). Two writers read the
    same ``in_review`` project and race the two legal moves away from
    it; the row lock serialises them, the second writer re-checks
    against the committed status, and exactly one move is made — the
    row and its audit history agree.
    """
    if not the_bootstrap.IS_POSTGRES:
        pytest.skip("the row lock is proven on the Postgres leg")
    first_client, second_client = _client(), _client()
    with _database_world(tmp_path) as world:
        analyst = _mint(world.analyst_a)
        with _project_in_status(world, "in_review") as project_id:
            barrier = threading.Barrier(2)
            outcomes: dict[str, int] = {}

            def _patch(name: str, status: str, client: TestClient) -> None:
                """One patch, released by the barrier."""
                barrier.wait(timeout=30)
                response = client.patch(
                    f"/api/v1/admin/projects/{project_id}",
                    headers=_auth(analyst), json={"status": status})
                outcomes[name] = response.status_code

            threads = [
                threading.Thread(
                    target=_patch, args=("back", "in_progress", first_client)),
                threading.Thread(
                    target=_patch, args=("forward", "approved", second_client)),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60)
            assert not any(thread.is_alive() for thread in threads), (
                "a patch thread did not finish")
            assert sorted(outcomes.values()) == [200, 409], outcomes

            from app.core import database
            from app.models import Project as ProjectRow

            with database.SessionLocal() as session:
                final = session.get(ProjectRow, project_id)
                assert final is not None
            moves = [
                row.details for row in _audit_rows(
                    object_id=str(project_id), action="project.updated")
                if "status_to" in row.details
            ]
            assert len(moves) == 1, moves
            assert final.status == moves[0]["status_to"], (
                "the row and its history disagree after the race")
            from app.projects.statuses import transition_allowed

            assert transition_allowed("in_review", final.status)


@contextmanager
def _project_in_status(
    world: _World, status: str = "draft",
) -> Iterator[uuid.UUID]:
    """Yield one fresh project inside organisation A, in *status*."""
    from sqlalchemy import delete

    from app.core import database
    from app.models import AuditEvent
    from app.models import Project as ProjectRow

    project_id = uuid.uuid4()
    with database.SessionLocal() as session:
        session.add(ProjectRow(
            id=project_id, organisation_id=world.org_a,
            client_id=world.client_a, title="Status machine probe",
            status=status))
        session.commit()
    try:
        yield project_id
    finally:
        with database.SessionLocal() as session:
            session.execute(delete(AuditEvent).where(
                AuditEvent.object_id == str(project_id)))
            session.execute(delete(ProjectRow).where(
                ProjectRow.id == project_id))
            session.commit()
