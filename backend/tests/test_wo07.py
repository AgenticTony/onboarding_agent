"""Contract tests for WO-07: invitation acceptance, limits, consent.

``test_ac_1`` … ``test_ac_6`` mirror the acceptance criteria of
``BUILD-ORDER.md`` §WO-07 one for one, at the exact node ids the
contract names. The application imports sit inside the test functions
on purpose: each criterion names its own missing thing, and the red
run must show each test failing for its own reason, not the suite
dying at collection.

What each criterion proves here:

* AC-1 — the preview: an anonymous POST with the token alone returns
  the project title, the organisation name, a masked email and one of
  the four statuses — and no other field. An unknown token is a 404
  with the generic body; a token over the length cap is a 422 before
  anything; a token within the cap but of the wrong shape is the same
  generic 404 without a query. A preview past the limit is a 429 whose
  body cannot tell a known token from an unknown one.
* AC-2 — the acceptance: a verified session whose confirmed address is
  the invitation's returns the project id, opens exactly one active
  membership, and stamps ``accepted_at``/``accepted_by_user_id`` with
  exactly one ``invitation.accepted`` event. No session is a 401 with
  ``WWW-Authenticate`` that consumes no allowance. The confirmed
  address is cached per user: two calls make one Admin API call, a
  refusal is never cached, an expired entry is fetched again, and the
  setting's five-minute ceiling is enforced by validation.
* AC-3 — one refusal, one body: wrong email, unconfirmed email,
  unknown token, expired, revoked, accepted by someone else, wrong
  shape, an account active in another organisation, and a suspended
  membership row for this very project all answer the same 403 —
  status, body and headers byte for byte, the per-request id apart —
  and write nothing at all. The accepting user's repeat call returns
  200 with the same project id and writes nothing new. Case and space
  folding: one mailbox is one mailbox. An outage of the Admin API is a
  503 that writes nothing and logs no address.
* AC-4 — the opened door: after acceptance the client's own project
  routes answer 200, the project list is exactly the one project, a
  sibling project of the same organisation answers 404, and every
  admin route answers 403.
* AC-5 — the sliding window: per address and per token, in the
  database, identically on both dialects. The limit plus one answers
  429 with the exact ``Retry-After`` seconds to the next allowed
  attempt, and no token is looked up before the limiter has spoken.
  Sliding means sliding: a burst refused at the window's edge stays
  refused one second before the edge frees it, and two bursts a fixed
  window would both admit are refused here. Twenty threads against a
  limit of five pass exactly five. Unknown tokens are counted. The
  per-token key is the digest, never the raw text. Rows a key no
  longer touches are pruned. Forwarded headers decide nothing unless
  a trusted proxy or the bridge secret proves the request came through
  them.
* AC-6 — the consent: a project member records consent to the current
  privacy notice — one row per user, project and version, the user id
  from the principal and never the body, another version a 422, an
  organisation member a 403, a foreign project a 404 — and the notice
  text exists under ``legal/`` for the version the code pins. On
  Postgres: the policies themselves hold the same lines, a project
  member reads their own consents and no invitations, and no client
  role holds any privilege on the limiter's table.
"""

from __future__ import annotations

import dataclasses
import json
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
from starlette.requests import Request as StarletteRequest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"

# The fixture Supabase project. The URL is never contacted: the JWKS
# fetcher is an in-memory stub and the Admin API confirmation seam is a
# stub too.
SUPABASE_URL = "https://portal-wo07-test.supabase.co"
ISSUER = f"{SUPABASE_URL}/auth/v1"
AUDIENCE = "authenticated"
_NOW = int(time.time())

# The URL-safe encoding of 32 random bytes: 43 characters, no padding.
TOKEN_LENGTH = 43
TOKEN_ALPHABET = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")

# A token of exactly the right length whose bytes match no invitation.
_UNKNOWN_TOKEN = "Z" * TOKEN_LENGTH

# The address the world's invitations name: a real shape under the
# validator, never contacted.
INVITEE_EMAIL = "first.client@example.com"


# --------------------------------------------------------------------------
# Key pair and token minting, all in memory (the WO-05/WO-06 pattern)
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


_EC_KEY = _ec_key("wo07-ec-1")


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


def _same_refusal(first: object, second: object) -> None:
    """Assert two refusal responses are the same response, byte for byte.

    The per-request id is the one thing that differs by design (WO-02:
    the server generates a fresh id for every request); everything the
    application controls — status, error object and headers — must be
    indistinguishable, or the refusal would name its reason.

    Args:
        first: One refusal response.
        second: Another refusal response.
    """
    assert first.status_code == second.status_code
    assert first.json()["error"] == second.json()["error"]
    headers_first = {
        key.lower(): value for key, value in first.headers.items()
        if key.lower() != "x-request-id"}
    headers_second = {
        key.lower(): value for key, value in second.headers.items()
        if key.lower() != "x-request-id"}
    assert headers_first == headers_second, (headers_first, headers_second)
    redacted_first = first.content.replace(
        first.headers["X-Request-Id"].encode(), b"")
    redacted_second = second.content.replace(
        second.headers["X-Request-Id"].encode(), b"")
    assert redacted_first == redacted_second


# --------------------------------------------------------------------------
# The database world: two organisations, a sibling project, members
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _World:
    """Every id the two-organisation world seeds."""

    org_a: uuid.UUID
    org_b: uuid.UUID
    owner_a: uuid.UUID
    analyst_a: uuid.UUID
    owner_b: uuid.UUID
    client_a: uuid.UUID
    client_b: uuid.UUID
    project_a1: uuid.UUID
    project_a2: uuid.UUID
    project_b1: uuid.UUID
    existing_client: uuid.UUID


def _seed_world() -> _World:
    """Seed the two-organisation world through the service factory."""
    from app.core import database
    from app.models import (
        Client,
        Organisation,
        OrgMember,
        Project,
        ProjectMember,
    )

    world = _World(
        org_a=uuid.uuid4(), org_b=uuid.uuid4(),
        owner_a=uuid.uuid4(), analyst_a=uuid.uuid4(),
        owner_b=uuid.uuid4(),
        client_a=uuid.uuid4(), client_b=uuid.uuid4(),
        project_a1=uuid.uuid4(), project_a2=uuid.uuid4(),
        project_b1=uuid.uuid4(), existing_client=uuid.uuid4(),
    )
    with database.SessionLocal() as session:
        session.add(Organisation(
            id=world.org_a, name="Alpha",
            slug=f"alpha-{uuid.uuid4().hex}"))
        session.add(Organisation(
            id=world.org_b, name="Beta",
            slug=f"beta-{uuid.uuid4().hex}"))
        session.flush()
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=world.org_a,
            user_id=world.owner_a, role="owner"))
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=world.org_a,
            user_id=world.analyst_a, role="analyst"))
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
            project_id=world.project_a1, user_id=world.existing_client))
        session.commit()
    return world


def _purge_world(world: _World) -> None:
    """Delete everything the world seeded, and prove nothing remains."""
    from sqlalchemy import delete

    from app.core import database
    from app.models import (
        AuditEvent,
        Client,
        Invitation,
        Organisation,
        OrgMember,
        Project,
        ProjectMember,
    )

    models_with_org = [
        AuditEvent, _maybe_model("Consent"), Invitation, ProjectMember,
        Project, Client, OrgMember,
    ]
    from audit_scratch import purge_audit_events

    purge_audit_events(delete(AuditEvent).where(
        AuditEvent.organisation_id.in_((world.org_a, world.org_b))))
    models_with_org = [
        model for model in models_with_org if model is not AuditEvent]
    with database.SessionLocal() as session:
        for model in models_with_org:
            if model is None:
                continue
            session.execute(delete(model).where(
                model.organisation_id.in_((world.org_a, world.org_b))))
        session.execute(delete(Organisation).where(
            Organisation.id.in_((world.org_a, world.org_b))))
        bucket = _maybe_model("RateLimitBucket")
        if bucket is not None:
            session.execute(delete(bucket))
        session.commit()
        for model in [*models_with_org, Organisation]:
            if model is None or model is Organisation:
                continue
            remaining = session.execute(
                select(func.count()).select_from(model).where(
                    model.organisation_id.in_(
                        (world.org_a, world.org_b)))
            ).scalar_one()
            assert remaining == 0, (
                f"{model.__tablename__} still holds {remaining} row(s)"
                " after cleanup")
        if bucket is not None:
            remaining = session.execute(
                select(func.count()).select_from(bucket)
            ).scalar_one()
            assert remaining == 0, "limiter rows survived the cleanup"


def _maybe_model(name: str) -> object | None:
    """Return one model class that may not exist yet, or ``None``.

    Args:
        name: The model class's name in ``app.models``.

    Returns:
        The class while it exists, ``None`` while this order is red.
    """
    try:
        module = __import__("app.models", fromlist=[name])
    except ImportError:
        return None
    return getattr(module, name, None)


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


@contextmanager
def _database_world(tmp_path: Path) -> Iterator[_World]:
    """Prepare the database, seed the world, and leave nothing behind."""
    from app.core import database

    url = (
        the_bootstrap.TEST_DATABASE_URL
        if the_bootstrap.IS_POSTGRES
        else f"sqlite:///{tmp_path / 'wo07_world.db'}"
    )
    _migrate(url)
    world = _seed_world()
    try:
        yield world
    finally:
        _purge_world(world)
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)


def _clear_limiter() -> None:
    """Empty the limiter's table between phases of one test."""
    from sqlalchemy import delete

    from app.core import database

    bucket = _maybe_model("RateLimitBucket")
    if bucket is None:
        return
    with database.SessionLocal() as session:
        session.execute(delete(bucket))
        session.commit()


# --------------------------------------------------------------------------
# Settings overlays: the invitation base, the limits, the trust rules
# --------------------------------------------------------------------------

_INVITATION_BASE = "https://portal.example.com"

#: Generous limits so no ordinary test ever meets the limiter.
_DEFAULT_LIMITS = {
    "PORTAL_RATE_LIMIT_ADDRESS_MAX": "1000",
    "PORTAL_RATE_LIMIT_ADDRESS_WINDOW_SECONDS": "600",
    "PORTAL_RATE_LIMIT_TOKEN_MAX": "1000",
    "PORTAL_RATE_LIMIT_TOKEN_WINDOW_SECONDS": "600",
}


@contextmanager
def _app_settings(
    *, base: str | None = _INVITATION_BASE,
    **overrides: str,
) -> Iterator[None]:
    """Pin this order's settings, then restore the environment.

    Args:
        base: The invitation URL base, or ``None`` to run without one.
        **overrides: Any other ``PORTAL_*`` variables to set for the
            block; a ``None`` value removes the variable.
    """
    import os

    from app.core.config import get_settings

    values = dict(_DEFAULT_LIMITS)
    values.update(overrides)
    if base is not None:
        values["PORTAL_INVITATION_URL_BASE"] = base
    saved: dict[str, str | None] = {}
    try:
        for name, value in values.items():
            saved[name] = os.environ.get(name)
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        get_settings.cache_clear()
        yield
    finally:
        for name, was in saved.items():
            if was is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = was
        get_settings.cache_clear()


