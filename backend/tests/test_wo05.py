"""Contract tests for WO-05, authentication and principals.

``test_ac_1`` … ``test_ac_6`` mirror the acceptance criteria of
``BUILD-ORDER.md`` §WO-05 one for one, at the exact node ids the
contract names. ``test_ac_5`` is Postgres-only (row-level security has
no SQLite equivalent, ADR-012) and skips itself on the SQLite leg,
while the Postgres leg runs everything and refuses any skip. Every test
key pair is generated in memory by ``cryptography`` — the repository
never holds a PEM, a private key or a JWT fixture string.

The application imports sit inside the test functions on purpose (the
WO-04 convention): each criterion names its own missing thing, and the
red run must show each test failing for its own reason, not the suite
dying at collection. ``jwt``, ``cryptography`` and the test client are
infrastructure, imported at module level.

The two tests at the end are the commit-before-response hotfix under
this order (2026-12-16): they call the application through the raw
ASGI interface because no in-process client can observe the order of
"committed" and "replied".

How tokens reach the app: every HTTP case builds ``create_app()`` and
overrides the ``get_jwt_verifier`` dependency with a ``JWTVerifier``
whose JWKS fetch is an in-memory stub — the suite never opens a socket.
The database for the principal tests is the suite's own guarded URL on
the Postgres leg and a throwaway file on SQLite, prepared and purged by
``_database_world`` so the shared leg database ends with zero rows.
"""

from __future__ import annotations

import ast
import base64
import dataclasses
import json
import textwrap
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import conftest as the_bootstrap
import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
API_DIR = BACKEND / "app" / "api"

# The fixture Supabase project. The URL is never contacted: every
# verifier the tests build carries an in-memory JWKS stub.
SUPABASE_URL = "https://portal-wo05-test.supabase.co"
JWKS_URL = f"{SUPABASE_URL}/auth/v1/.well-known/jwks.json"
ISSUER = f"{SUPABASE_URL}/auth/v1"
AUDIENCE = "authenticated"
_NOW = int(time.time())


# --------------------------------------------------------------------------
# Key pairs and token minting, all in memory
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _SigningKey:
    """One test signing key: its id, private key and public JWK."""

    kid: str
    alg: str
    private: Any
    jwk: dict[str, Any]


_P256 = ec.SECP256R1()


def _ec_key(
    kid: str, curve: ec.EllipticCurve = _P256, alg: str = "ES256",
) -> _SigningKey:
    """Return a fresh EC signing key pair as a JWKS entry would carry it."""
    private = ec.generate_private_key(curve)
    jwk = pyjwt.algorithms.ECAlgorithm.to_jwk(private.public_key(), as_dict=True)
    jwk.update({"kid": kid, "alg": alg, "use": "sig"})
    return _SigningKey(kid, alg, private, jwk)


def _rsa_key(kid: str) -> _SigningKey:
    """Return a fresh RSA signing key pair as a JWKS entry would carry it."""
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = pyjwt.algorithms.RSAAlgorithm.to_jwk(private.public_key(), as_dict=True)
    jwk.update({"kid": kid, "alg": "RS256", "use": "sig"})
    return _SigningKey(kid, "RS256", private, jwk)


# One pair of each family, plus two more for rotation and forgery. The
# attacker's key (``_FORGERY``) is a perfectly valid EC key that is
# simply not in the JWKS under the kid it claims.
_EC_KEY = _ec_key("test-ec-1")
_RSA_KEY = _rsa_key("test-rsa-1")
_ROTATED_KEY = _ec_key("test-ec-2")
_FORGERY_KEY = _ec_key("forged-key")
_ES384_KEY = _ec_key("test-es384", curve=ec.SECP384R1(), alg="ES384")


def _mint(
    key: _SigningKey,
    *,
    sub: str | None = None,
    exp: int | None = _NOW + 3600,
    nbf: int | None = None,
    iss: str = ISSUER,
    aud: str | list[str] = AUDIENCE,
    headers: dict[str, Any] | None = None,
    claims: dict[str, Any] | None = None,
) -> str:
    """Return one signed access token with Supabase-shaped claims.

    Args:
        key: The signing key; its kid rides the header unless *headers*
            overrides it.
        sub: The subject claim; a fresh uuid by default.
        exp: Expiry; a future hour by default, ``None`` to omit.
        nbf: Not-before; omitted by default, a future value mints an
            immature token.
        iss: Issuer claim.
        aud: Audience claim, or a list to mint the multi-audience form.
        headers: Extra header fields; ``{"kid": ...}`` to override the
            key's own kid.
        claims: Extra payload claims, merged last.

    Returns:
        The compact JWT string.
    """
    payload: dict[str, Any] = {
        "iat": _NOW,
        # Supabase access tokens carry the Postgres role claim; the
        # application must ignore it for authorization (AC-2).
        "role": "authenticated",
    }
    if sub:
        payload["sub"] = sub
    elif sub is None:
        payload["sub"] = str(uuid.uuid4())
    # sub == "" is the deliberately-missing-subject case: omitted
    if iss:
        payload["iss"] = iss
    if aud is not None and aud != "":
        payload["aud"] = aud
    if exp is not None:
        payload["exp"] = exp
    if nbf is not None:
        payload["nbf"] = nbf
    if claims:
        payload.update(claims)
    token_headers = {"kid": key.kid}
    if headers is not None:
        token_headers.update(headers)
    return pyjwt.encode(payload, key.private, algorithm=key.alg, headers=token_headers)