@contextmanager
def _frozen_clock(
    start: float = 1_700_000_000.0,
) -> Iterator[Callable[[], float]]:
    """Freeze the limiter's clock, advancing it only on demand.

    The start is well in the past, so the rows a frozen phase writes
    are already outside every later real-time window.

    Args:
        start: The epoch second the frozen clock starts at.

    Yields:
        A callable returning the frozen time; assigning to its
        ``now`` attribute moves the clock.
    """

    class _Clock:
        """One mutable instant."""

        now: float = start

        def __call__(self) -> float:
            """Return the frozen instant."""
            return self.now

    from app.core import ratelimit  # red-first: this order's own module

    clock = _Clock()
    patch = pytest.MonkeyPatch()
    patch.setattr(ratelimit, "epoch_now", clock)
    try:
        yield clock
    finally:
        patch.undo()


class _StubConfirmations:
    """The confirmation seam as a test double: no socket is ever opened.

    Serves one address per user, counting every call; ``None`` for a
    user is the unconfirmed case.
    """

    def __init__(self, emails: dict[uuid.UUID, str | None]) -> None:
        """Serve *emails* per user id, recording every call."""
        self.emails = emails
        self.calls: list[uuid.UUID] = []

    def __call__(
        self, user_id: uuid.UUID, settings: object = None,
    ) -> str | None:
        """Return the user's confirmed address, or ``None``."""
        self.calls.append(user_id)
        return self.emails.get(user_id)

    @property
    def call_count(self) -> int:
        """How many times the seam was reached."""
        return len(self.calls)


class _RaisingConfirmations:
    """A seam double whose outage is the case under test."""

    def __init__(self, error: Exception) -> None:
        """Raise *error* on every call."""
        self.error = error

    def __call__(
        self, user_id: uuid.UUID, settings: object = None,
    ) -> str | None:
        """Refuse the way an unreachable Admin API would."""
        raise self.error


@contextmanager
def _stub_confirmations(
    emails: dict[uuid.UUID, str | None],
) -> Iterator[_StubConfirmations]:
    """Point the acceptance route at a stub for one block.

    Args:
        emails: The confirmed addresses served per user id.

    Yields:
        The stub, for asserting on its calls.
    """
    from app.api.v1 import invitations  # red-first: this order's own routes
    from app.invitations import confirmations  # red-first: this order's own

    stub = _StubConfirmations(emails)
    patch = pytest.MonkeyPatch()
    patch.setattr(invitations, "get_confirmed_email", stub)
    confirmations.reset_confirmation_cache()
    try:
        yield stub
    finally:
        patch.undo()
        confirmations.reset_confirmation_cache()


def _token_from_url(url: str) -> str:
    """Return the token one invitation URL carries.

    Args:
        url: The creation response's ``invitation_url``.

    Returns:
        The URL-safe token after the configured path.

    Raises:
        AssertionError: When the URL is not the base plus the path plus
            a well-formed 32-byte token. The message never carries the
            token or the URL.
    """
    prefix = _INVITATION_BASE + "/invite/"
    assert url.startswith(prefix), (
        "the invitation URL does not carry the configured base and path")
    token = url[len(prefix):]
    assert len(token) == TOKEN_LENGTH, (
        f"the token is {len(token)} characters, not the"
        f" {TOKEN_LENGTH} that encode 32 random bytes")
    assert set(token) <= TOKEN_ALPHABET, (
        "the token carries a character outside the URL-safe alphabet")
    return token


def _token_material(token: str) -> frozenset[str]:
    """Return every encoding of the raw token that must appear nowhere.

    Args:
        token: The URL-safe token from the creation response.

    Returns:
        The forbidden strings.
    """
    import base64

    raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    return frozenset({
        token,
        base64.b64encode(raw).decode("ascii"),
        raw.hex(),
        str(raw),
    })


def _create_invitation(
    project_id: uuid.UUID, email: str, *, analyst_token: str,
    client: TestClient,
) -> str:
    """Create one invitation and return its raw token.

    Args:
        project_id: The project to invite into.
        email: The address to bind the invitation to.
        analyst_token: A minted token for organisation A's analyst.
        client: The API client.

    Returns:
        The raw token, from the one response that ever carries it.
    """
    response = client.post(
        f"/api/v1/admin/projects/{project_id}/invitations",
        headers=_auth(analyst_token), json={"email": email})
    assert response.status_code == 201, response.text
    return _token_from_url(response.json()["invitation_url"])


def _invitation_id_by_email(
    client: TestClient, project_id: uuid.UUID, email: str,
    *, analyst_token: str,
) -> str:
    """Return one invitation's id, found by its address."""
    listed = client.get(
        f"/api/v1/admin/projects/{project_id}/invitations",
        headers=_auth(analyst_token)).json()
    return next(
        row["id"] for row in listed if row["email"] == email)


def _accept_counts(world: _World) -> dict[str, int]:
    """Count the acceptance's writes: memberships, stamps, events.

    Args:
        world: The seeded world, fixing the two organisations.

    Returns:
        The counts the refusals must leave untouched.
    """
    from app.core import database
    from app.models import AuditEvent, Invitation, ProjectMember

    with database.SessionLocal() as session:
        stamped = session.execute(
            select(func.count()).select_from(Invitation).where(
                Invitation.accepted_at.is_not(None),
                Invitation.organisation_id.in_(
                    (world.org_a, world.org_b)))
        ).scalar_one()
        events = session.execute(
            select(func.count()).select_from(AuditEvent).where(
                AuditEvent.action == "invitation.accepted",
                AuditEvent.organisation_id.in_(
                    (world.org_a, world.org_b)))
        ).scalar_one()
        members = session.execute(
            select(func.count()).select_from(ProjectMember).where(
                ProjectMember.organisation_id.in_(
                    (world.org_a, world.org_b)))
        ).scalar_one()
    return {"stamps": stamped, "events": events, "members": members}


def _audit_rows(**filters: object) -> list[Any]:
    """Return every audit row matching *filters*, through the service path."""
    from app.core import database
    from app.models import AuditEvent

    with database.SessionLocal() as session:
        return list(session.scalars(
            select(AuditEvent).filter_by(**filters)
        ).all())


# --------------------------------------------------------------------------
# AC-1 — the preview
# --------------------------------------------------------------------------


def test_ac_1(tmp_path: Path) -> None:
    """AC-1: the preview answers the four fields and nothing else.

    An anonymous caller posts the token alone and receives the project
    title, the organisation name, a masked email and the status — valid,
    expired, revoked or used — and no other field, with no session of
    any kind. An unknown token is a 404 whose body is the generic one;
    a token over the cap is a 422 before anything else; a token within
    the cap but of the wrong shape is the same generic 404. Past the
    token limit the preview answers 429 with ``Retry-After``, and the
    429 body cannot tell a known token from an unknown one.
    """
    from app.api.v1 import invitations  # noqa: F401  # red-first: this order's own routes

    client = _client()
    with _database_world(tmp_path) as world, _app_settings():
        analyst = _mint(world.analyst_a)
        token = _create_invitation(
            world.project_a1, INVITEE_EMAIL, analyst_token=analyst,
            client=client)

        # ------------------------------------------- the four fields
        response = client.post(
            "/api/v1/invitations/preview", json={"token": token})
        assert response.status_code == 200, response.text
        preview = response.json()
        assert sorted(preview) == [
            "masked_email", "organisation_name", "project_title",
            "status"], preview
        assert preview["project_title"] == "Alpha one"
        assert preview["organisation_name"] == "Alpha"
        assert preview["status"] == "valid"
        # the masked shape: the local part's first character, three
        # stars, the domain unchanged — recognisable to the mailbox
        # holder, useless to anyone else
        assert preview["masked_email"] == "f***@example.com", preview

        # ------------------------------------------- the statuses
        import datetime

        from sqlalchemy import update

        from app.core import database
        from app.models import Invitation
        from app.models.base import utcnow

        invitation_id = _invitation_id_by_email(
            client, world.project_a1, INVITEE_EMAIL,
            analyst_token=analyst)
        with database.SessionLocal() as session:
            session.execute(update(Invitation).where(
                Invitation.id == uuid.UUID(invitation_id)
            ).values(expires_at=utcnow() - datetime.timedelta(days=1)))
            session.commit()
        response = client.post(
            "/api/v1/invitations/preview", json={"token": token})
        assert response.json()["status"] == "expired", response.text

        response = client.post(
            f"/api/v1/admin/projects/{world.project_a1}/invitations"
            f"/{invitation_id}/revoke",
            headers=_auth(analyst))
        assert response.status_code == 200, response.text
        response = client.post(
            "/api/v1/invitations/preview", json={"token": token})
        assert response.json()["status"] == "revoked", response.text

        # a fresh invitation, accepted directly: the status is used
        used_token = _create_invitation(
            world.project_a1, "used.address@example.com",
            analyst_token=analyst, client=client)
        used_id = _invitation_id_by_email(
            client, world.project_a1, "used.address@example.com",
            analyst_token=analyst)
        with database.SessionLocal() as session:
            session.execute(update(Invitation).where(
                Invitation.id == uuid.UUID(used_id)
            ).values(accepted_at=utcnow(),
                     accepted_by_user_id=uuid.uuid4()))
            session.commit()
        response = client.post(
            "/api/v1/invitations/preview", json={"token": used_token})
        assert response.json()["status"] == "used", response.text

        # ---------------------------------------- the unknown token
        unknown = client.post(
            "/api/v1/invitations/preview",
            json={"token": _UNKNOWN_TOKEN})
        _assert_error_shape(unknown, status=404, code="not_found")

        # a wrong-shape token within the cap: the same generic 404
        wrong_shape = client.post(
            "/api/v1/invitations/preview", json={"token": "x" * 42})
        _assert_error_shape(
            wrong_shape, status=404, code="not_found")
        _same_refusal(unknown, wrong_shape)

        # the digest function is total: a stable hexdigest over any
        # str, and the same digest as before for ASCII
        import hashlib

        from app.invitations.tokens import hash_invitation_token

        assert hash_invitation_token("é" * 11) == hashlib.sha256(
            ("é" * 11).encode("utf-8")).hexdigest()
        assert hash_invitation_token(token) == hashlib.sha256(
            token.encode("ascii")).hexdigest()

        # an empty token is the same refusal, not a query
        empty = client.post(
            "/api/v1/invitations/preview", json={"token": ""})
        _assert_error_shape(empty, status=404, code="not_found")
        _same_refusal(unknown, empty)

        # over the cap: a 422 before anything else
        oversized = client.post(
            "/api/v1/invitations/preview",
            json={"token": "y" * 301})
        _assert_error_shape(
            oversized, status=422, code="validation_error")
        # non-ASCII: a 422 before the limiter too, never a 500 from
        # the hashing and never a bypassed budget — the limiter's
        # table stays empty
        _clear_limiter()
        for non_ascii in ("é" * 11, "🚀" * 5, "a\tb"):
            response = client.post(
                "/api/v1/invitations/preview",
                json={"token": non_ascii})
            _assert_error_shape(
                response, status=422, code="validation_error")
        from app.core import database

        bucket = _maybe_model("RateLimitBucket")
        assert bucket is not None
        with database.SessionLocal() as session:
            limiter_rows = session.execute(
                select(func.count()).select_from(bucket)
            ).scalar_one()
        assert limiter_rows == 0, (
            "a refused non-ASCII token consumed a budget")
        for body_case in ({"token": 123}, {"token": None},
                          {"token": "t", "surprise": 1}, {}):
            response = client.post(
                "/api/v1/invitations/preview", json=body_case)
            _assert_error_shape(
                response, status=422, code="validation_error")

        # ------------------------------------------- the limiter
        # tight budgets: the limit plus one answers 429, the body
        # cannot tell a known token from an unknown one, and no
        # token is looked up before the limiter has spoken — the
        # address budget is what holds the unknown token too
        _clear_limiter()
        with _app_settings(
                PORTAL_RATE_LIMIT_TOKEN_MAX="2",
                PORTAL_RATE_LIMIT_TOKEN_WINDOW_SECONDS="60",
                PORTAL_RATE_LIMIT_ADDRESS_MAX="2",
                PORTAL_RATE_LIMIT_ADDRESS_WINDOW_SECONDS="60"):
            fresh = _create_invitation(
                world.project_a2, "limited@example.com",
                analyst_token=analyst, client=client)
            first = client.post(
                "/api/v1/invitations/preview", json={"token": fresh})
            second = client.post(
                "/api/v1/invitations/preview", json={"token": fresh})
            assert first.status_code == 200, first.text
            assert second.status_code == 200, second.text
            third = client.post(
                "/api/v1/invitations/preview", json={"token": fresh})
            _assert_error_shape(
                third, status=429, code="too_many_requests")
            assert "Retry-After" in third.headers, third.headers
            retry_after = int(third.headers["Retry-After"])
            assert 1 <= retry_after <= 60, retry_after
            # the over-limit unknown token answers the same 429 —
            # the limiter spoke before any lookup
            fourth = client.post(
                "/api/v1/invitations/preview",
                json={"token": _UNKNOWN_TOKEN})
            assert fourth.status_code == 429, (
                "an over-limit unknown token was looked up or"
                " answered differently")
            _same_refusal(third, fourth)