def _alg_none_token(*, with_signature: bool = False) -> str:
    """Return an unsigned ``alg=none`` token, hand-assembled.

    PyJWT refuses to mint ``alg=none`` or to sign HMAC with a public
    key, so both attacker shapes are built by hand — exactly what an
    attacker without the library's guardrails produces.
    """
    def _segment(segment: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(
            json.dumps(segment).encode()
        ).rstrip(b"=").decode()

    token = (
        _segment({"alg": "none", "kid": _EC_KEY.kid, "typ": "JWT"})
        + "."
        + _segment({
            "sub": str(uuid.uuid4()), "iss": ISSUER, "aud": AUDIENCE,
            "exp": _NOW + 3600,
        })
        + "."
    )
    if with_signature:
        token += _segment({"attacker": "signature-bytes"}).replace(".", "")
    return token


def _confusion_token() -> str:
    """Return an algorithm-confusion token: HS256 over the public JWK bytes.

    The HMAC secret is the raw public-key material of the JWKS entry the
    token's ``kid`` names — the OWASP key-confusion attack. PyJWT 2.15
    refuses PEM bytes as an HMAC secret on encode, so the attacker uses
    the raw coordinate bytes instead.
    """
    secret = base64.urlsafe_b64decode(
        _EC_KEY.jwk["x"] + "=="
    ) + base64.urlsafe_b64decode(_EC_KEY.jwk["y"] + "==")
    return pyjwt.encode(
        {
            "sub": str(uuid.uuid4()), "iss": ISSUER, "aud": AUDIENCE,
            "exp": _NOW + 3600,
        },
        secret,
        algorithm="HS256",
        headers={"kid": _EC_KEY.kid},
    )


class _StubJwks:
    """An in-memory JWKS fetcher that counts every call it receives."""

    def __init__(self, *keysets: tuple[_SigningKey, ...]) -> None:
        """Serve each keyset in turn, the last one forever after.

        Args:
            keysets: The key sets to serve, one per fetch, in order.
        """
        self._keysets = [
            {"keys": [key.jwk for key in keyset]} for keyset in keysets
        ] or [{"keys": []}]
        self._served = 0
        self.calls = 0
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> dict[str, Any]:
        """Return the next JWKS document, recording the call.

        Args:
            url: The JWKS URL the caller believes it is fetching.
            timeout: The fetch timeout in seconds.

        Returns:
            The JSON Web Key Set document as a dict.
        """
        self.calls += 1
        self.urls.append(url)
        document = self._keysets[min(self._served, len(self._keysets) - 1)]
        self._served += 1
        return document


def _verifier(
    stub: _StubJwks | None = None,
    *,
    url: str | None = SUPABASE_URL,
    **cache_kwargs: object,
) -> object:
    """Return a ``JWTVerifier`` wired to an in-memory JWKS stub."""
    from app.core.security import JWTVerifier

    return JWTVerifier(url, fetch=(stub or _StubJwks((_EC_KEY,))), **cache_kwargs)


def _http_client(verifier: object) -> TestClient:
    """Return a client for the factory app with one verifier injected.

    The dependency override is the seam the whole suite uses: the app's
    own verifier provider (settings-driven, network-fetching) is built
    only in the one provider test that proves it fails closed.
    """
    from app.auth import dependencies
    from app.main import create_app

    application = create_app()
    application.dependency_overrides[
        dependencies.get_jwt_verifier] = lambda: verifier
    return TestClient(application, raise_server_exceptions=False)


def _dependency_client(verifier: object) -> tuple[TestClient, FastAPI]:
    """Return a client plus its app, for routes registered by a test."""
    from app.auth import dependencies
    from app.main import create_app

    application = create_app()
    application.dependency_overrides[
        dependencies.get_jwt_verifier] = lambda: verifier
    return TestClient(application, raise_server_exceptions=False), application


def _assert_error_shape(
    response: object,
    *,
    status: int,
    code: str,
    www_authenticate: str | None = None,
) -> dict[str, Any]:
    """Assert one response is the WO-02 error shape with the given code.

    Args:
        response: The ``TestClient`` response to judge.
        status: The exact status code expected.
        code: The machine error code expected in the body.
        www_authenticate: When given, the exact ``WWW-Authenticate``
            value the response must carry (a 401 always carries it).

    Returns:
        The parsed JSON body, for further assertions.
    """
    assert response.status_code == status, (
        f"expected {status}, got {response.status_code}: {response.text}"
    )
    body = response.json()
    assert sorted(body) == ["error", "request_id"], body
    assert sorted(body["error"]) == ["code", "message"], body
    assert body["error"]["code"] == code, body
    assert body["request_id"] == response.headers["X-Request-Id"]
    if www_authenticate is not None:
        assert response.headers.get("WWW-Authenticate") == www_authenticate
    return body


def _auth(token: str) -> dict[str, str]:
    """Return the Authorization header carrying *token*."""
    return {"Authorization": f"Bearer {token}"}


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
    suspended_org_a: uuid.UUID
    owner_b: uuid.UUID
    client_a: uuid.UUID
    client_b: uuid.UUID
    project_a1: uuid.UUID
    project_a2: uuid.UUID
    project_b1: uuid.UUID
    client_user_a1: uuid.UUID
    suspended_client_a1: uuid.UUID
    client_user_b1: uuid.UUID
    outsider: uuid.UUID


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
        suspended_org_a=uuid.uuid4(), owner_b=uuid.uuid4(),
        client_a=uuid.uuid4(), client_b=uuid.uuid4(),
        project_a1=uuid.uuid4(), project_a2=uuid.uuid4(),
        project_b1=uuid.uuid4(),
        client_user_a1=uuid.uuid4(), suspended_client_a1=uuid.uuid4(),
        client_user_b1=uuid.uuid4(),
        outsider=uuid.uuid4(),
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
            (world.suspended_org_a, "viewer", "suspended"),
        ):
            session.add(OrgMember(
                id=uuid.uuid4(), organisation_id=world.org_a,
                user_id=user, role=role, status=status))
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=world.org_b,
            user_id=world.owner_b, role="owner"))
        session.add(Client(
            id=world.client_a, organisation_id=world.org_a, name="Alpha client"))
        session.add(Client(
            id=world.client_b, organisation_id=world.org_b, name="Beta client"))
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
        session.commit()
    return world


def _purge_world(world: _World) -> None:
    """Delete everything the world seeded, and prove nothing remains.

    ORM statements, not raw SQL: the purge must run on both dialects,
    and SQLite has no ``public.`` schema prefix.
    """
    from audit_scratch import purge_audit_events
    from sqlalchemy import delete, func, select

    from app.core import database
    from app.models import (
        AuditEvent,
        Client,
        Organisation,
        OrgMember,
        Project,
        ProjectMember,
    )

    purge_audit_events(delete(AuditEvent).where(
        AuditEvent.organisation_id.in_((world.org_a, world.org_b))))
    with database.SessionLocal() as session:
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
        # the shared leg database ends empty, not merely our rows gone
        for model in (Organisation, OrgMember, Client, Project,
                      ProjectMember, AuditEvent):
            remaining = session.execute(
                select(func.count()).select_from(model)
            ).scalar_one()
            assert remaining == 0, (
                f"{model.__tablename__} still holds {remaining} row(s)"
                " after cleanup"
            )


@contextmanager
def _database_world(tmp_path: Path) -> Iterator[_World]:
    """Prepare the database, seed the world, and leave nothing behind.

    On the Postgres leg this is the suite's own guarded database,
    migrated to head; on SQLite a throwaway file under *tmp_path*. The
    process engine is pointed at it, and pointed back at the suite's
    URL in the finally block whatever happened.
    """
    from alembic import command
    from app.core import database
    from app.models import Base

    url = (
        the_bootstrap.TEST_DATABASE_URL
        if the_bootstrap.IS_POSTGRES
        else f"sqlite:///{tmp_path / 'wo05_world.db'}"
    )
    database.configure_database(url)
    if the_bootstrap.IS_POSTGRES:
        command.upgrade(_alembic_config(url), "head")
    else:
        Base.metadata.create_all(database.get_engine())
    world = _seed_world()
    try:
        yield world
    finally:
        _purge_world(world)
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)


@contextmanager
def _empty_database(tmp_path: Path) -> Iterator[None]:
    """Prepare an empty database: tables, no rows.

    The database a valid token resolves against when the caller belongs
    to nothing — the ``not_a_member`` world.
    """
    from alembic import command
    from app.core import database
    from app.models import Base

    url = (
        the_bootstrap.TEST_DATABASE_URL
        if the_bootstrap.IS_POSTGRES
        else f"sqlite:///{tmp_path / 'wo05_empty.db'}"
    )
    database.configure_database(url)
    if the_bootstrap.IS_POSTGRES:
        command.upgrade(_alembic_config(url), "head")
    else:
        Base.metadata.create_all(database.get_engine())
    try:
        yield
    finally:
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)


def _token_for(key: _SigningKey, subject: uuid.UUID) -> str:
    """Return a valid token for *subject*, with forged-looking claims."""
    return _mint(
        key,
        sub=str(subject),
        claims={
            # Supabase users can edit these; a principal that believed
            # them would be a privilege escalation (AC-2).
            "user_metadata": {"role": "owner", "organisation_id": "forged"},
            "app_metadata": {"role": "owner"},
            "email": "member@example.test",
        },
    )


# --------------------------------------------------------------------------
# AC-1 — tokens are verified, never merely decoded
# --------------------------------------------------------------------------