# --------------------------------------------------------------------------
# AC-2 — the acceptance, and the confirmed-address cache
# --------------------------------------------------------------------------


def test_ac_2(tmp_path: Path, log_capture: object) -> None:
    """AC-2: the acceptance opens the door, through the confirmed address.

    A verified session whose Supabase-confirmed address is the
    invitation's returns 200 with the project id, writes exactly one
    active membership, stamps the invitation and records exactly one
    ``invitation.accepted`` event. No session is a 401 with
    ``WWW-Authenticate: Bearer`` that consumes no allowance, a bad
    session is too, and a verifier that cannot run answers 503. The
    confirmed address is cached per user — two calls reach the Admin
    API once, a refusal is never cached, and an expired entry is
    fetched again — and the setting's ceiling of five minutes is
    enforced by validation, not by comment. After the acceptance, the
    raw token appears in no column of any table and no log line.
    """
    from app.api.v1 import invitations  # noqa: F401  # red-first: this order's own routes
    from app.invitations import confirmations  # red-first

    client = _client()
    with _database_world(tmp_path) as world, _app_settings():
        analyst = _mint(world.analyst_a)
        invitee = uuid.uuid4()
        token = _create_invitation(
            world.project_a1, INVITEE_EMAIL,
            analyst_token=analyst, client=client)
        invitee_session = _mint(invitee)
        log_capture.lines.clear()

        with _stub_confirmations({invitee: INVITEE_EMAIL}) as stub:

            # ---------------------------------- no session: a clean 401
            for headers in (
                {}, {"Authorization": "Bearer not-a-jwt"},
            ):
                response = client.post(
                    "/api/v1/invitations/accept",
                    json={"token": token}, headers=headers)
                _assert_error_shape(
                    response, status=401, code="unauthorized")
                assert response.headers.get(
                    "WWW-Authenticate") == "Bearer", response.headers
            # the 401s consumed no allowance and reached nothing
            assert stub.call_count == 0, (
                "a request without a session reached the Admin API")

            # a verifier that cannot run: the 503 WO-05 pins, on this
            # order's own route, before anything else
            from app.core.security import JwksUnavailableError

            class _DeadJwks:
                """A fetcher whose outage is the case under test."""

                def __call__(
                    self, url: str, timeout: float,
                ) -> dict[str, Any]:
                    """Refuse the way an unreachable JWKS would."""
                    raise JwksUnavailableError("jwks unreachable")

            from app.auth import dependencies as auth_dependencies
            from app.core.security import JWTVerifier

            outage_client = _client()
            outage_verifier = JWTVerifier(SUPABASE_URL, fetch=_DeadJwks())
            outage_client.app.dependency_overrides[
                auth_dependencies.get_jwt_verifier] = (
                lambda: outage_verifier)
            response = outage_client.post(
                "/api/v1/invitations/accept",
                json={"token": token},
                headers=_auth(invitee_session))
            _assert_error_shape(
                response, status=503, code="service_unavailable")
            assert stub.call_count == 0

            # ---------------------------------------- the happy path
            before = _accept_counts(world)
            response = client.post(
                "/api/v1/invitations/accept",
                json={"token": token}, headers=_auth(invitee_session))
            assert response.status_code == 200, response.text
            assert response.json() == {
                "project_id": str(world.project_a1)}, response.json()
            after = _accept_counts(world)
            assert after["members"] == before["members"] + 1
            assert after["stamps"] == before["stamps"] + 1
            assert after["events"] == before["events"] + 1

            from app.core import database
            from app.models import Invitation, ProjectMember

            with database.SessionLocal() as session:
                membership = session.scalars(
                    select(ProjectMember).where(
                        ProjectMember.project_id == world.project_a1,
                        ProjectMember.user_id == invitee)
                ).one()
                assert membership.role == "client"
                assert membership.status == "active"
                stamped = session.scalars(
                    select(Invitation).where(
                        Invitation.accepted_at.is_not(None))
                ).one()
                assert stamped.accepted_by_user_id == invitee
            events = _audit_rows(action="invitation.accepted")
            assert len(events) == 1
            assert events[0].object_type == "invitation"
            assert events[0].actor_user_id == invitee
            assert events[0].organisation_id == world.org_a
            assert events[0].project_id == world.project_a1

            # the raw token appears nowhere the acceptance wrote it:
            # no column of any table, no log line (the rate limiter's
            # keys are checked in their own criterion)
            from app.models import Base

            material = _token_material(token)
            with database.SessionLocal() as session:
                for table in Base.metadata.sorted_tables:
                    for column in table.columns:
                        for (value,) in session.execute(select(column)):
                            rendered = "" if value is None else str(value)
                            for needle in material:
                                assert needle not in rendered, (
                                    f"token material reached"
                                    f" {table.name}.{column.name}")
            for line in log_capture.lines:
                for needle in material:
                    assert needle not in line, (
                        "token material reached a log line")

            # ------------------------------ the cache: one Admin call
            assert stub.call_count == 1, (
                "the acceptance reached the Admin API more than"
                " once")
            # the repeat acceptance of the same invitation is the
            # idempotent case: same project id, and again no new
            # Admin API call — the confirmed address is cached
            response = client.post(
                "/api/v1/invitations/accept",
                json={"token": token}, headers=_auth(invitee_session))
            assert response.status_code == 200, response.text
            assert response.json() == {
                "project_id": str(world.project_a1)}
            assert stub.call_count == 1, (
                "the cached confirmation was not reused")

            # the refusal is not cached: an unconfirmed user is
            # refused and, once confirmed, accepted on the next call
            other = uuid.uuid4()
            other_session = _mint(other)
            other_token = _create_invitation(
                world.project_a1, "second.invitee@example.com",
                analyst_token=analyst, client=client)
            stub.emails[other] = None
            response = client.post(
                "/api/v1/invitations/accept",
                json={"token": other_token},
                headers=_auth(other_session))
            _assert_error_shape(
                response, status=403, code="forbidden")
            stub.emails[other] = "second.invitee@example.com"
            response = client.post(
                "/api/v1/invitations/accept",
                json={"token": other_token},
                headers=_auth(other_session))
            assert response.status_code == 200, (
                "a refusal was cached: the newly confirmed address"
                f" was not fetched again: {response.text}")

            # the entry leaves with the TTL: freeze the cache's
            # clock, move it past the window, and the next call
            # fetches again
            calls_before = stub.call_count
            original_now = confirmations._now

            class _MovedClock:
                """A clock advanced beyond the cache's window."""

                def __call__(self) -> float:
                    """Return a moment past every entry's expiry."""
                    return original_now() + 301.0

            patch_clock = pytest.MonkeyPatch()
            patch_clock.setattr(confirmations, "_now", _MovedClock())
            try:
                response = client.post(
                    "/api/v1/invitations/accept",
                    json={"token": token},
                    headers=_auth(invitee_session))
                assert response.status_code == 200, response.text
                assert stub.call_count == calls_before + 1, (
                    "an expired cache entry was still served")
            finally:
                patch_clock.undo()

    # the ceiling is validation, not a comment
    from pydantic import ValidationError

    from app.core.config import Settings

    with pytest.raises(ValidationError):
        Settings(env="test", email_confirmation_cache_ttl_seconds=301)
    Settings(env="test", email_confirmation_cache_ttl_seconds=300)


# --------------------------------------------------------------------------
# AC-3 — one refusal, one body; the repeat; folding; the outage
# --------------------------------------------------------------------------