def test_ac_1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-1: the full forgery battery, plus the JWKS cache lifecycle.

    Every malformed or forged token answers 401 with
    ``WWW-Authenticate: Bearer`` in the WO-02 JSON shape; a valid token
    whose claims lie about membership is 403 ``not_a_member``. The JWKS
    cache never floods (an unknown-``kid`` storm triggers at most one
    refresh attempt inside the cooldown window), rotates after the
    cooldown, re-fetches on TTL expiry once the cooldown allows it,
    and keeps serving cached keys through a fetch outage. A small
    clock skew against the issuer's ``iat``/``nbf`` is tolerated, and
    an unset, plain-HTTP or unparseable project URL fails closed
    without decoding anything.
    """
    from app.core.security import (
        JwksUnavailableError,
        JWTVerifier,
        TokenVerificationError,
        VerifierConfigurationError,
    )

    stub = _StubJwks((_EC_KEY, _RSA_KEY))
    verifier = JWTVerifier(SUPABASE_URL, fetch=stub)
    client = _http_client(verifier)

    rejected: list[tuple[str, str, dict[str, str]]] = [
        ("no Authorization header", "", {}),
        ("non-Bearer scheme", "Basic Zm9vOmJhcg==", {}),
        ("Bearer with no token", "Bearer", {}),
        ("Bearer with empty token", "Bearer ", {}),
        ("not a JWT at all", "Bearer not-a-jwt", {}),
        ("expired token", "Bearer " + _mint(_EC_KEY, exp=_NOW - 60), {}),
        ("future nbf", "Bearer " + _mint(_EC_KEY, nbf=_NOW + 600), {}),
        ("wrong issuer", "Bearer " + _mint(_EC_KEY, iss="https://evil.example/auth/v1"), {}),
        ("wrong audience", "Bearer " + _mint(_EC_KEY, aud="anon"), {}),
        ("audience as a list", "Bearer " + _mint(_EC_KEY, aud=[AUDIENCE, "other"]), {}),
        ("missing exp", "Bearer " + _mint(_EC_KEY, exp=None), {}),
        ("missing iss", "Bearer " + _mint(_EC_KEY, iss=""), {}),
        ("missing aud", "Bearer " + _mint(_EC_KEY, aud=None), {}),
        ("missing sub", "Bearer " + _mint(_EC_KEY, sub=""), {}),
        ("non-UUID sub", "Bearer " + _mint(_EC_KEY, sub="not-a-uuid"), {}),
        ("unknown kid", "Bearer " + _mint(_EC_KEY, headers={"kid": "no-such-key"}), {}),
        ("missing kid", "Bearer " + _mint(_EC_KEY, headers={"kid": ""}), {}),
        ("wrong key under a known kid", "Bearer " + _mint(
            _FORGERY_KEY, headers={"kid": _EC_KEY.kid}), {}),
        ("ES256 token against the RSA kid", "Bearer " + _mint(
            _RSA_KEY, headers={"kid": _EC_KEY.kid}), {}),
        ("RSA key swapped for EC kid", "Bearer " + _mint(
            _EC_KEY, headers={"kid": _RSA_KEY.kid}), {}),
        ("alg=none, empty signature", "Bearer " + _alg_none_token(), {}),
        ("alg=none, non-empty signature", "Bearer " + _alg_none_token(
            with_signature=True), {}),
        ("algorithm confusion, HS256 over public JWK bytes",
         "Bearer " + _confusion_token(), {}),
    ]
    for _label, header_value, extra in rejected:
        headers = dict(extra)
        if header_value:
            headers["Authorization"] = header_value
        response = client.get("/api/v1/auth/me", headers=headers)
        _assert_error_shape(
            response, status=401, code="unauthorized",
            www_authenticate="Bearer")

    # an asymmetric algorithm outside the allowlist is refused before
    # the JWKS is even consulted
    es384_stub = _StubJwks((_EC_KEY,))
    es384_client = _http_client(JWTVerifier(SUPABASE_URL, fetch=es384_stub))
    response = es384_client.get(
        "/api/v1/auth/me",
        headers=_auth(_mint(_ES384_KEY, headers={"kid": _EC_KEY.kid})),
    )
    _assert_error_shape(response, status=401, code="unauthorized",
                        www_authenticate="Bearer")
    assert es384_stub.calls == 0, "an out-of-allowlist algorithm fetched the JWKS"

    # the stub saw exactly the documented endpoint, over HTTPS
    assert stub.urls and set(stub.urls) == {JWKS_URL}

    # a small clock skew against the issuer's iat/nbf is tolerated:
    # Supabase signs iat = now on every access token, and a host a few
    # seconds behind the issuer must not refuse fresh logins
    skew_subject = uuid.uuid4()
    skewed = _mint(
        _EC_KEY, sub=str(skew_subject),
        claims={"iat": _NOW + 10, "nbf": _NOW + 10})
    assert verifier.verify_access_token(skewed) == skew_subject

    # a genuine token whose claims lie about membership: verified, then
    # refused as a non-member — the claims decide nothing (AC-2's seam)
    with _empty_database(tmp_path):
        response = client.get(
            "/api/v1/auth/me",
            headers=_auth(_mint(
                _EC_KEY,
                claims={
                    "user_metadata": {"role": "owner"},
                    "app_metadata": {"role": "owner", "organisation_id": "x"},
                    "role": "authenticated",
                },
            )),
        )
        _assert_error_shape(response, status=403, code="not_a_member")

    # the settings-driven provider itself: the environment is pinned
    # empty for this block (a developer's shell may export the
    # variable), so the app's own verifier is the unset one and an
    # unoverridden app fails closed the same way — with the settings
    # and verifier caches cleared and restored around it
    from app.auth import dependencies as app_dependencies
    from app.core.config import get_settings
    from app.main import create_app as factory_create_app

    monkeypatch.delenv("PORTAL_SUPABASE_URL", raising=False)
    get_settings.cache_clear()
    app_dependencies.reset_jwt_verifier()
    try:
        provider_verifier = app_dependencies.get_jwt_verifier()
        assert provider_verifier.configured is False
        with pytest.raises(VerifierConfigurationError):
            provider_verifier.verify_access_token(_mint(_EC_KEY))
        response = TestClient(
            factory_create_app(), raise_server_exceptions=False).get(
            "/api/v1/auth/me", headers=_auth("any.token"))
        _assert_error_shape(
            response, status=503, code="service_unavailable")
    finally:
        get_settings.cache_clear()
        app_dependencies.reset_jwt_verifier()

    # --- fail closed on misconfiguration, without decoding anything ---
    calls_before = stub.calls
    unset = JWTVerifier(None, fetch=stub)
    plaintext = JWTVerifier("http://plain.example", fetch=stub)
    malformed_url = JWTVerifier("https://[typo", fetch=stub)
    for bad in (unset, plaintext, malformed_url):
        assert bad.configured is False
        with pytest.raises(VerifierConfigurationError):
            bad.verify_access_token(_mint(_EC_KEY))
    assert stub.calls == calls_before, (
        "a misconfigured verifier still fetched a JWKS"
    )
    response = _http_client(unset).get("/api/v1/auth/me", headers=_auth("x.y.z"))
    _assert_error_shape(response, status=503, code="service_unavailable")
    response = _http_client(plaintext).get("/api/v1/auth/me", headers=_auth("x.y.z"))
    _assert_error_shape(response, status=503, code="service_unavailable")

    # a fetch that fails is an outage, not a client fault: 503, no fetch loop
    class _BrokenFetch:
        """A fetcher that always fails and counts its attempts."""

        calls = 0

        def __call__(self, url: str, timeout: float) -> dict[str, Any]:
            _BrokenFetch.calls += 1
            raise OSError("connection refused")

    _broken_fetch = _BrokenFetch()

    outage = JWTVerifier(SUPABASE_URL, fetch=_broken_fetch)
    with pytest.raises(JwksUnavailableError):
        outage.verify_access_token(_mint(_EC_KEY))
    response = _http_client(outage).get("/api/v1/auth/me", headers=_auth(_mint(_EC_KEY)))
    _assert_error_shape(response, status=503, code="service_unavailable")
    # and the cooldown holds for the outage too: the request above
    # made no second attempt (round-1 review finding 2)
    assert _broken_fetch.calls == 1, (
        "the outage re-attempted the fetch within the cooldown window"
    )

    # --- the cache lifecycle: flood, rotation, expiry ---------------
    # an unknown-kid storm refreshes at most once inside the cooldown
    flood_stub = _StubJwks((_EC_KEY,))
    flood = JWTVerifier(SUPABASE_URL, fetch=flood_stub)
    for index in range(5):
        with pytest.raises(TokenVerificationError):
            flood.verify_access_token(
                _mint(_EC_KEY, headers={"kid": f"bogus-{index}"}))
    assert flood_stub.calls == 1, (
        f"the unknown-kid storm fetched the JWKS {flood_stub.calls} times"
    )

    # after the cooldown a rotated key set is picked up and verifies
    rotation_stub = _StubJwks((_EC_KEY,), (_ROTATED_KEY,))
    rotation = JWTVerifier(
        SUPABASE_URL, fetch=rotation_stub, refresh_cooldown=0.0)
    subject = uuid.uuid4()
    rotated_token = _mint(_ROTATED_KEY, sub=str(subject))
    # the first attempt still sees the old set: the new kid is unknown
    with pytest.raises(TokenVerificationError):
        rotation.verify_access_token(rotated_token)
    # the next one, past the cooldown, fetches the rotated set
    assert rotation.verify_access_token(rotated_token) == subject
    # and the retired kid no longer verifies once the set rotated on
    with pytest.raises(TokenVerificationError):
        rotation.verify_access_token(_mint(_EC_KEY))
    assert rotation_stub.calls >= 2, "rotation never re-fetched the JWKS"

    # a fresh cache serves repeated lookups from memory
    ttl_stub = _StubJwks((_EC_KEY,))
    ttl_verifier = JWTVerifier(SUPABASE_URL, fetch=ttl_stub)
    pinned = uuid.uuid4()
    good = _mint(_EC_KEY, sub=str(pinned))
    ttl_verifier.verify_access_token(good)
    ttl_verifier.verify_access_token(good)
    assert ttl_stub.calls == 1, "a fresh cache re-fetched for a known kid"

    # a stale set keeps serving known keys through the cooldown, and
    # an expired TTL forces one attempt per lookup once it allows them
    stale = JWTVerifier(SUPABASE_URL, fetch=ttl_stub, cache_ttl=0.0)
    assert stale.verify_access_token(good) == pinned  # a cold cache fetches
    assert stale.verify_access_token(good) == pinned  # a stale one serves on
    assert ttl_stub.calls == 2, (
        "a stale set re-attempted the fetch inside the cooldown"
    )
    forced = JWTVerifier(
        SUPABASE_URL, fetch=ttl_stub, cache_ttl=0.0, refresh_cooldown=0.0)
    forced.verify_access_token(good)
    forced.verify_access_token(good)
    assert ttl_stub.calls == 4, "an expired cache did not re-fetch"

    # reset clears the cache: the next verification fetches again
    ttl_verifier.reset()
    ttl_verifier.verify_access_token(good)
    assert ttl_stub.calls == 5

    # an outage over a stale set: at most one fetch attempt per
    # cooldown window, and the cached keys keep authenticating — a
    # brief outage does not 503 everyone out (round-1 review finding 2)
    outage_calls = {"n": 0}

    def _dying_fetch(url: str, timeout: float) -> dict[str, Any]:
        outage_calls["n"] += 1
        if outage_calls["n"] == 1:
            return {"keys": [_EC_KEY.jwk]}
        raise OSError("connection refused")

    dying = JWTVerifier(SUPABASE_URL, fetch=_dying_fetch, cache_ttl=0.0)
    survivor = uuid.uuid4()
    survivor_token = _mint(_EC_KEY, sub=str(survivor))
    assert dying.verify_access_token(survivor_token) == survivor
    with _empty_database(tmp_path):
        outage_client = _http_client(dying)
        for _ in range(10):
            # not_a_member, never 503: verification succeeded on the
            # cached key while the endpoint was down
            response = outage_client.get(
                "/api/v1/auth/me", headers=_auth(survivor_token))
            _assert_error_shape(
                response, status=403, code="not_a_member")
    assert outage_calls["n"] == 1, (
        f"the outage made {outage_calls['n']} fetch attempt(s) for 11"
        " lookups"
    )
    assert dying.verify_access_token(survivor_token) == survivor


# --------------------------------------------------------------------------
# AC-2 — principals come from membership rows, never from claims
# --------------------------------------------------------------------------


def test_ac_2(tmp_path: Path) -> None:
    """AC-2: resolution from ``org_members`` and ``project_members``.

    Each organisation role resolves to an ``OrgPrincipal``; a client
    resolves to a ``ProjectPrincipal`` over exactly their projects; a
    token with no active membership — the outsider, the suspended org
    member, the suspended project member — resolves to nothing and the
    route answers 403 ``not_a_member``. Editable claims never influence
    the outcome, and a user active in two organisations is refused as
    ambiguous rather than guessed.
    """
    from app.auth.principals import (
        AmbiguousMembershipError,
        OrgPrincipal,
        ProjectPrincipal,
        resolve_principal,
    )
    from app.core import database

    with _database_world(tmp_path) as world:
        # every organisation role resolves, with the role from the row
        for user, role in (
            (world.owner_a, "owner"), (world.admin_a, "admin"),
            (world.analyst_a, "analyst"), (world.viewer_a, "viewer"),
        ):
            principal = resolve_principal(user)
            assert isinstance(principal, OrgPrincipal), (
                f"{role} did not resolve to an OrgPrincipal: {principal!r}"
            )
            assert principal.user_id == user
            assert principal.organisation_id == world.org_a
            assert principal.role == role

        # a client resolves over exactly their project, in their org
        client_principal = resolve_principal(world.client_user_a1)
        assert isinstance(client_principal, ProjectPrincipal)
        assert client_principal.user_id == world.client_user_a1
        assert client_principal.organisation_id == world.org_a
        assert client_principal.project_ids == frozenset({world.project_a1})
        assert client_principal.role == "client"

        # no membership at all, suspended org member, suspended project
        # member: nothing, on both the resolver and the route
        client = _http_client(_verifier())
        for nobody in (
            world.outsider, world.suspended_org_a, world.suspended_client_a1,
        ):
            assert resolve_principal(nobody) is None, (
                f"{nobody} resolved to a principal from no active membership"
            )
            response = client.get("/api/v1/auth/me", headers=_auth(
                _token_for(_EC_KEY, nobody)))
            _assert_error_shape(response, status=403, code="not_a_member")

        # /me reports the database truth for an organisation member and
        # for a client — never the claims (which all say "owner")
        response = client.get("/api/v1/auth/me", headers=_auth(
            _token_for(_EC_KEY, world.owner_a)))
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["user_id"] == str(world.owner_a)
        assert body["kind"] == "org_member"
        assert body["role"] == "owner"
        assert body["organisation_id"] == str(world.org_a)

        response = client.get("/api/v1/auth/me", headers=_auth(
            _token_for(_EC_KEY, world.client_user_a1)))
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["user_id"] == str(world.client_user_a1)
        assert body["kind"] == "project_member"
        assert body["role"] == "client"
        assert body["organisation_id"] == str(world.org_a)
        assert body["project_ids"] == [str(world.project_a1)]

        # a user active in two organisations is refused, never guessed:
        # the resolver raises and the route answers 403
        drifter = uuid.uuid4()
        from app.models import OrgMember

        with database.SessionLocal() as session:
            session.add(OrgMember(
                id=uuid.uuid4(), organisation_id=world.org_a,
                user_id=drifter, role="viewer"))
            session.add(OrgMember(
                id=uuid.uuid4(), organisation_id=world.org_b,
                user_id=drifter, role="viewer"))
            session.commit()
        try:
            with pytest.raises(AmbiguousMembershipError):
                resolve_principal(drifter)
            response = client.get("/api/v1/auth/me", headers=_auth(
                _token_for(_EC_KEY, drifter)))
            _assert_error_shape(response, status=403, code="forbidden")
        finally:
            from sqlalchemy import delete

            with database.SessionLocal() as session:
                session.execute(delete(OrgMember).where(
                    OrgMember.user_id == drifter))
                session.commit()

        # the same ambiguity across the two tables — an org row in A
        # and a project row in B — is refused too, not resolved as an
        # unambiguous organisation member of A (round-1 review
        # finding 1): every route 403s and B's project is unreachable
        from app.auth.principals import may_access_project
        from app.models import ProjectMember

        mixed = uuid.uuid4()
        with database.SessionLocal() as session:
            session.add(OrgMember(
                id=uuid.uuid4(), organisation_id=world.org_a,
                user_id=mixed, role="viewer"))
            session.add(ProjectMember(
                id=uuid.uuid4(), organisation_id=world.org_b,
                project_id=world.project_b1, user_id=mixed))
            session.commit()
        try:
            with pytest.raises(AmbiguousMembershipError):
                resolve_principal(mixed)
            assert may_access_project(mixed, world.project_b1) is False, (
                "a stray project row admitted a cross-organisation"
                " project"
            )
            assert may_access_project(mixed, world.project_a1) is False, (
                "an ambiguous account was admitted through one of its"
                " organisations"
            )
            for path in (
                "/api/v1/auth/me", "/api/v1/projects",
                f"/api/v1/projects/{world.project_b1}",
                f"/api/v1/projects/{world.project_a1}",
                "/api/v1/organisation",
            ):
                response = client.get(
                    path, headers=_auth(_token_for(_EC_KEY, mixed)))
                _assert_error_shape(
                    response, status=403, code="forbidden")
        finally:
            from sqlalchemy import delete

            with database.SessionLocal() as session:
                session.execute(delete(OrgMember).where(
                    OrgMember.user_id == mixed))
                session.execute(delete(ProjectMember).where(
                    ProjectMember.user_id == mixed))
                session.commit()


# --------------------------------------------------------------------------
# AC-3 — fail-closed dependencies, one branch per test
# --------------------------------------------------------------------------


def test_ac_3(tmp_path: Path) -> None:
    """AC-3: every branch of every principal dependency.

    ``require_org_member(*roles)`` admits any active organisation role
    when *roles* is empty and exactly those roles when it is not;
    ``require_org_admin`` admits owner and admin only; both reject a
    missing, invalid or membership-less caller with 401/403 and a
    project-only principal with 403 ``forbidden``.
    ``require_project_member(project_id)`` admits a project member on
    their own project and an organisation member on their
    organisation's project, and answers 404 — never 403 — for a sibling
    project, another organisation's project and a project id that does
    not exist, so project ids are not enumerable.
    """
    from app.auth import dependencies

    client, application = _dependency_client(_verifier())

    # Default-value Depends, not Annotated: this module evaluates
    # annotations lazily, and the names inside a test function cannot
    # be resolved from module globals — the default value carries the
    # dependency itself and needs no resolution.
    @application.get("/t/org-any")
    def org_any(
        principal: object = Depends(
            dependencies.require_org_member()),
    ) -> dict[str, str]:
        """Admit any active organisation member."""
        return {"kind": type(principal).__name__}

    @application.get("/t/org-owner")
    def org_owner(
        principal: object = Depends(
            dependencies.require_org_member("owner")),
    ) -> dict[str, str]:
        """Admit owners only."""
        return {"role": getattr(principal, "role", "")}

    @application.get("/t/org-admin")
    def org_admin(
        principal: object = Depends(
            dependencies.require_org_admin),
    ) -> dict[str, str]:
        """Admit owners and admins only."""
        return {"role": getattr(principal, "role", "")}

    @application.get("/t/project/{project_id}")
    def project_route(
        project_id: uuid.UUID,
        principal: object = Depends(
            dependencies.require_project_member),
    ) -> dict[str, str]:
        """Admit exactly this project's members."""
        return {"kind": type(principal).__name__}

    with _database_world(tmp_path) as world:
        tokens = {
            user: _token_for(_EC_KEY, user)
            for user in (
                world.owner_a, world.admin_a, world.analyst_a,
                world.viewer_a, world.suspended_org_a, world.owner_b,
                world.client_user_a1, world.suspended_client_a1,
                world.outsider,
            )
        }

        # require_org_member(): the 401 branches
        for _label, headers in (
            ("no token", {}),
            ("malformed token", {"Authorization": "Bearer garbage"}),
            ("expired token", {"Authorization": "Bearer " + _mint(
                _EC_KEY, sub=str(world.owner_a), exp=_NOW - 120)}),
        ):
            for path in ("/t/org-any", "/t/org-owner", "/t/org-admin"):
                response = client.get(path, headers=headers)
                _assert_error_shape(
                    response, status=401, code="unauthorized",
                    www_authenticate="Bearer")

        # require_org_member(): no membership and suspended -> 403
        for user in (world.outsider, world.suspended_org_a):
            response = client.get("/t/org-any", headers=_auth(tokens[user]))
            _assert_error_shape(response, status=403, code="not_a_member")

        # require_org_member(): a client is not an organisation member
        response = client.get(
            "/t/org-any", headers=_auth(tokens[world.client_user_a1]))
        _assert_error_shape(response, status=403, code="forbidden")

        # require_org_member(): every role passes the unfiltered form
        for user in (world.owner_a, world.admin_a, world.analyst_a,
                     world.viewer_a):
            response = client.get("/t/org-any", headers=_auth(tokens[user]))
            assert response.status_code == 200, (
                f"org member {user} rejected by require_org_member():"
                f" {response.text}"
            )

        # require_org_member("owner"): the role gate
        response = client.get("/t/org-owner", headers=_auth(tokens[world.owner_a]))
        assert response.status_code == 200
        for user in (world.admin_a, world.analyst_a, world.viewer_a):
            response = client.get("/t/org-owner", headers=_auth(tokens[user]))
            _assert_error_shape(response, status=403, code="forbidden")

        # require_org_admin: owner and admin pass, analyst and viewer do not
        for user in (world.owner_a, world.admin_a):
            response = client.get("/t/org-admin", headers=_auth(tokens[user]))
            assert response.status_code == 200, response.text
            assert response.json()["role"] in ("owner", "admin")
        for user in (world.analyst_a, world.viewer_a):
            response = client.get("/t/org-admin", headers=_auth(tokens[user]))
            _assert_error_shape(response, status=403, code="forbidden")

        # require_project_member(project_id): the 401 and 403 branches
        for headers in ({}, {"Authorization": "Bearer garbage"}):
            response = client.get(f"/t/project/{world.project_a1}", headers=headers)
            _assert_error_shape(
                response, status=401, code="unauthorized",
                www_authenticate="Bearer")
        for user in (world.outsider, world.suspended_client_a1,
                     world.suspended_org_a):
            response = client.get(
                f"/t/project/{world.project_a1}", headers=_auth(tokens[user]))
            _assert_error_shape(response, status=403, code="not_a_member")

        # the client on their own project, and only on it
        response = client.get(
            f"/t/project/{world.project_a1}",
            headers=_auth(tokens[world.client_user_a1]))
        assert response.status_code == 200, response.text
        for foreign in (world.project_a2, world.project_b1, uuid.uuid4()):
            response = client.get(
                f"/t/project/{foreign}",
                headers=_auth(tokens[world.client_user_a1]))
            _assert_error_shape(response, status=404, code="not_found")

        # an organisation member reaches their organisation's projects…
        for user in (world.owner_a, world.admin_a, world.analyst_a,
                     world.viewer_a):
            response = client.get(
                f"/t/project/{world.project_a1}", headers=_auth(tokens[user]))
            assert response.status_code == 200, response.text
            # …and never another organisation's, nor a missing id
            response = client.get(
                f"/t/project/{world.project_b1}", headers=_auth(tokens[user]))
            _assert_error_shape(response, status=404, code="not_found")
            response = client.get(
                f"/t/project/{uuid.uuid4()}", headers=_auth(tokens[user]))
            _assert_error_shape(response, status=404, code="not_found")

        # the registered route carries the same guard, on both legs —
        # the dependency, not row-level security, is what makes the
        # detail route's 404s portable
        response = client.get(
            f"/api/v1/projects/{world.project_a1}",
            headers=_auth(tokens[world.client_user_a1]))
        assert response.status_code == 200, response.text
        for foreign in (world.project_a2, world.project_b1, uuid.uuid4()):
            response = client.get(
                f"/api/v1/projects/{foreign}",
                headers=_auth(tokens[world.client_user_a1]))
            _assert_error_shape(response, status=404, code="not_found")


# --------------------------------------------------------------------------
# AC-4 — identity only from the principal dependencies
# --------------------------------------------------------------------------

# Headers no route may ever read for identity (case-insensitive).
_FORBIDDEN_HEADER_PATTERN = "x-"
_FORBIDDEN_HEADER_KEYWORDS = (
    "user", "org", "actor", "principal", "on-behalf", "impersonat",
    "auth",
)
# Request attributes a route module may never touch: identity comes
# from the principal dependencies, and these are the other doors.
_FORBIDDEN_REQUEST_ATTRIBUTES = ("cookies", "query_params", "headers")
# Body-model fields that would carry tenancy or role from a body.
_IDENTITY_BODY_FIELDS = (
    "user_id", "organisation_id", "org_id", "actor_id", "role",
)
# What a handler must declare to receive a principal.
_PRINCIPAL_DEPENDENCIES = (
    "require_org_member", "require_org_admin", "require_project_member",
    "get_current_principal", "get_request_db", "get_verified_subject",
)

#: The two routes that are anonymous by design: WO-07's preview shows
#: what a link opens before any sign-in exists (AC-1), and WO-10's
#: address route tells the server that signs a client in where to send
#: the code (AC-7). Both take identity from nowhere — the point of the
#: scan — so they are exempted by module and handler name, and a stale
#: exemption (a handler that no longer exists) fails the scan too.
_ANONYMOUS_HANDLERS: dict[str, frozenset[str]] = {
    "invitations.py": frozenset({
        "preview_invitation", "invitation_address",
    }),
}