def test_ac_3(
    tmp_path: Path, log_capture: object,
) -> None:
    """AC-3: every refusal is the same 403, each for its own reason.

    Wrong email, unconfirmed email, unknown token, expired, revoked,
    accepted by a different user, a token of the wrong shape within
    the cap, an account already active in another organisation — as
    an organisation member and as a project member of another
    organisation's project — and a suspended membership row for this
    very project and subject: one status, one body, one set of headers
    — the per-request id apart — and not one stamp or event more than
    before. Every case uses its own subject: the confirmation cache
    remembers per user, and a shared subject made the wrong-address
    case poison the rest — every later refusal answered at the email
    mismatch instead of its own check, and deleting that check kept
    the suite green (round-3 finding 31). The accepting user's repeat
    call returns 200 with the same project id and writes nothing new.
    Case and space folding make one mailbox of an address. An Admin
    API outage is a 503 that writes nothing, and the log names
    neither the address nor the token.
    """
    from app.api.v1 import invitations
    from app.integrations.supabase_admin import SupabaseAdminError

    client = _client()
    with _database_world(tmp_path) as world, _app_settings():
        analyst = _mint(world.analyst_a)

        log_capture.lines.clear()

        # the good invitation every refusal is measured against
        token = _create_invitation(
            world.project_a1, INVITEE_EMAIL,
            analyst_token=analyst, client=client)

        import datetime

        from sqlalchemy import delete, update

        from app.core import database
        from app.models import (
            Invitation,
            OrgMember,
            ProjectMember,
        )
        from app.models.base import utcnow

        refusals: list[object] = []
        subjects: list[uuid.UUID] = []

        with _stub_confirmations({}) as stub:

            def _fresh_headers() -> dict[str, str]:
                """A fresh subject's headers, confirmed as the invitee.

                Every refusal case gets its own subject: the
                confirmation cache remembers per user, and one
                subject across the cases made the wrong-address case
                poison the rest — every later refusal answered at the
                email mismatch instead of its own check, and deleting
                that check from the route kept the suite green
                (round-3 finding 31).
                """
                user = uuid.uuid4()
                subjects.append(user)
                stub.emails[user] = INVITEE_EMAIL
                return _auth(_mint(user))

            def _refuse(case: str, token_value: str,
                        headers: dict[str, str]) -> None:
                """Post one acceptance meant to be refused, and keep it."""
                response = client.post(
                    "/api/v1/invitations/accept",
                    json={"token": token_value}, headers=headers)
                assert response.status_code == 403, (
                    f"{case} was not refused:"
                    f" {response.status_code} {response.text}")
                refusals.append(response)

            before = _accept_counts(world)

            # 1: the wrong confirmed address
            wrong_user = uuid.uuid4()
            subjects.append(wrong_user)
            stub.emails[wrong_user] = "someone.else@example.com"
            _refuse("wrong email", token, _auth(_mint(wrong_user)))

            # 2: the unconfirmed address — its own subject, so the
            # refusal is unconfirmed's own reason and not the cached
            # wrong address's
            unconfirmed_user = uuid.uuid4()
            subjects.append(unconfirmed_user)
            stub.emails[unconfirmed_user] = None
            _refuse(
                "unconfirmed", token, _auth(_mint(unconfirmed_user)))

            # 3: the unknown token
            _refuse("unknown token", _UNKNOWN_TOKEN, _fresh_headers())

            # 4: the expired invitation — its subject confirmed as
            # the invitation's own address, so the refusal is the
            # expiry's own reason, not the email mismatch's: the
            # invitation names this address, and only the expiry
            # refuses it
            expired_token = _create_invitation(
                world.project_a1, "expired.address@example.com",
                analyst_token=analyst, client=client)
            with database.SessionLocal() as session:
                session.execute(update(Invitation).where(
                    Invitation.email == "expired.address@example.com"
                ).values(
                    expires_at=utcnow() - datetime.timedelta(days=1)))
                session.commit()
            expired_user = uuid.uuid4()
            subjects.append(expired_user)
            stub.emails[expired_user] = "expired.address@example.com"
            _refuse(
                "expired", expired_token, _auth(_mint(expired_user)))

            # 5: the revoked invitation
            revoked_token = _create_invitation(
                world.project_a1, "revoked.address@example.com",
                analyst_token=analyst, client=client)
            revoked_id = _invitation_id_by_email(
                client, world.project_a1,
                "revoked.address@example.com", analyst_token=analyst)
            response = client.post(
                f"/api/v1/admin/projects/{world.project_a1}"
                f"/invitations/{revoked_id}/revoke",
                headers=_auth(analyst))
            assert response.status_code == 200, response.text
            # ... and its subject confirmed as the invitation's
            # own address, like the expired case's: only the
            # revocation refuses it
            revoked_user = uuid.uuid4()
            subjects.append(revoked_user)
            stub.emails[revoked_user] = "revoked.address@example.com"
            _refuse(
                "revoked", revoked_token, _auth(_mint(revoked_user)))

            # 6: already accepted by a different user
            used_token = _create_invitation(
                world.project_a1, "used.address@example.com",
                analyst_token=analyst, client=client)
            with database.SessionLocal() as session:
                session.execute(update(Invitation).where(
                    Invitation.email == "used.address@example.com"
                ).values(accepted_at=utcnow(),
                         accepted_by_user_id=uuid.uuid4()))
                session.commit()
            _refuse("used by another", used_token, _fresh_headers())

            # 7: the wrong shape within the cap, and the empty token
            _refuse("wrong shape", "q" * 42, _fresh_headers())
            _refuse("empty", "", _fresh_headers())

            # 8: an account active as an organisation member in
            # another organisation
            foreign = uuid.uuid4()
            subjects.append(foreign)
            stub.emails[foreign] = INVITEE_EMAIL
            with database.SessionLocal() as session:
                session.add(OrgMember(
                    id=uuid.uuid4(), organisation_id=world.org_b,
                    user_id=foreign, role="viewer"))
                session.commit()
            _refuse("other org", token, _auth(_mint(foreign)))
            # and the account still works for organisation B
            org_read = client.get(
                "/api/v1/organisation", headers=_auth(_mint(foreign)))
            assert org_read.status_code == 200, org_read.text
            with database.SessionLocal() as session:
                session.execute(delete(OrgMember).where(
                    OrgMember.user_id == foreign))
                session.commit()

            # 9: an account active as a project member of another
            # organisation's project
            cross_project = uuid.uuid4()
            subjects.append(cross_project)
            stub.emails[cross_project] = INVITEE_EMAIL
            with database.SessionLocal() as session:
                session.add(ProjectMember(
                    id=uuid.uuid4(), organisation_id=world.org_b,
                    project_id=world.project_b1,
                    user_id=cross_project))
                session.commit()
            _refuse(
                "other org project", token, _auth(_mint(cross_project)))
            with database.SessionLocal() as session:
                session.execute(delete(ProjectMember).where(
                    ProjectMember.user_id == cross_project))
                session.commit()

            # 10: a suspended membership row for this project+subject
            suspended = uuid.uuid4()
            subjects.append(suspended)
            stub.emails[suspended] = INVITEE_EMAIL
            with database.SessionLocal() as session:
                session.add(ProjectMember(
                    id=uuid.uuid4(), organisation_id=world.org_a,
                    project_id=world.project_a1, user_id=suspended,
                    status="suspended"))
                session.commit()
            log_capture.lines.clear()
            _refuse("suspended", token, _auth(_mint(suspended)))
            # the warning names its category alone — a user id is a
            # pseudonymous identifier the Admin API resolves to an
            # address, and the project id with it is the organisation's
            # private data; the request id already correlates the line
            # to its request
            warning = "\n".join(log_capture.lines)
            assert "suspended" in warning, (
                "the suspended-membership refusal left no warning")
            for needle in (_token_material(token)
                           | {INVITEE_EMAIL}
                           | {str(user) for user in subjects}
                           | {str(world.project_a1), str(world.org_a)}):
                assert needle not in warning, (
                    "the refusal's log line carries the token, the"
                    " address, a subject or a project id")
            with database.SessionLocal() as session:
                row = session.scalars(select(ProjectMember).where(
                    ProjectMember.user_id == suspended)).one()
                assert row.status == "suspended", (
                    "a suspended row moved")

            # one body, every refusal, bytes and headers
            for response in refusals[1:]:
                _same_refusal(refusals[0], response)

        # nothing was written: the two rows the test itself seeded
        # — the suspended membership, and the accepted_at it wrote
        # directly for the used-by-another case — are all the
        # counts may show
        assert _accept_counts(world) == {
            "stamps": before["stamps"] + 1,
            "events": before["events"],
            "members": before["members"] + 1}, (
            "a refusal wrote a membership, a stamp or an event:"
            f" {_accept_counts(world)} vs {before}")

        # ------------------------------------------ the repeat call
        acceptor = uuid.uuid4()
        acceptor_session = _mint(acceptor)
        fresh = _create_invitation(
            world.project_a1, "repeat.address@example.com",
            analyst_token=analyst, client=client)
        with _stub_confirmations(
                {acceptor: "repeat.address@example.com"}):
            first = client.post(
                "/api/v1/invitations/accept",
                json={"token": fresh},
                headers=_auth(acceptor_session))
            assert first.status_code == 200, first.text
            repeat_before = _accept_counts(world)
            second = client.post(
                "/api/v1/invitations/accept",
                json={"token": fresh},
                headers=_auth(acceptor_session))
            assert second.status_code == 200, second.text
            assert second.json() == first.json()
            assert _accept_counts(world) == repeat_before, (
                "the repeat call wrote something")

        # ------------------------------- folding: one mailbox, one door
        folded = uuid.uuid4()
        folded_session = _mint(folded)
        folded_token = _create_invitation(
            world.project_a1, "Folded.Address@Example.com",
            analyst_token=analyst, client=client)
        with _stub_confirmations(
                {folded: "  folded.address@example.com  "}):
            response = client.post(
                "/api/v1/invitations/accept",
                json={"token": folded_token},
                headers=_auth(folded_session))
            assert response.status_code == 200, (
                "a confirmed address in other case and padding was"
                f" not matched to its invitation: {response.text}")

        # ------------------------------------------- the outage: 503
        outage_token = _create_invitation(
            world.project_a1, "outage.address@example.com",
            analyst_token=analyst, client=client)
        outage_user = uuid.uuid4()
        raising = _RaisingConfirmations(SupabaseAdminError(
            "Admin API transport failed: ConnectError"))
        outage_before = _accept_counts(world)
        with _stub_confirmations(
                {outage_user: "outage.address@example.com"}):
            from app.invitations import confirmations

            outage_patch = pytest.MonkeyPatch()
            outage_patch.setattr(
                invitations, "get_confirmed_email", raising)
            try:
                log_capture.lines.clear()
                response = client.post(
                    "/api/v1/invitations/accept",
                    json={"token": outage_token},
                    headers=_auth(_mint(outage_user)))
            finally:
                outage_patch.undo()
                confirmations.reset_confirmation_cache()
        _assert_error_shape(
            response, status=503, code="service_unavailable")
        assert _accept_counts(world) == outage_before, (
            "the outage wrote something")
        for needle in ("outage.address@example.com", "ConnectError"):
            assert not any(
                needle in line for line in log_capture.lines), (
                f"the outage's log carries {needle!r}")
        assert any(
            "SupabaseAdminError" in line
            for line in log_capture.lines), (
            "the outage's log names neither the class nor anything")


# --------------------------------------------------------------------------
# AC-4 — the opened door is exactly one project wide
# --------------------------------------------------------------------------


def test_ac_4(tmp_path: Path) -> None:
    """AC-4: the client sees their project, the sibling does not exist.

    After the acceptance the client's own project routes answer 200,
    the unscoped project list is exactly the one project, a sibling
    project of the same organisation answers the same 404 as a missing
    id, and every admin route answers 403.
    """
    from app.api.v1 import invitations  # noqa: F401  # red-first: this order's own routes

    client = _client()
    with _database_world(tmp_path) as world, _app_settings():
        analyst = _mint(world.analyst_a)
        invitee = uuid.uuid4()
        token = _create_invitation(
            world.project_a1, INVITEE_EMAIL,
            analyst_token=analyst, client=client)
        with _stub_confirmations({invitee: INVITEE_EMAIL}):
            response = client.post(
                "/api/v1/invitations/accept",
                json={"token": token}, headers=_auth(_mint(invitee)))
            assert response.status_code == 200, response.text
        session_token = _mint(invitee)

        # the client's own project
        response = client.get(
            f"/api/v1/projects/{world.project_a1}",
            headers=_auth(session_token))
        assert response.status_code == 200, response.text
        assert response.json()["title"] == "Alpha one"

        # the unscoped list is exactly the one project — the row
        # policies scope it, so this is the Postgres leg's proof
        # (invariant 9: green on SQLite is not isolation)
        response = client.get(
            "/api/v1/projects", headers=_auth(session_token))
        assert response.status_code == 200, response.text
        if the_bootstrap.IS_POSTGRES:
            assert [row["id"] for row in response.json()] == [
                str(world.project_a1)], response.json()

        # the sibling answers like a missing id: one 404
        sibling = client.get(
            f"/api/v1/projects/{world.project_a2}",
            headers=_auth(session_token))
        _assert_error_shape(sibling, status=404, code="not_found")
        missing = client.get(
            f"/api/v1/projects/{uuid.uuid4()}",
            headers=_auth(session_token))
        _assert_error_shape(missing, status=404, code="not_found")
        assert (sibling.json()["error"]
                == missing.json()["error"])

        # every admin route answers 403
        for method, path, kwargs in (
            ("get", "/api/v1/admin/clients", {}),
            ("post", "/api/v1/admin/clients",
             {"json": {"name": "Nope"}}),
            ("get", "/api/v1/admin/projects", {}),
            ("get",
             f"/api/v1/admin/projects/{world.project_a1}", {}),
            ("get",
             f"/api/v1/admin/projects/{world.project_a1}"
             "/invitations", {}),
            ("get", "/api/v1/organisation", {}),
        ):
            response = getattr(client, method)(
                path, headers=_auth(session_token), **kwargs)
            _assert_error_shape(
                response, status=403, code="forbidden")