def _route_decorators(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """Return the HTTP methods a handler function is registered for."""
    methods = []
    for decorator in node.decorator_list:
        target = (
            decorator.func if isinstance(decorator, ast.Call) else decorator
        )
        if isinstance(target, ast.Attribute) and isinstance(
                target.value, ast.Name):
            methods.append(target.attr)
    return methods


#: Type aliases the dependency module exports; an annotation naming
#: one counts as declaring the dependency it wraps.
_PRINCIPAL_ALIASES = {
    "CurrentPrincipal": "get_current_principal",
    "RequestDB": "get_request_db",
    "VerifiedSubject": "get_verified_subject",
}


def _dependency_names_from_source(tree: ast.AST) -> set[str]:
    """Return the names one module imports from the dependency module.

    Aliases are only trusted when the module really imports them from
    ``app.auth.dependencies`` — a same-named type from anywhere else
    declares nothing.
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        module = getattr(node, "module", None)
        if module == "app.auth.dependencies":
            names.update(
                alias.asname or alias.name
                for alias in node.names  # type: ignore[attr-defined]
            )
    return names


def _declares_principal_dependency(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    imported_dependency_names: set[str],
) -> bool:
    """Return whether a handler's signature carries a principal dependency.

    Both spellings count: a default value ``= Depends(f)``, an inline
    ``Annotated[Type, Depends(f)]``, and an annotation naming one of
    the aliases the dependency module exports and the module imports.
    The dependency may be a plain name (``get_current_principal``) or
    a factory call (``require_org_member("owner")``).
    """
    def _dependency_name(expression: ast.AST) -> str | None:
        if not (isinstance(expression, ast.Call)
                and isinstance(expression.func, ast.Name)
                and expression.func.id == "Depends"
                and expression.args):
            return None
        target = expression.args[0]
        if isinstance(target, ast.Call) and isinstance(target.func, ast.Name):
            return target.func.id
        if isinstance(target, ast.Name):
            return target.id
        if isinstance(target, ast.Attribute):
            return target.attr
        return None

    candidates: list[ast.AST] = []
    declared: set[str] = set()
    for argument in list(node.args.args) + list(node.args.kwonlyargs):
        annotation = argument.annotation
        if (isinstance(annotation, ast.Subscript)
                and isinstance(annotation.value, ast.Name)
                and annotation.value.id == "Annotated"):
            # Annotated[Type, Depends(...)] — every metadata element
            candidates.extend(annotation.slice.elts)  # type: ignore[attr-defined]
        elif isinstance(annotation, ast.Name):
            alias = _PRINCIPAL_ALIASES.get(annotation.id)
            if alias and annotation.id in imported_dependency_names:
                declared.add(alias)
    for default in node.args.defaults + node.args.kw_defaults:
        if default is not None:
            candidates.append(default)
    declared.update(
        name for element in candidates
        if (name := _dependency_name(element))
    )
    return bool(declared & set(_PRINCIPAL_DEPENDENCIES))


def _body_models_declaring_identity(tree: ast.AST) -> dict[str, set[str]]:
    """Return every pydantic body model's identity-named fields.

    Args:
        tree: The module's syntax tree.

    Returns:
        A mapping of ``BaseModel`` subclass name to the set of its
        declared fields that carry tenancy or role — a body model that
        names any is a route planning to take identity from its body.
    """
    offenders: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.ClassDef)
                and any(
                    isinstance(base, ast.Name) and base.id == "BaseModel"
                    for base in node.bases
                )):
            continue
        fields = {
            statement.target.id
            for statement in node.body
            if isinstance(statement, ast.AnnAssign)
            and isinstance(statement.target, ast.Name)
        }
        overlap = fields & set(_IDENTITY_BODY_FIELDS)
        if overlap:
            offenders[node.name] = overlap
    return offenders


def _handler_input_annotation_names(tree: ast.AST) -> set[str]:
    """Return the type names handlers take as input parameters.

    A model can only carry identity from a body when a handler
    declares it as a parameter; response models and return annotations
    never qualify.
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and _route_decorators(node)):
            continue
        for argument in list(node.args.args) + list(node.args.kwonlyargs):
            for inner in ast.walk(argument.annotation):
                if isinstance(inner, ast.Name):
                    names.add(inner.id)
    return names