# --------------------------------------------------------------------------
# AC-5 — the sliding window, per address and per token
# --------------------------------------------------------------------------


def test_ac_5(tmp_path: Path, log_capture: object) -> None:
    """AC-5: a sliding window in the database, on both dialects.

    The limit plus one answers 429 with the exact ``Retry-After`` —
    the whole seconds until one more attempt can pass — and the window
    slides: a burst refused one second before the edge is still
    refused, exactly at the edge it passes, and two bursts a fixed
    window would both admit are refused here. The per-address and
    per-token budgets are separate, unknown tokens are counted, the
    per-token key stores the digest and never the raw text, and rows a
    key no longer touches are pruned. A request the address budget
    already refuses touches no token bucket: a hundred refused
    attempts add no rows. A forwarded address decides nothing unless
    the socket peer is a configured proxy or the bridge secret is
    presented; a trusted header that carries no single address falls
    back to the peer loudly. The settings that say otherwise refuse to
    load, every-address networks included.
    """
    from app.core import ratelimit  # noqa: F401  # red-first: this order's own module

    client = _client()
    with _database_world(tmp_path) as world, _app_settings(
            PORTAL_RATE_LIMIT_TOKEN_MAX="3",
            PORTAL_RATE_LIMIT_TOKEN_WINDOW_SECONDS="60",
            PORTAL_RATE_LIMIT_ADDRESS_MAX="7",
            PORTAL_RATE_LIMIT_ADDRESS_WINDOW_SECONDS="60"):
        analyst = _mint(world.analyst_a)

        with _frozen_clock() as clock:
            token = _create_invitation(
                world.project_a1, INVITEE_EMAIL,
                analyst_token=analyst, client=client)

            # the limit plus one, with the exact Retry-After
            for _ in range(3):
                response = client.post(
                    "/api/v1/invitations/preview",
                    json={"token": token})
                assert response.status_code == 200, response.text
            refused = client.post(
                "/api/v1/invitations/preview",
                json={"token": token})
            _assert_error_shape(
                refused, status=429, code="too_many_requests")
            assert refused.headers["Retry-After"] == "60", (
                dict(refused.headers))

            # sliding means sliding: one second before the edge the
            # burst is still held, and Retry-After says exactly one
            clock.now += 59.0
            refused = client.post(
                "/api/v1/invitations/preview",
                json={"token": token})
            _assert_error_shape(
                refused, status=429, code="too_many_requests")
            assert refused.headers["Retry-After"] == "1", (
                dict(refused.headers))

            # two bursts a fixed window would both admit: an
            # attempt at the edge is refused because the first
            # burst is still inside the window. The address bucket
            # is emptied first so the token budget is the one on
            # trial here.
            _clear_limiter()
            clock.now = 1_700_000_000.0
            fresh_token = _create_invitation(
                world.project_a2, "boundary@example.com",
                analyst_token=analyst, client=client)
            for _ in range(3):
                assert client.post(
                    "/api/v1/invitations/preview",
                    json={"token": fresh_token}).status_code == 200
            clock.now += 59.9
            response = client.post(
                "/api/v1/invitations/preview",
                json={"token": fresh_token})
            _assert_error_shape(
                response, status=429, code="too_many_requests")
            # exactly at the edge the first burst has left: one
            # more attempt passes
            clock.now += 0.1
            response = client.post(
                "/api/v1/invitations/preview",
                json={"token": fresh_token})
            assert response.status_code == 200, response.text

        # the address budget is its own: distinct tokens from one
        # address exhaust the address, not any token's budget
        _clear_limiter()
        with _app_settings(
                PORTAL_RATE_LIMIT_TOKEN_MAX="1000",
                PORTAL_RATE_LIMIT_TOKEN_WINDOW_SECONDS="60",
                PORTAL_RATE_LIMIT_ADDRESS_MAX="3",
                PORTAL_RATE_LIMIT_ADDRESS_WINDOW_SECONDS="60"):
            burst_tokens = [
                _create_invitation(
                    world.project_a2,
                    f"address.burst{index}@example.com",
                    analyst_token=analyst, client=client)
                for index in range(3)]
            for burst_token in burst_tokens:
                response = client.post(
                    "/api/v1/invitations/preview",
                    json={"token": burst_token})
                assert response.status_code == 200, response.text
            response = client.post(
                "/api/v1/invitations/preview",
                json={"token": burst_tokens[0]})
            _assert_error_shape(
                response, status=429, code="too_many_requests")

        # unknown tokens are counted against the address budget
        _clear_limiter()
        with _app_settings(
                PORTAL_RATE_LIMIT_ADDRESS_MAX="3",
                PORTAL_RATE_LIMIT_ADDRESS_WINDOW_SECONDS="60"):
            for index in range(3):
                response = client.post(
                    "/api/v1/invitations/preview",
                    json={"token": "u" * 40 + f"{index:03d}"})
                _assert_error_shape(
                    response, status=404, code="not_found")
            response = client.post(
                "/api/v1/invitations/preview",
                json={"token": token})
            _assert_error_shape(
                response, status=429, code="too_many_requests")

        # a refused address touches no token bucket: at the limit,
        # a hundred further attempts — each with a fresh token, every
        # one of which would otherwise create a row — add nothing
        _clear_limiter()
        with _app_settings(
                PORTAL_RATE_LIMIT_ADDRESS_MAX="3",
                PORTAL_RATE_LIMIT_ADDRESS_WINDOW_SECONDS="60"):
            from app.core import database

            bucket = _maybe_model("RateLimitBucket")
            assert bucket is not None
            for index in range(3):
                response = client.post(
                    "/api/v1/invitations/preview",
                    json={"token": "t" * 40 + f"{index:03d}"})
                _assert_error_shape(
                    response, status=404, code="not_found")
            with database.SessionLocal() as session:
                rows_before = session.execute(
                    select(func.count()).select_from(bucket)
                ).scalar_one()
            for index in range(100):
                response = client.post(
                    "/api/v1/invitations/preview",
                    json={"token": "s" * 40 + f"{index:03d}"})
                assert response.status_code == 429, response.text
            with database.SessionLocal() as session:
                rows_after = session.execute(
                    select(func.count()).select_from(bucket)
                ).scalar_one()
            assert rows_after == rows_before, (
                f"{rows_after - rows_before} rows appeared for refused"
                " requests: the token bucket was touched after the"
                " address budget had already refused")

        # the per-token key is the digest, never the raw text
        bucket = _maybe_model("RateLimitBucket")
        assert bucket is not None
        material = _token_material(token)
        with database.SessionLocal() as session:
            keys = [row.bucket_key for row in session.scalars(
                select(bucket)).all()]
        assert keys, "the limiter wrote no rows at all"
        for key in keys:
            for needle in material:
                assert needle not in key, (
                    "the raw token reached the limiter's key")

        # rows a key no longer touches are pruned
        _clear_limiter()
        with database.SessionLocal() as session:
            session.add(bucket(
                bucket_key="preview:addr:198.51.100.77",
                events=json.dumps([1.0]), created_at=1,
                updated_at=1))
            session.commit()
        response = client.post(
            "/api/v1/invitations/preview", json={"token": token})
        assert response.status_code in (200, 429), response.text
        with database.SessionLocal() as session:
            remaining = session.execute(
                select(func.count()).select_from(bucket)
            ).scalar_one()
            stale_left = session.execute(
                select(func.count()).select_from(bucket).where(
                    bucket.bucket_key
                    == "preview:addr:198.51.100.77")
            ).scalar_one()
        assert stale_left == 0, "a long-dead key survived the prune"
        assert remaining <= 2, (
            f"the limiter's table holds {remaining} rows: pruning"
            " does not bound it")

    # ------------------------------------------- the source address rule
    _address_rule_tests(log_capture)

    # the trust settings are validated, not merely read
    from pydantic import ValidationError

    from app.core.config import Settings

    with pytest.raises(ValidationError):
        Settings(env="test", trusted_proxy_cidrs="not-a-cidr")
    # every-address networks empty the per-address budget: refused
    # at load, both families, with the reason in the message
    for every_address in ("0.0.0.0/0", "::/0"):
        with pytest.raises(ValidationError) as refused:
            Settings(env="test", trusted_proxy_cidrs=every_address)
        assert "per-address" in str(refused.value), (
            f"{every_address} was refused without the reason")
    # a bare address is one exact proxy: accepted, narrower than its
    # network, the validator's comment says the same
    Settings(env="test", trusted_proxy_cidrs="10.0.0.1")
    Settings(env="test", trusted_proxy_cidrs="10.0.0.0/8, 192.0.2.0/24")

    # a production boot with all three trust settings unset warns
    # once, naming them and the consequence; one of the three set
    # silences it
    import os

    from app.core.config import get_settings

    trust_names = (
        "PORTAL_TRUSTED_PROXY_CIDRS", "PORTAL_BRIDGE_SECRET",
        "PORTAL_CLIENT_ADDRESS_HEADER")
    saved_env = os.environ.get("PORTAL_ENV")
    saved_trust = {name: os.environ.get(name) for name in trust_names}
    try:
        os.environ["PORTAL_ENV"] = "production"
        for name in trust_names:
            os.environ.pop(name, None)
        get_settings.cache_clear()
        log_capture.lines.clear()
        production_settings = get_settings()
        assert production_settings.env == "production"
        assert any(
            "PORTAL_TRUSTED_PROXY_CIDRS" in line
            and "PORTAL_BRIDGE_SECRET" in line
            and "PORTAL_CLIENT_ADDRESS_HEADER" in line
            for line in log_capture.lines), (
            "the all-unset production boot wrote no warning naming the"
            " three settings")
        assert any(
            "shares the proxy's one rate budget" in line
            for line in log_capture.lines), (
            "the warning names no consequence")
        os.environ["PORTAL_BRIDGE_SECRET"] = "set-for-test"
        get_settings.cache_clear()
        log_capture.lines.clear()
        assert get_settings().bridge_secret == "set-for-test"
        assert not any(
            "shares the proxy's one rate budget" in line
            for line in log_capture.lines), (
            "the warning fired although a trust setting was set")
    finally:
        if saved_env is None:
            os.environ.pop("PORTAL_ENV", None)
        else:
            os.environ["PORTAL_ENV"] = saved_env
        for name, was in saved_trust.items():
            if was is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = was
        get_settings.cache_clear()