def _scan_api_directory(directory: Path) -> int:
    """Assert one directory's route modules take identity from nowhere.

    The AC-4 source scan, parameterised by directory so the proof
    block can point it at a deliberately offending module.

    Args:
        directory: The directory to scan recursively.

    Returns:
        The number of route handlers found.
    """
    route_modules = sorted(
        path for path in directory.rglob("*.py")
        if path.name != "health.py" and path.name != "__init__.py"
    )
    assert route_modules, f"no API route modules found under {directory}"
    handler_count = 0
    seen_handlers: set[tuple[str, str]] = set()
    scanned_modules = {path.name for path in route_modules}
    for path in route_modules:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported = _dependency_names_from_source(tree)
        input_names = _handler_input_annotation_names(tree)
        for model, fields in _body_models_declaring_identity(tree).items():
            if model in input_names:
                raise AssertionError(
                    f"{path.name}:{model} takes tenancy or role from a"
                    f" body field: {sorted(fields)}"
                )
        for node in ast.walk(tree):
            # no identity header name, no request-attribute read, no
            # raw JWT use
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                lowered = node.value.strip().lower()
                if (lowered.startswith(_FORBIDDEN_HEADER_PATTERN)
                        and any(keyword in lowered
                                for keyword in _FORBIDDEN_HEADER_KEYWORDS)):
                    raise AssertionError(
                        f"{path.name} names an identity header:"
                        f" {node.value!r}"
                    )
            if (isinstance(node, ast.Attribute)
                    and node.attr in _FORBIDDEN_REQUEST_ATTRIBUTES):
                raise AssertionError(
                    f"{path.name} reads request.{node.attr}: a route's"
                    " identity comes only from the principal"
                    " dependencies"
                )
            if isinstance(node, ast.Name) and node.id == "jwt":
                raise AssertionError(
                    f"{path.name} handles JWTs directly: verification"
                    " belongs to the verifier"
                )
            if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and _route_decorators(node)):
                handler_count += 1
                seen_handlers.add((path.name, node.name))
                if node.name not in _ANONYMOUS_HANDLERS.get(
                        path.name, frozenset()):
                    assert _declares_principal_dependency(
                        node, imported), (
                        f"{path.name}:{node.name} declares no principal"
                        " dependency"
                    )
    stale = {
        (module, handler)
        for module, handlers in _ANONYMOUS_HANDLERS.items()
        if module in scanned_modules
        for handler in handlers
        if (module, handler) not in seen_handlers
    }
    assert not stale, f"stale anonymous-handler exemptions: {sorted(stale)}"
    return handler_count


def test_ac_4(tmp_path: Path) -> None:
    """AC-4: no route takes identity from a header, cookie or body.

    Source level: nothing under ``backend/app/api`` reads an identity
    header, a cookie, a query parameter, a body model field naming
    tenancy or role, or an unverified JWT payload, and every
    registered route outside the health check declares a principal
    dependency. The scan is pointed at deliberately offending modules
    to prove each refusal can actually fire (round-1 review finding
    4). Live: forged ``X-User-Id`` and ``X-Organisation-Id`` headers
    change nothing — with Org A's token the caller is still exactly
    Org A, without a token they are still anonymous.
    """
    handler_count = _scan_api_directory(API_DIR)
    assert handler_count >= 4, (
        "expected the registered routes (me, projects list, project"
        f" detail, organisation) — found {handler_count} handlers"
    )

    # the proof that each refusal fires: a module written to offend
    # turns the scan red
    offenders = {
        "body_model.py": textwrap.dedent(
            """
            import uuid
            from fastapi import APIRouter, Depends
            from pydantic import BaseModel

            router = APIRouter()

            class ProjectCreate(BaseModel):
                organisation_id: uuid.UUID
                title: str

            @router.post("/t/offender")
            def create(
                payload: ProjectCreate,
                principal: object = Depends(get_current_principal),
            ) -> dict:
                return {"org": str(payload.organisation_id)}
            """
        ),
        "query_params.py": textwrap.dedent(
            """
            from fastapi import APIRouter, Depends, Request

            router = APIRouter()

            @router.get("/t/offender")
            def offender(
                request: Request,
                principal: object = Depends(get_current_principal),
            ) -> dict:
                return {"who": request.query_params["user_id"]}
            """
        ),
        "headers_read.py": textwrap.dedent(
            """
            from fastapi import APIRouter, Depends, Request

            router = APIRouter()

            @router.get("/t/offender")
            def offender(
                request: Request,
                principal: object = Depends(get_current_principal),
            ) -> dict:
                return {"who": request.headers["X-User-Id"]}
            """
        ),
    }
    for name, source in offenders.items():
        module_dir = tmp_path / name.replace(".py", "")
        module_dir.mkdir()
        (module_dir / name).write_text(source, encoding="utf-8")
        with pytest.raises(AssertionError) as refusal:
            _scan_api_directory(module_dir)
        message = str(refusal.value)
        assert ("body" in message or "query_params" in message
                or "headers" in message or "identity header" in message), (
            f"the scan refused {name} for the wrong reason: {message}"
        )

    # live: forged headers are ignored, with and without a real token
    with _database_world(tmp_path) as world:
        client = _http_client(_verifier())
        forged = {
            "X-User-Id": str(world.outsider),
            "X-Organisation-Id": str(world.org_b),
            "X-Org-Id": str(world.org_b),
            "X-Actor-Id": str(world.owner_b),
        }
        response = client.get("/api/v1/auth/me", headers=forged)
        _assert_error_shape(
            response, status=401, code="unauthorized",
            www_authenticate="Bearer")

        response = client.get(
            "/api/v1/auth/me",
            headers={**forged, **_auth(_token_for(_EC_KEY, world.owner_a))})
        assert response.status_code == 200, response.text
        assert response.json()["user_id"] == str(world.owner_a)
        assert response.json()["organisation_id"] == str(world.org_a)

        response = client.get(
            "/api/v1/projects",
            headers={**forged, **_auth(_token_for(_EC_KEY, world.owner_a))})
        assert response.status_code == 200, response.text
        assert the_bootstrap.IS_POSTGRES is False or {
            item["id"] for item in response.json()
        } == {str(world.project_a1), str(world.project_a2)}

        # a client with forged headers is still exactly their project
        response = client.get(
            "/api/v1/projects",
            headers={**forged, **_auth(
                _token_for(_EC_KEY, world.client_user_a1))})
        assert response.status_code == 200, response.text
        if the_bootstrap.IS_POSTGRES:
            assert {item["id"] for item in response.json()} == {
                str(world.project_a1)
            }


# --------------------------------------------------------------------------
# AC-5 — Postgres-only end-to-end RLS proof through real routes
# --------------------------------------------------------------------------


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the row-level-security proof needs the Postgres leg",
)
def test_ac_5(tmp_path: Path) -> None:
    """AC-5: the resolved principal drives row-level security, live.

    Through real HTTP routes against live Postgres: an organisation A
    member's unscoped list returns only organisation A's projects, an
    organisation B project id answers 404 on every route that takes
    one, a project member of ``a1`` sees exactly ``a1`` — never the
    sibling, never the other organisation — and an organisation-only
    route refuses a client with 403. The seeded rows are removed and
    the leg database ends with zero rows.
    """
    with _database_world(tmp_path) as world:
        client = _http_client(_verifier())

        # the organisation member: their organisation's projects, only
        response = client.get(
            "/api/v1/projects", headers=_auth(_token_for(_EC_KEY, world.owner_a)))
        assert response.status_code == 200, response.text
        listed = {item["id"] for item in response.json()}
        assert listed == {str(world.project_a1), str(world.project_a2)}, (
            f"the unscoped list returned {listed}"
        )

        # every route that takes a project id answers 404 for the other
        # organisation's project — never 403, never its data
        for token_owner in (world.owner_a, world.analyst_a, world.viewer_a):
            response = client.get(
                f"/api/v1/projects/{world.project_b1}",
                headers=_auth(_token_for(_EC_KEY, token_owner)))
            body = _assert_error_shape(response, status=404, code="not_found")
            assert "Beta" not in json.dumps(body)

        # the client: exactly their project, and 404 elsewhere
        client_token = _auth(_token_for(_EC_KEY, world.client_user_a1))
        response = client.get("/api/v1/projects", headers=client_token)
        assert response.status_code == 200, response.text
        assert {item["id"] for item in response.json()} == {
            str(world.project_a1)
        }, "a client listed a project beyond their membership"
        response = client.get(
            f"/api/v1/projects/{world.project_a1}", headers=client_token)
        assert response.status_code == 200, response.text
        assert response.json()["title"] == "Alpha one"
        for foreign in (world.project_a2, world.project_b1, uuid.uuid4()):
            response = client.get(
                f"/api/v1/projects/{foreign}", headers=client_token)
            body = _assert_error_shape(response, status=404, code="not_found")
            assert "Alpha two" not in json.dumps(body)
            assert "Beta" not in json.dumps(body)

        # an organisation-member-only route refuses the client: 403
        response = client.get("/api/v1/organisation", headers=client_token)
        _assert_error_shape(response, status=403, code="forbidden")

        # and admits the organisation member to their own organisation
        response = client.get(
            "/api/v1/organisation",
            headers=_auth(_token_for(_EC_KEY, world.viewer_a)))
        assert response.status_code == 200, response.text
        assert response.json()["id"] == str(world.org_a)

        # the outsider and the suspended member are not members at all
        for user in (world.outsider, world.suspended_org_a,
                     world.suspended_client_a1):
            response = client.get(
                "/api/v1/projects", headers=_auth(_token_for(_EC_KEY, user)))
            _assert_error_shape(response, status=403, code="not_a_member")

        # the cross-table ambiguity — an org row in A plus a project
        # row in B — never reaches a request session on any route: the
        # resolver refuses it first, so organisation B's row cannot
        # leak through the project membership's policies (round-1
        # review finding 1)
        from app.core import database
        from app.models import OrgMember, ProjectMember

        mixed = uuid.uuid4()
        with database.SessionLocal() as session:
            session.add(OrgMember(
                id=uuid.uuid4(), organisation_id=world.org_a,
                user_id=mixed, role="viewer"))
            session.add(ProjectMember(
                id=uuid.uuid4(), organisation_id=world.org_b,
                project_id=world.project_b1, user_id=mixed))
            session.commit()
        try:
            for path in (
                "/api/v1/auth/me", "/api/v1/projects",
                f"/api/v1/projects/{world.project_b1}",
                f"/api/v1/projects/{world.project_a1}",
                "/api/v1/organisation",
            ):
                response = client.get(
                    path, headers=_auth(_token_for(_EC_KEY, mixed)))
                body = _assert_error_shape(
                    response, status=403, code="forbidden")
                assert "Beta" not in json.dumps(body)
        finally:
            from sqlalchemy import delete

            with database.SessionLocal() as session:
                session.execute(delete(OrgMember).where(
                    OrgMember.user_id == mixed))
                session.execute(delete(ProjectMember).where(
                    ProjectMember.user_id == mixed))
                session.commit()


# --------------------------------------------------------------------------
# AC-6 — authentication failures log no personal data, no secrets
# --------------------------------------------------------------------------