def _request_from(peer: str, headers: dict[str, str]) -> StarletteRequest:
    """Build one Starlette request with a chosen peer and headers.

    Args:
        peer: The socket peer's host value.
        headers: The request's headers.

    Returns:
        A request whose scope carries exactly that peer and those
        headers — the unit surface of the source-address rule.
    """
    scope = {
        "type": "http", "method": "POST", "path": "/",
        "headers": [
            (name.lower().encode(), value.encode())
            for name, value in headers.items()],
        "client": (peer, 51234),
        "query_string": b"",
    }
    return StarletteRequest(scope)


def _address_rule_tests(log_capture: object) -> None:
    """Exercise the one function that decides the source address.

    Args:
        log_capture: The suite's capturing handler, for the loud
            fallback's line.
    """
    from app.core.config import Settings
    from app.core.ratelimit import resolve_client_address

    spoofed = {"X-Forwarded-For": "198.51.100.9",
               "X-Real-IP": "198.51.100.9"}

    # default settings: forwarded headers decide nothing
    settings = Settings(env="test")
    assert resolve_client_address(
        _request_from("203.0.113.5", spoofed), settings) == "203.0.113.5"

    # a peer inside the configured proxies: the named header is used
    trusted = Settings(
        env="test", trusted_proxy_cidrs="203.0.113.0/24",
        client_address_header="X-Portal-Client-Address")
    assert resolve_client_address(
        _request_from("203.0.113.5", spoofed | {
            "X-Portal-Client-Address": "198.51.100.9"}),
        trusted) == "198.51.100.9"
    # a peer outside them: the header decides nothing
    assert resolve_client_address(
        _request_from("198.51.100.5", spoofed | {
            "X-Portal-Client-Address": "203.0.113.7"}),
        trusted) == "198.51.100.5"

    # the bridge secret: presented correctly, the named header is used
    bridged = Settings(
        env="test", bridge_secret="bridge-secret-for-test",
        client_address_header="X-Portal-Client-Address")
    assert resolve_client_address(
        _request_from("198.51.100.5", {
            "X-Portal-Bridge-Secret": "bridge-secret-for-test",
            "X-Portal-Client-Address": "203.0.113.7"}),
        bridged) == "203.0.113.7"
    # a wrong secret: the header decides nothing
    assert resolve_client_address(
        _request_from("198.51.100.5", {
            "X-Portal-Bridge-Secret": "wrong",
            "X-Portal-Client-Address": "203.0.113.7"}),
        bridged) == "198.51.100.5"

    # a forwarded value that is not one address — a list, say —
    # falls back to the peer, loudly: a proxy that forwards wrong
    # values must be visible, and the error line carries no value
    log_capture.lines.clear()
    assert resolve_client_address(
        _request_from("203.0.113.5", {
            "X-Portal-Bridge-Secret": "bridge-secret-for-test",
            "X-Portal-Client-Address": "1.2.3.4, 10.0.0.1"}),
        bridged) == "203.0.113.5"
    assert any(
        "no single address" in line for line in log_capture.lines), (
        "a list-valued trusted header fell back in silence")
    assert not any(
        "1.2.3.4" in line or "10.0.0.1" in line
        for line in log_capture.lines), (
        "the header's value reached a log line")

    # any other unparseable value falls back to the peer too —
    # the same line: an absent header and an unparseable one are
    # the same failure, one address was not where it had to be
    log_capture.lines.clear()
    assert resolve_client_address(
        _request_from("203.0.113.5", {
            "X-Portal-Bridge-Secret": "bridge-secret-for-test",
            "X-Portal-Client-Address": "not-an-address"}),
        bridged) == "203.0.113.5"
    assert any(
        "no single address" in line for line in log_capture.lines), (
        "an unparseable trusted header fell back in silence")

    # the header itself absent after the proof held: the same line —
    # every client behind that proxy would otherwise share the
    # proxy's own budget in silence
    log_capture.lines.clear()
    assert resolve_client_address(
        _request_from("203.0.113.5", {
            "X-Portal-Bridge-Secret": "bridge-secret-for-test"}),
        bridged) == "203.0.113.5"
    assert any(
        "no single address" in line for line in log_capture.lines), (
        "an absent trusted header fell back in silence")

    # the proof held but no header is even configured: the
    # deployment's own gap, loud too, and every client behind the
    # proxy shares the proxy's own budget
    log_capture.lines.clear()
    headerless_proof = Settings(
        env="test", bridge_secret="bridge-secret-for-test")
    assert resolve_client_address(
        _request_from("203.0.113.5", {
            "X-Portal-Bridge-Secret": "bridge-secret-for-test"}),
        headerless_proof) == "203.0.113.5"
    assert any(
        "header is not configured" in line
        for line in log_capture.lines), (
        "a proof-holding proxy without a configured header fell"
        " back in silence")

    # a trusted proxy with no header named, without the bridge's
    # proof, decides nothing either
    headerless = Settings(env="test", trusted_proxy_cidrs="203.0.113.0/24")
    assert resolve_client_address(
        _request_from("203.0.113.5", spoofed), headerless) == "203.0.113.5"


def test_ac_5_threads(tmp_path: Path) -> None:
    """AC-5's race: twenty threads against a limit of five pass five.

    One statement increments and returns the count on both dialects,
    so twenty concurrent attempts through the preview route leave
    exactly five that passed and fifteen that were refused — never
    six, never a 500. The count is read from the limiter's own row.
    """
    from app.core import database
    from app.invitations.tokens import hash_invitation_token
    from app.models import RateLimitBucket

    client = _client()
    with _database_world(tmp_path) as world, _app_settings(
            PORTAL_RATE_LIMIT_TOKEN_MAX="5",
            PORTAL_RATE_LIMIT_TOKEN_WINDOW_SECONDS="600",
            PORTAL_RATE_LIMIT_ADDRESS_MAX="1000",
            PORTAL_RATE_LIMIT_ADDRESS_WINDOW_SECONDS="600"):
        analyst = _mint(world.analyst_a)
        token = _create_invitation(
            world.project_a1, INVITEE_EMAIL,
            analyst_token=analyst, client=client)
        barrier = threading.Barrier(20)
        outcomes: list[int] = []
        failures: list[BaseException] = []
        # One shared client, warmed once on the main thread. An
        # application's route state initialises lazily on its first
        # match and emits a pydantic warning while it does — harmless in
        # production, an error under this suite's warnings policy.
        # Twenty application instances racing that one-time
        # initialisation turned the warning into stray 500s that
        # masqueraded as limiter verdicts; one warmed instance cannot
        # race itself, and the concurrency under trial — the limiter's
        # one statement, through separate pooled connections per
        # request — is unchanged.
        shared_client = _client()
        # both response paths, through a second invitation's token so
        # the token under trial keeps its whole budget: a 200 warms the
        # response model's lazy schema, the 404 the refusal path's.
        warm_token = _create_invitation(
            world.project_a2, "warmup@example.com",
            analyst_token=analyst, client=client)
        warm = shared_client.post(
            "/api/v1/invitations/preview", json={"token": warm_token})
        assert warm.status_code == 200, warm.text
        warm = shared_client.post(
            "/api/v1/invitations/preview",
            json={"token": _UNKNOWN_TOKEN})
        assert warm.status_code == 404, warm.text

        def _attempt() -> None:
            """One preview, released by the barrier."""
            try:
                barrier.wait(timeout=60)
                response = shared_client.post(
                    "/api/v1/invitations/preview",
                    json={"token": token})
                outcomes.append(response.status_code)
            except BaseException as error:
                failures.append(error)

        threads = [
            threading.Thread(target=_attempt) for _ in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=120)
        assert not failures, failures
        assert not any(thread.is_alive() for thread in threads)
        assert outcomes.count(200) == 5, (
            f"exactly five must pass, got {outcomes.count(200)}")
        assert outcomes.count(429) == 15, sorted(outcomes)
        with database.SessionLocal() as session:
            row = session.scalars(select(RateLimitBucket).where(
                RateLimitBucket.bucket_key == (
                    "preview:tok:" + hash_invitation_token(token)))
            ).one()
            events = _as_events(row.events)
        assert len(events) == 20, (
            "the limiter's row does not carry every attempt")


def _as_events(value: object) -> list[float]:
    """Return one limiter row's events as a list, from either driver.

    Args:
        value: The column's value: a parsed list on Postgres, the JSON
            text on SQLite.

    Returns:
        The event epochs.
    """
    if isinstance(value, list):
        return list(value)
    return json.loads(str(value))


def test_ac_5_prune_race_postgres(tmp_path: Path) -> None:
    """AC-5's prune race: stale rows under concurrent traffic, no 503.

    The prune once ran inside the transaction that counted the
    attempt, and the delete's lock order could invert against another
    request's upserts: Postgres aborted one of the two with a deadlock
    (40P01) and the route answered 503 where the limiter meant 429.
    The prune now runs in its own short transaction after the count,
    so no request's verdict can wait on another's locks — rounds of
    concurrent previews over a table full of stale rows answer 404,
    never 503, and the stale rows still leave.
    """
    from app.core import database
    from app.models import RateLimitBucket

    if not the_bootstrap.IS_POSTGRES:
        pytest.skip("the prune's lock order is proven on the Postgres leg")

    client = _client()
    with _database_world(tmp_path) as world:
        del world
        with _app_settings():
            with database.SessionLocal() as session:
                for index in range(8):
                    session.add(RateLimitBucket(
                        bucket_key=f"preview:tok:stale-{index:04d}",
                        events=json.dumps([1.0]), created_at=1,
                        updated_at=1))
                session.commit()
            warmed = client.post(
                "/api/v1/invitations/preview",
                json={"token": _UNKNOWN_TOKEN})
            assert warmed.status_code == 404, warmed.text

            outcomes: list[int] = []
            failures: list[BaseException] = []

            def _round(fresh_tokens: list[str]) -> None:
                """One concurrent round: two threads, the barrier."""
                barrier = threading.Barrier(2)
                left, right = fresh_tokens[0::2], fresh_tokens[1::2]

                def _attempt(basket: list[str]) -> None:
                    """Half the round's previews, released together."""
                    try:
                        barrier.wait(timeout=60)
                        for value in basket:
                            outcomes.append(client.post(
                                "/api/v1/invitations/preview",
                                json={"token": value}).status_code)
                    except BaseException as error:
                        failures.append(error)

                threads = [
                    threading.Thread(target=_attempt, args=(basket,))
                    for basket in (left, right)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=120)
                assert not any(
                    thread.is_alive() for thread in threads), (
                    "a round's thread did not finish")

            for round_index in range(3):
                _round([
                    "r" * 40 + f"{round_index:03d}{inner:03d}"
                    for inner in range(30)])
            assert not failures, failures
            assert set(outcomes) == {404}, sorted(set(outcomes))
            with database.SessionLocal() as session:
                stale_left = session.execute(
                    select(func.count()).select_from(RateLimitBucket)
                    .where(RateLimitBucket.bucket_key.startswith(
                        "preview:tok:stale-"))
                ).scalar_one()
                assert stale_left == 0, (
                    "the prune never happened: the stale rows stayed")