def test_ac_6(log_capture: object, tmp_path: Path) -> None:
    """AC-6: a canary across every failure path stays out of the logs.

    Failing requests carry a unique canary email inside the token
    claims, a canary bearer token and a forged ``X-User-Id`` header
    across four failure paths — malformed, expired, wrong signature and
    ``not_a_member``. Neither the email, nor the raw token, nor its
    payload or signature segments, nor the forged header value appear
    anywhere in the captured log lines or the response bodies, while
    the failure paths do log — the silence is a clean log, not a
    missing one.
    """
    canary_email = "canary.person@example.test"
    forged_header_value = f"canary-xuser-{uuid.uuid4().hex}"
    forged = {
        "X-User-Id": forged_header_value,
        "X-Organisation-Id": f"canary-xorg-{uuid.uuid4().hex}",
    }
    canary_claims = {
        "email": canary_email,
        "user_metadata": {"email": canary_email, "role": "owner"},
        "app_metadata": {"email": canary_email},
    }

    malformed = "eyJhbGciOiJFUzI1NiJ9.canary_tok_payload.cxJuYWwtZm9v"
    expired = _mint(_EC_KEY, exp=_NOW - 60, claims=canary_claims)
    wrong_signature = _mint(
        _FORGERY_KEY, headers={"kid": _EC_KEY.kid}, claims=canary_claims)
    valid_no_member = _mint(_EC_KEY, claims=canary_claims)

    with _empty_database(tmp_path):
        client = _http_client(_verifier())
        responses = []
        responses.append(client.get(
            "/api/v1/auth/me",
            headers={**forged, "Authorization": f"Bearer {malformed}"}))
        responses.append(client.get(
            "/api/v1/auth/me",
            headers={**forged, **_auth(expired)}))
        responses.append(client.get(
            "/api/v1/auth/me",
            headers={**forged, **_auth(wrong_signature)}))
        responses.append(client.get(
            "/api/v1/auth/me",
            headers={**forged, **_auth(valid_no_member)}))
        responses.append(client.get(
            "/api/v1/projects", headers={**forged, **_auth(valid_no_member)}))

        statuses = [response.status_code for response in responses]
        assert statuses == [401, 401, 401, 403, 403], statuses

        # the failure paths logged something — the check below is about
        # a clean log, not an empty one
        assert log_capture.lines, "the failure paths logged nothing at all"
        assert any("rejected" in line or "not_a_member" in line
                   for line in log_capture.lines), (
            "no rejection was logged: the canary proof is vacuous"
        )

        forbidden_fragments = [
            canary_email,
            malformed,
            expired,
            wrong_signature,
            valid_no_member,
            expired.split(".")[1],
            expired.split(".")[2],
            wrong_signature.split(".")[1],
            valid_no_member.split(".")[2],
            forged_header_value,
            forged["X-Organisation-Id"],
        ]
        haystack = "\n".join(log_capture.lines)
        for fragment in forbidden_fragments:
            assert fragment not in haystack, (
                f"a canary fragment reached the logs: {fragment[:24]}…"
            )
            for response in responses:
                assert fragment not in response.text, (
                    f"a canary fragment reached a response body:"
                    f" {fragment[:24]}…"
                )


# --------------------------------------------------------------------------
# The request session commits before the response (hotfix under WO-05)
# --------------------------------------------------------------------------


class _CommitRefused(RuntimeError):
    """Raised by a test hook that refuses one commit on purpose."""

    def __init__(self) -> None:
        """Carry a static message, the way the codebase's errors do."""
        super().__init__("commit refused by the test")


def _post_clients_scope(token: str, body: bytes) -> dict[str, Any]:
    """Return the ASGI scope of one client-creation request.

    Args:
        token: The bearer token the request carries.
        body: The encoded JSON creation body.

    Returns:
        The scope a server would build for the call, with the headers
        a browser sends: bearer authorization and a JSON body.
    """
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/v1/admin/clients",
        "raw_path": b"/api/v1/admin/clients",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            (b"authorization", f"Bearer {token}".encode()),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }


def test_create_client_commits_before_the_response_is_sent(
    tmp_path: Path,
) -> None:
    """The write is committed before the reply confirming it leaves.

    The suite's in-process client returns only once the whole request
    has finished, commit included, so it can never observe this order;
    the application is therefore called the way a server calls it,
    through the ASGI interface, with a ``send`` that records the moment
    the last body chunk goes out and an ``after_commit`` hook on the
    request factory that records the moment the request session
    commits. A request makes exactly one commit — the principal's
    lookups read through the service factory and never commit — so the
    two recordings decide the criterion outright.
    """
    import asyncio

    from sqlalchemy import event, select
    from sqlalchemy.orm import Session

    from app.auth import dependencies
    from app.core import database
    from app.main import create_app
    from app.models import Client

    application = create_app()
    application.dependency_overrides[
        dependencies.get_jwt_verifier] = lambda: _verifier()

    with _database_world(tmp_path) as world:
        probe = f"commit-order-{uuid.uuid4().hex}"
        body = json.dumps({"name": probe}).encode()
        sent: list[dict[str, Any]] = []
        events: list[str] = []

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)
            if message["type"] == "http.response.body":
                events.append("response_body")

        def commit_happened(session: Session) -> None:
            events.append("commit")

        event.listen(
            database.RequestSessionLocal, "after_commit", commit_happened)
        try:
            asyncio.run(application(
                _post_clients_scope(_token_for(_EC_KEY, world.owner_a), body),
                receive, send))
        finally:
            event.remove(
                database.RequestSessionLocal, "after_commit", commit_happened)

        start = sent[0]
        assert start["type"] == "http.response.start", sent
        assert start["status"] == 201, sent
        # the commit is finished before the last body chunk leaves the
        # application: nobody can be told "created" ahead of the write,
        # and no commit of the request session may follow the reply
        last_body = len(events) - 1 - events[::-1].index("response_body")
        assert events.index("commit") < last_body, (
            f"the response body left before the commit: {events}"
        )
        assert "commit" not in events[last_body:], (
            f"a commit followed the response body: {events}"
        )
        # and the row exists the moment the confirmation arrives
        with database.SessionLocal() as session:
            assert session.scalar(
                select(Client).where(Client.name == probe)) is not None


def test_create_client_failed_commit_is_never_confirmed(
    tmp_path: Path,
) -> None:
    """A commit that fails is answered with the JSON error, never a 201.

    A ``before_commit`` hook on the request factory refuses exactly the
    commit that would persist the client. With the commit ordered
    before the response, the refusal reaches the exception handlers
    before anything has been sent: the client receives the
    repository's one JSON error shape, the framework re-raises the
    failure after sending it, and neither the client row nor its audit
    event exists afterwards — the whole transaction went back.
    """
    import asyncio

    from sqlalchemy import event, func, select
    from sqlalchemy.orm import Session

    from app.auth import dependencies
    from app.core import database
    from app.main import create_app
    from app.models import AuditEvent, Client

    application = create_app()
    application.dependency_overrides[
        dependencies.get_jwt_verifier] = lambda: _verifier()

    with _database_world(tmp_path) as world:
        probe = f"commit-refusal-{uuid.uuid4().hex}"
        body = json.dumps({"name": probe}).encode()
        sent: list[dict[str, Any]] = []

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        def commit_fails(session: Session) -> None:
            raise _CommitRefused()

        event.listen(
            database.RequestSessionLocal, "before_commit", commit_fails)
        try:
            with pytest.raises(_CommitRefused):
                asyncio.run(application(
                    _post_clients_scope(
                        _token_for(_EC_KEY, world.owner_a), body),
                    receive, send))
        finally:
            event.remove(
                database.RequestSessionLocal, "before_commit", commit_fails)

        start = sent[0]
        assert start["type"] == "http.response.start", sent
        assert start["status"] == 500, sent
        payload = b"".join(
            message.get("body", b"")
            for message in sent
            if message["type"] == "http.response.body"
        )
        error = json.loads(payload)
        assert sorted(error) == ["error", "request_id"], error
        assert error["error"]["code"] == "internal_error", error
        # nothing of the write survived the refused commit
        with database.SessionLocal() as session:
            assert session.scalar(
                select(Client).where(Client.name == probe)) is None
            assert session.scalar(
                select(func.count()).select_from(AuditEvent).where(
                    AuditEvent.organisation_id == world.org_a)) == 0