def test_ac_5_prune_gap_postgres(tmp_path: Path) -> None:
    """AC-5's prune gap: a request mid-count while a prune runs.

    The deadlock shape that survived round 2: a request whose two
    keys are both stale and returning holds its address row in the
    gap between its two upserts, while a prune that has locked the
    older token row wants the address row — each holds a row the
    other wants, and Postgres aborts one with a deadlock (40P01), a
    503 for a user the limiter meant to answer 429. The prune now
    selects its rows FOR UPDATE SKIP LOCKED and deletes by key, so
    it never waits on a row a request holds. Here the gap is widened
    the way a patched _consume can, the prune is run inside the gap,
    and the request answers 200 while pg_stat_database.deadlocks
    never moves.
    """
    from sqlalchemy import text

    from app.core import database, ratelimit
    from app.core.config import get_settings
    from app.invitations.tokens import hash_invitation_token
    from app.models import RateLimitBucket

    if not the_bootstrap.IS_POSTGRES:
        pytest.skip("the prune's lock order is proven on the Postgres leg")

    def _deadlocks() -> int:
        """Return the database's deadlock counter, once, now."""
        with database.SessionLocal() as session:
            return int(session.execute(text(
                "SELECT deadlocks FROM pg_stat_database"
                " WHERE datname = current_database()")).scalar_one())

    client = _client()
    with _database_world(tmp_path) as world, _app_settings():
        analyst = _mint(world.analyst_a)
        gap_token = _create_invitation(
            world.project_a1, "gap@example.com",
            analyst_token=analyst, client=client)

        # the shared client is warmed first, for the reason
        # test_ac_5_threads documents: a fresh application's lazy
        # route state races nothing here, but its first request
        # would surface the suite's warnings policy before the
        # limiter ever runs.
        warm_token = _create_invitation(
            world.project_a2, "gapwarm@example.com",
            analyst_token=analyst, client=client)
        warm = client.post(
            "/api/v1/invitations/preview", json={"token": warm_token})
        assert warm.status_code == 200, warm.text
        warm = client.post(
            "/api/v1/invitations/preview",
            json={"token": _UNKNOWN_TOKEN})
        assert warm.status_code == 404, warm.text

        # both of the gapped request's keys, stale and returning,
        # seeded AFTER the warm-ups (whose own prunes would otherwise
        # delete the stale rows before the shape exists), with the
        # token row oldest in the index and the address row newest:
        # the deadlock needs the prune to meet the token row before
        # the address row, and the filler rows make the planner scan
        # the index rather than the heap, where order is luck. The
        # events are Python lists, which the JSON column of the
        # model serialises properly on both dialects and the
        # upsert's window parse reads back.
        from sqlalchemy import update as _update

        with database.SessionLocal() as session:
            session.add(RateLimitBucket(
                bucket_key=(
                    "preview:tok:" + hash_invitation_token(gap_token)),
                events=[1.0], created_at=1, updated_at=1))
            for filler in range(2, 202):
                session.add(RateLimitBucket(
                    bucket_key=f"preview:tok:filler-{filler:04d}",
                    events=[float(filler)], created_at=filler,
                    updated_at=filler))
            session.execute(_update(RateLimitBucket).where(
                RateLimitBucket.bucket_key == "preview:addr:testclient"
            ).values(events=[300.0], updated_at=300))
            session.commit()

        real_consume = ratelimit._consume
        gap = threading.Event()
        between_upserts = threading.Event()

        def _gap_consume(
            session: object, **kwargs: object,
        ) -> list[float]:
            """Run the real upsert, holding the gap after the first.

            Args:
                session: The open service session.
                **kwargs: The real consume's keyword arguments, key
                    included.

            Returns:
                The surviving window, untouched.
            """
            window = real_consume(session, **kwargs)  # type: ignore[arg-type]
            if (str(kwargs.get("key", "")).endswith(":testclient")
                    and not between_upserts.is_set()):
                between_upserts.set()
                gap.wait(timeout=10)
                time.sleep(0.4)  # the widened gap between the upserts
            return window

        patch = pytest.MonkeyPatch()
        patch.setattr(ratelimit, "_consume", _gap_consume)
        before = _deadlocks()
        outcomes: list[int] = []
        try:
            def _preview_with_gap() -> None:
                """One preview whose upserts are split by the gap."""
                outcomes.append(client.post(
                    "/api/v1/invitations/preview",
                    json={"token": gap_token}).status_code)

            thread = threading.Thread(target=_preview_with_gap)
            thread.start()
            assert between_upserts.wait(timeout=10), (
                "the gap never opened: the address row was not locked")
            # the prune, inside the request's gap: it sees the token
            # row (older, stale) and would want the address row the
            # request holds
            settings = get_settings()
            ratelimit._prune_stale(
                time.time(),
                settings.rate_limit_address_window_seconds,
                settings.rate_limit_token_window_seconds)
            gap.set()
            thread.join(timeout=60)
        finally:
            patch.undo()
        assert not thread.is_alive(), "the gapped preview did not finish"
        assert outcomes == [200], outcomes
        assert _deadlocks() == before, (
            "the prune and the request deadlocked")


def test_ac_5_pruning(tmp_path: Path) -> None:
    """AC-5's lifecycle: the table does not grow without bound.

    Rows a key no longer touches leave through the prune that every
    limiter call performs: a table holding many keys whose windows are
    long past is small again after one more call, and the rows the
    call touched stay.
    """
    from app.core import database
    from app.models import RateLimitBucket

    with _database_world(tmp_path):
        with database.SessionLocal() as session:
            for index in range(60):
                session.add(RateLimitBucket(
                    bucket_key=f"preview:tok:stale-{index:04d}",
                    events=json.dumps([1.0]), created_at=1,
                    updated_at=1))
            session.commit()
        with _app_settings():
            client = _client()
            response = client.post(
                "/api/v1/invitations/preview",
                json={"token": _UNKNOWN_TOKEN})
            assert response.status_code == 404, response.text
        with database.SessionLocal() as session:
            remaining = session.execute(
                select(func.count()).select_from(RateLimitBucket)
            ).scalar_one()
        assert remaining == 2, (
            f"{remaining} rows survived the prune: the call's own"
            " address and token keys are the only rows that stay")


# --------------------------------------------------------------------------
# AC-6 — the consent
# --------------------------------------------------------------------------


def test_ac_6(tmp_path: Path) -> None:
    """AC-6: a project member records consent to the current notice.

    One row per user, project and notice version; the user id comes
    from the principal and never from the body; another version is a
    422; an organisation member is a 403; a foreign or missing project
    is one 404; a repeat returns the existing row and writes nothing
    new; and the notice text exists under ``legal/`` for exactly the
    version the code pins, with no address in it. The consent row is
    itself the record: the audit trail's insert policy admits
    organisation members only, so no audit_events row is written for
    a client's consent (and the route's docstring says why).
    """
    from app.api.v1 import consents  # noqa: F401  # red-first: this order's own routes
    from app.api.v1.consents import PRIVACY_NOTICE_VERSION

    client = _client()
    with _database_world(tmp_path) as world, _app_settings():
        analyst = _mint(world.analyst_a)
        invitee = uuid.uuid4()
        token = _create_invitation(
            world.project_a1, INVITEE_EMAIL,
            analyst_token=analyst, client=client)
        with _stub_confirmations({invitee: INVITEE_EMAIL}):
            response = client.post(
                "/api/v1/invitations/accept",
                json={"token": token}, headers=_auth(_mint(invitee)))
            assert response.status_code == 200, response.text
        session_token = _mint(invitee)

        # -------------------------------------------- the recording
        response = client.post(
            "/api/v1/consents", headers=_auth(session_token),
            json={"project_id": str(world.project_a1),
                  "notice_version": PRIVACY_NOTICE_VERSION})
        assert response.status_code == 201, response.text
        recorded = response.json()
        assert sorted(recorded) == [
            "created_at", "id", "notice_version", "project_id",
            "user_id"], recorded
        assert recorded["project_id"] == str(world.project_a1)
        assert recorded["user_id"] == str(invitee)
        assert recorded["notice_version"] == PRIVACY_NOTICE_VERSION

        from app.core import database
        from app.models import Consent

        with database.SessionLocal() as session:
            assert len(list(session.scalars(select(Consent)))) == 1

        # the repeat: the existing row, nothing new
        repeat = client.post(
            "/api/v1/consents", headers=_auth(session_token),
            json={"project_id": str(world.project_a1),
                  "notice_version": PRIVACY_NOTICE_VERSION})
        assert repeat.status_code == 200, repeat.text
        assert repeat.json()["id"] == recorded["id"]
        with database.SessionLocal() as session:
            assert len(list(session.scalars(select(Consent)))) == 1

        # ------------------------------------------ the refusals
        other_version = PRIVACY_NOTICE_VERSION + 1
        response = client.post(
            "/api/v1/consents", headers=_auth(session_token),
            json={"project_id": str(world.project_a1),
                  "notice_version": other_version})
        _assert_error_shape(
            response, status=422, code="validation_error")
        # the user id is never a body field
        response = client.post(
            "/api/v1/consents", headers=_auth(session_token),
            json={"project_id": str(world.project_a1),
                  "notice_version": PRIVACY_NOTICE_VERSION,
                  "user_id": str(uuid.uuid4())})
        _assert_error_shape(
            response, status=422, code="validation_error")
        # an organisation member cannot consent for a client
        response = client.post(
            "/api/v1/consents", headers=_auth(analyst),
            json={"project_id": str(world.project_a1),
                  "notice_version": PRIVACY_NOTICE_VERSION})
        _assert_error_shape(response, status=403, code="forbidden")
        # a foreign or missing project is one 404
        for project_id in (
            world.project_a2, world.project_b1, uuid.uuid4(),
        ):
            response = client.post(
                "/api/v1/consents", headers=_auth(session_token),
                json={"project_id": str(project_id),
                      "notice_version": PRIVACY_NOTICE_VERSION})
            _assert_error_shape(
                response, status=404, code="not_found")

        # the project's existing member may consent too
        existing = _mint(world.existing_client)
        response = client.post(
            "/api/v1/consents", headers=_auth(existing),
            json={"project_id": str(world.project_a1),
                  "notice_version": PRIVACY_NOTICE_VERSION})
        assert response.status_code == 201, response.text
        with database.SessionLocal() as session:
            assert len(list(session.scalars(select(Consent)))) == 2

        # ------------------------------- the notice file itself
        notice = (ROOT / "legal" /
                  f"privacy-notice-v{PRIVACY_NOTICE_VERSION}.md")
        assert notice.is_file(), f"no privacy notice at {notice}"
        text = notice.read_text(encoding="utf-8")
        assert len(text) > 400, "the privacy notice is a stub"
        assert "@" not in text, (
            "the notice must carry no person's address")


def test_ac_6_rls_postgres(tmp_path: Path) -> None:
    """AC-6, Postgres: the policies hold the same lines as the routes.

    Through a project member's own request session: their consents are
    readable and insertable, another member's rows are invisible, and
    the invitations table stays empty for them. The catalog holds
    exactly the declared consents policies, and neither ``anon`` nor
    ``authenticated`` holds any privilege at all on the limiter's
    table.
    """
    from app.core.database import open_request_session
    from app.core.rls import consents_policies  # red-first: this order's own
    from app.models import Consent, Invitation

    if not the_bootstrap.IS_POSTGRES:
        pytest.skip("row-level security is proved on the Postgres leg")

    from sqlalchemy import create_engine, text

    client = _client()
    with _database_world(tmp_path) as world, _app_settings():
        analyst = _mint(world.analyst_a)
        invitee = uuid.uuid4()
        token = _create_invitation(
            world.project_a1, INVITEE_EMAIL,
            analyst_token=analyst, client=client)
        with _stub_confirmations({invitee: INVITEE_EMAIL}):
            response = client.post(
                "/api/v1/invitations/accept",
                json={"token": token}, headers=_auth(_mint(invitee)))
            assert response.status_code == 200, response.text

        # the client's own session: own consent insertable and
        # readable, no invitations
        with open_request_session(invitee) as session:
            assert list(session.scalars(
                select(Invitation))) == [], (
                "a project member read invitations")
            session.add(Consent(
                id=uuid.uuid4(), organisation_id=world.org_a,
                project_id=world.project_a1, user_id=invitee,
                notice_version=1))
            session.flush()
            visible = list(session.scalars(select(Consent)))
            assert [row.user_id for row in visible] == [invitee]

        # another member's consent row is invisible to them
        from app.core import database

        with database.SessionLocal() as session:
            session.add(Consent(
                id=uuid.uuid4(), organisation_id=world.org_a,
                project_id=world.project_a1,
                user_id=world.existing_client, notice_version=1))
            session.commit()
        with open_request_session(invitee) as session:
            visible = list(session.scalars(select(Consent)))
            assert [row.user_id for row in visible] == [invitee], (
                "another member's consent row leaked through")

        # the catalog holds exactly the declared policies, and no
        # client role holds any privilege on the limiter's table
        url = the_bootstrap.TEST_DATABASE_URL
        engine = create_engine(url)
        try:
            with engine.connect() as connection:
                declared = {
                    spec.name
                    for spec in consents_policies.POLICIES["consents"]}
                present = {
                    row[0] for row in connection.execute(text(
                        "SELECT policyname FROM pg_policies"
                        " WHERE schemaname = 'public'"
                        " AND tablename = 'consents'"))}
                assert present == declared, (present, declared)
                for role in ("anon", "authenticated"):
                    for privilege in (
                            "SELECT", "INSERT", "UPDATE", "DELETE",
                            "TRUNCATE", "REFERENCES"):
                        holds = connection.execute(text(
                            "SELECT has_table_privilege("
                            ":role, :table, :privilege)"),
                            {"role": role,
                             "table": "public.rate_limit_buckets",
                             "privilege": privilege}).scalar_one()
                        assert holds is False, (
                            f"{role} holds {privilege} on the"
                            " limiter's table")
        finally:
            engine.dispose()


def test_ac_2_cross_org_race_postgres(tmp_path: Path) -> None:
    """AC-2/AC-3's cross-organisation race: one subject, one door.

    The one-organisation rule alone loses a race: one subject, one
    confirmed address and two invitations — one into organisation A
    and one into organisation B — accepted at once both read "no
    active row elsewhere", both stamp, both write, and the account
    ends ambiguous and locked out of both organisations, exactly
    what correction 11 exists to prevent and what no route can
    repair. The acceptance transaction now takes a per-subject
    advisory lock before its first read, so the second acceptance
    re-reads the first's committed membership and refuses. Twenty
    rounds: never two 200s, never two active rows.
    """
    from app.core import database
    from app.models import ProjectMember

    if not the_bootstrap.IS_POSTGRES:
        pytest.skip("the advisory lock is proven on the Postgres leg")

    client = _client()
    with _database_world(tmp_path) as world, _app_settings():
        analyst = _mint(world.analyst_a)
        owner_b = _mint(world.owner_b)
        subject = uuid.uuid4()
        # one mailbox, two organisations' doors
        alpha = _create_invitation(
            world.project_a1, INVITEE_EMAIL,
            analyst_token=analyst, client=client)
        beta = _create_invitation(
            world.project_b1, INVITEE_EMAIL,
            analyst_token=owner_b, client=client)
        with _stub_confirmations({subject: INVITEE_EMAIL}) as stub:
            subject_session = _mint(subject)

            # the shared client is warmed before the threads, both
            # response paths — the 401 the error path, the 200 the
            # response model's lazy adapter — for the reason
            # test_ac_5_threads documents: a fresh application's
            # route state would surface the suite's warnings policy
            # inside the race
            warm = client.post(
                "/api/v1/invitations/accept",
                json={"token": alpha}, headers={})
            assert warm.status_code == 401, warm.text
            warm_subject = uuid.uuid4()
            stub.emails[warm_subject] = "racewarm@example.com"
            warm_token = _create_invitation(
                world.project_a2, "racewarm@example.com",
                analyst_token=analyst, client=client)
            warm = client.post(
                "/api/v1/invitations/accept",
                json={"token": warm_token},
                headers=_auth(_mint(warm_subject)))
            assert warm.status_code == 200, warm.text

            # the gate that makes the race deterministic: both
            # requests pause between their membership read and their
            # write until both have read — without the advisory lock
            # they then stamp together and the double acceptance is
            # certain; with the lock only one thread is ever between
            # the read and the write, the other waits on the lock
            # before its own read, and the gate's timeout carries the
            # first one past the wait (round 1 only: the later rounds
            # hit no gate, the repeat rule and the refusal both
            # return before the membership read)
            from app.api.v1 import invitations as invitations_module

            real_membership_allows = (
                invitations_module._membership_allows)
            read_gates = {"a": threading.Event(), "b": threading.Event()}

            def _gating_membership_allows(
                    session: object, subject: object,
                    invitation: object) -> bool:
                """The real check, then the gate between read and write.

                Args:
                    session: The service session.
                    subject: The verified subject.
                    invitation: The invitation being accepted.

                Returns:
                    The real check's verdict, unchanged.
                """
                allowed = real_membership_allows(
                    session, subject, invitation)  # type: ignore[arg-type]
                if allowed:
                    # the invitation's organisation names the door —
                    # each of the two racing requests reads its own
                    # door's rows — and no thread-local is consulted:
                    # the route runs in a pool worker whose identity
                    # the test cannot see
                    which = (
                        "a"
                        if invitation.organisation_id == world.org_a
                        else "b")
                    other = "b" if which == "a" else "a"
                    read_gates[which].set()
                    read_gates[other].wait(timeout=2.0)
                return allowed

            gate_patch = pytest.MonkeyPatch()
            gate_patch.setattr(
                invitations_module, "_membership_allows",
                _gating_membership_allows)
            outcomes: dict[str, list[int]] = {"a": [], "b": []}
            failures: list[BaseException] = []
            barrier = threading.Barrier(2)

            def _accept(which: str, token: str) -> None:
                """Ten acceptances of one door, per round."""
                try:
                    for _ in range(10):
                        barrier.wait(timeout=60)
                        outcomes[which].append(client.post(
                            "/api/v1/invitations/accept",
                            json={"token": token},
                            headers=_auth(subject_session),
                        ).status_code)
                except BaseException as error:
                    failures.append(error)

            threads = [
                threading.Thread(target=_accept, args=("a", alpha)),
                threading.Thread(target=_accept, args=("b", beta)),
            ]
            try:
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=120)
            finally:
                gate_patch.undo()
        assert not failures, failures
        assert not any(thread.is_alive() for thread in threads)

        # round by round: never both 200 — the loser's invitation
        # is refused by the re-read membership rule, not accepted
        for left, right in zip(outcomes["a"], outcomes["b"], strict=True):
            assert not (left == 200 and right == 200), (
                f"two 200s in one round: {outcomes}")
        assert set(outcomes["a"]) <= {200, 403}, outcomes["a"]
        assert set(outcomes["b"]) <= {200, 403}, outcomes["b"]

        # and the account ends in exactly one organisation: one
        # active row, not two, never ambiguous
        with database.SessionLocal() as session:
            active = list(session.scalars(
                select(ProjectMember).where(
                    ProjectMember.user_id == subject,
                    ProjectMember.status == "active")))
        assert len(active) == 1, (
            f"the racing acceptances left {len(active)} active"
            " memberships")
        assert active[0].organisation_id in (
            world.org_a, world.org_b)


def test_ac_2_accept_race_postgres(tmp_path: Path) -> None:
    """AC-2/AC-3's race: two users, one invitation, one membership.

    Postgres only (the SQLite leg proves the same statement's
    serialisation in ``test_ac_5_threads``; the conditional stamp
    under concurrency is the proof here, and the Postgres leg runs
    every test). Two verified users whose confirmed addresses both
    match race the same invitation twenty times: whatever the
    interleaving, the database ends with exactly one membership, one
    stamp and one event, at least one 200 for the winner, and nothing
    but the generic 403 for the loser.
    """
    if not the_bootstrap.IS_POSTGRES:
        pytest.skip("the acceptance race is proven on the Postgres leg")
    from app.core import database
    from app.models import Invitation, ProjectMember

    client = _client()
    with _database_world(tmp_path) as world, _app_settings():
        analyst = _mint(world.analyst_a)
        token = _create_invitation(
            world.project_a1, INVITEE_EMAIL,
            analyst_token=analyst, client=client)
        left, right = uuid.uuid4(), uuid.uuid4()
        outcomes: list[int] = []
        failures: list[BaseException] = []
        barrier = threading.Barrier(2)
        # One shared client, warmed once, for the reason
        # test_ac_5_threads documents: an application's lazily
        # initialised route state races inside pydantic when two
        # threads touch it first, and this test measures the stamp.
        # The warm-up carries no session: a 401 that consumes no
        # allowance.
        shared_client = _client()
        warm = shared_client.post(
            "/api/v1/invitations/accept", json={"token": token})
        assert warm.status_code == 401, warm.text
        assert warm.headers.get("WWW-Authenticate") == "Bearer"

        def _accept(user: uuid.UUID) -> None:
            """Ten acceptances, each released by the barrier."""
            session_token = _mint(user)
            try:
                for _ in range(10):
                    barrier.wait(timeout=60)
                    response = shared_client.post(
                        "/api/v1/invitations/accept",
                        json={"token": token},
                        headers=_auth(session_token))
                    outcomes.append(response.status_code)
            except BaseException as error:
                failures.append(error)

        with _stub_confirmations(
                {left: INVITEE_EMAIL, right: INVITEE_EMAIL}):
            threads = [
                threading.Thread(target=_accept, args=(user,))
                for user in (left, right)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=120)
        assert not failures, failures
        assert not any(thread.is_alive() for thread in threads)
        with database.SessionLocal() as session:
            members = list(session.scalars(
                select(ProjectMember).where(
                    ProjectMember.project_id == world.project_a1,
                    ProjectMember.user_id.in_((left, right)))))
            stamps = list(session.scalars(
                select(Invitation).where(
                    Invitation.accepted_at.is_not(None),
                    Invitation.organisation_id == world.org_a)))
        assert len(members) == 1, (
            f"the race left {len(members)} memberships")
        assert len(stamps) == 1, (
            f"the race left {len(stamps)} stamps")
        assert len(_audit_rows(action="invitation.accepted")) == 1, (
            "the race left more than one event")
        assert outcomes.count(200) >= 1, sorted(outcomes)
        assert set(outcomes) <= {200, 403}, sorted(outcomes)
