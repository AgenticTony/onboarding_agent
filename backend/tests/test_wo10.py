"""Contract test for WO-10: the invitation address route (AC-7).

``test_ac_7`` mirrors ``BUILD-ORDER.md`` §WO-10 AC-7 one for one, at the
exact node id the contract names. The application imports sit inside the
test on purpose: the criterion names its own missing route, and the red
run must show the test failing for that reason, not the suite dying at
collection.

What the criterion proves here:

* The route takes the token in the request body and nowhere else — a
  query string is ignored, a path segment is no route, only POST is
  served — and answers the invited address, one field and nothing else,
  for a ``valid`` and for a ``used`` invitation, to a caller with no
  session of any kind.
* An expired, a revoked and an unknown invitation answer the preview's
  own generic 404, byte for byte, as does a token of the wrong shape or
  no token at all; a value over the length cap or outside printable
  ASCII is a 422 before anything else, and consumes no budget.
* The route sits behind the preview's own rate limits: one budget per
  address and one per token, shared with the preview in both
  directions, no lookup before the limiter has spoken, the ``accept``
  budgets untouched, and the per-token row keyed by the digest.
* Nothing is written, and no log line carries the address or the token.
* The route answers exactly when the preview calls the invitation
  ``valid`` or ``used``, and takes the same dependencies, in the same
  order, as the preview route beside it.

The world, the invitation creation and the settings overlays are WO-07's
own helpers, imported rather than copied.
"""

from __future__ import annotations

import datetime
import inspect
import uuid
from pathlib import Path
from typing import Any

import test_wo07 as wo07
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

#: The route under test. The token never travels in this string.
ADDRESS_ROUTE = "/api/v1/invitations/address"
PREVIEW_ROUTE = "/api/v1/invitations/preview"

#: Invented addresses, one per invitation state, under a real shape.
USED_EMAIL = "returning.client@example.com"
USED_THEN_LATE_EMAIL = "early.client@example.com"
EXPIRED_EMAIL = "late.client@example.com"
REVOKED_EMAIL = "withdrawn.client@example.com"
LIMITED_EMAIL = "limited.client@example.com"


def _create(
    client: TestClient, world: wo07._World, email: str, *,
    analyst_token: str,
) -> str:
    """Create one invitation and return its raw token.

    Args:
        client: The API client.
        world: The seeded two-organisation world.
        email: The address the invitation is bound to.
        analyst_token: A minted token for organisation A's analyst.

    Returns:
        The raw token, from the one response that ever carries it.
    """
    return wo07._create_invitation(
        world.project_a1, email, analyst_token=analyst_token, client=client)


def _set_state(
    client: TestClient, world: wo07._World, email: str, *,
    analyst_token: str, accepted: bool = False, expired: bool = False,
) -> None:
    """Move one invitation into a state, directly in the database.

    Acceptance is stamped the way WO-07's preview test stamps it: the
    route's own acceptance needs a verified session and a confirmed
    address, and the state is what this test is about, not the stamp.

    Args:
        client: The API client.
        world: The seeded two-organisation world.
        email: The invitation's address, to find the row by.
        analyst_token: A minted token for organisation A's analyst.
        accepted: Stamp the invitation as accepted.
        expired: Move its expiry into the past.
    """
    from app.core import database
    from app.models import Invitation
    from app.models.base import utcnow

    invitation_id = wo07._invitation_id_by_email(
        client, world.project_a1, email, analyst_token=analyst_token)
    values: dict[str, Any] = {}
    if accepted:
        values.update(accepted_at=utcnow(), accepted_by_user_id=uuid.uuid4())
    if expired:
        values.update(expires_at=utcnow() - datetime.timedelta(days=1))
    with database.SessionLocal() as session:
        session.execute(update(Invitation).where(
            Invitation.id == uuid.UUID(invitation_id)).values(**values))
        session.commit()


def _revoke(
    client: TestClient, world: wo07._World, email: str, *,
    analyst_token: str,
) -> None:
    """Revoke one invitation through the admin route.

    Args:
        client: The API client.
        world: The seeded two-organisation world.
        email: The invitation's address, to find the row by.
        analyst_token: A minted token for organisation A's analyst.
    """
    invitation_id = wo07._invitation_id_by_email(
        client, world.project_a1, email, analyst_token=analyst_token)
    response = client.post(
        f"/api/v1/admin/projects/{world.project_a1}/invitations"
        f"/{invitation_id}/revoke",
        headers=wo07._auth(analyst_token))
    assert response.status_code == 200, response.text


def _limiter_keys() -> list[str]:
    """Return every limiter row's key, sorted.

    Returns:
        The keys in the limiter's table.
    """
    from app.core import database
    from app.models import RateLimitBucket

    with database.SessionLocal() as session:
        return sorted(session.scalars(select(RateLimitBucket.bucket_key)))


def _audit_count(world: wo07._World) -> int:
    """Count every audit row of the two organisations.

    Args:
        world: The seeded two-organisation world.

    Returns:
        The number of audit rows a read-only route must leave untouched.
    """
    from app.core import database
    from app.models import AuditEvent

    with database.SessionLocal() as session:
        return session.execute(
            select(func.count()).select_from(AuditEvent).where(
                AuditEvent.organisation_id.in_(
                    (world.org_a, world.org_b)))
        ).scalar_one()


def test_ac_7(tmp_path: Path, log_capture: object) -> None:
    """AC-7: the address route answers a live token's invited address.

    The token is in the body and nowhere else; the answer is the address
    alone for a ``valid`` or ``used`` invitation; every other invitation
    is the preview's generic 404; the preview's own budgets hold; nothing
    is written and nothing is logged.

    Args:
        tmp_path: pytest's temporary directory, for the SQLite world.
        log_capture: The suite's capturing log handler.
    """
    from app.api.v1 import invitations  # red-first: this order's own route
    from app.invitations.tokens import hash_invitation_token

    client = wo07._client()
    with wo07._database_world(tmp_path) as world, wo07._app_settings():
        analyst = wo07._mint(world.analyst_a)
        token = _create(client, world, wo07.INVITEE_EMAIL,
                        analyst_token=analyst)

        # ---------------------------------- the address, and only it
        audit_before = _audit_count(world)
        writes_before = wo07._accept_counts(world)
        lines: list[str] = log_capture.lines
        lines.clear()
        response = client.post(ADDRESS_ROUTE, json={"token": token})
        assert response.status_code == 200, response.text
        assert response.json() == {"email": wo07.INVITEE_EMAIL}, response.text
        assert response.headers.get("set-cookie") is None, (
            "the address route set a cookie")
        assert "no-store" in response.headers.get("cache-control", ""), (
            "an answer carrying an address may be cached")
        # anonymous: no session, and a credential changes nothing
        response = client.post(
            ADDRESS_ROUTE, json={"token": token},
            headers={"Authorization": "Bearer not-a-token"})
        assert response.status_code == 200, response.text
        assert response.json() == {"email": wo07.INVITEE_EMAIL}
        # nothing written, nothing logged
        assert _audit_count(world) == audit_before, (
            "the address route wrote an audit row")
        assert wo07._accept_counts(world) == writes_before, (
            "the address route wrote a membership, a stamp or an event")
        forbidden = {
            wo07.INVITEE_EMAIL, wo07.INVITEE_EMAIL.upper(),
            *wo07._token_material(token),
        }
        leaked = [
            line for line in list(lines)
            if any(secret in line for secret in forbidden)]
        assert leaked == [], (
            f"{len(leaked)} log line(s) carry the address or the token")

        # ------------------------------------------ the used state
        used_token = _create(client, world, USED_EMAIL,
                             analyst_token=analyst)
        _set_state(client, world, USED_EMAIL,
                   analyst_token=analyst, accepted=True)
        assert client.post(
            PREVIEW_ROUTE, json={"token": used_token}
        ).json()["status"] == "used"
        response = client.post(ADDRESS_ROUTE, json={"token": used_token})
        assert response.status_code == 200, response.text
        assert response.json() == {"email": USED_EMAIL}, response.text

        # --------------------------- expired, revoked, unknown: one 404
        expired_token = _create(client, world, EXPIRED_EMAIL,
                                analyst_token=analyst)
        _set_state(client, world, EXPIRED_EMAIL,
                   analyst_token=analyst, expired=True)
        revoked_token = _create(client, world, REVOKED_EMAIL,
                                analyst_token=analyst)
        _revoke(client, world, REVOKED_EMAIL, analyst_token=analyst)
        assert client.post(
            PREVIEW_ROUTE, json={"token": expired_token}
        ).json()["status"] == "expired"
        assert client.post(
            PREVIEW_ROUTE, json={"token": revoked_token}
        ).json()["status"] == "revoked"

        refusals: dict[str, Any] = {}
        for name, body in (
                ("expired", {"token": expired_token}),
                ("revoked", {"token": revoked_token}),
                ("unknown", {"token": wo07._UNKNOWN_TOKEN}),
                ("wrong shape", {"token": "x" * 42}),
                ("empty", {"token": ""})):
            answer = client.post(ADDRESS_ROUTE, json=body)
            wo07._assert_error_shape(answer, status=404, code="not_found")
            assert wo07.INVITEE_EMAIL not in answer.text
            refusals[f"address: {name}"] = answer
        # the preview's own refusal: an unknown token (the 404 both routes
        # share) and, for contrast, the statuses the preview answers as
        # statuses — expired and revoked are 200 to the preview, 404 to
        # the address route, and the addresses above are never in either.
        for name, invite in (("unknown", wo07._UNKNOWN_TOKEN),
                             ("wrong shape", "x" * 42)):
            answer = client.post(PREVIEW_ROUTE, json={"token": invite})
            wo07._assert_error_shape(answer, status=404, code="not_found")
            refusals[f"preview: {name}"] = answer
        for _name, answer in refusals.items():
            wo07._same_refusal(refusals["address: expired"], answer)

        # ---------------------------- before the limiter: 422, no budget
        wo07._clear_limiter()
        for body in ({"token": "y" * 301}, {"token": "é" * 11},
                     {"token": "🚀" * 5}, {"token": "a\tb"},
                     {"token": 123}, {"token": None}, {}):
            answer = client.post(ADDRESS_ROUTE, json=body)
            wo07._assert_error_shape(
                answer, status=422, code="validation_error")
            assert wo07.INVITEE_EMAIL not in answer.text
        # A body carrying an email field is refused the same way. Its 422
        # echoes the caller's own scalar back (WO-02's design), so the
        # absence asserted above is checked on bodies that carry no
        # address: what the route knows must never reach a response.
        for body in ({"token": token, "email": wo07.INVITEE_EMAIL},
                     {"email": wo07.INVITEE_EMAIL}):
            answer = client.post(ADDRESS_ROUTE, json=body)
            wo07._assert_error_shape(
                answer, status=422, code="validation_error")
            assert "token" not in answer.text.replace(
                "field body.token rejected", "")
        assert _limiter_keys() == [], (
            "a refused body consumed a budget or reached the database")

        # ------------------------------ never in a URL, on any method
        answer = client.post(f"{ADDRESS_ROUTE}?token={token}")
        wo07._assert_error_shape(answer, status=422, code="validation_error")
        for method, url in (("get", ADDRESS_ROUTE),
                            ("get", f"{ADDRESS_ROUTE}?token={token}"),
                            ("get", f"{ADDRESS_ROUTE}/{token}"),
                            ("post", f"{ADDRESS_ROUTE}/{token}"),
                            ("put", ADDRESS_ROUTE), ("patch", ADDRESS_ROUTE),
                            ("delete", ADDRESS_ROUTE), ("head", ADDRESS_ROUTE)):
            # A read carries no body; a write's body is the token, which
            # must find no route that accepts it in a URL.
            if method in ("get", "head", "delete"):
                answer = getattr(client, method)(url)
            else:
                answer = getattr(client, method)(url, json={"token": token})
            assert answer.status_code in (404, 405), (
                f"{method} {url.split('?')[0]} answered"
                f" {answer.status_code}: the token has a second way in")
            assert wo07.INVITEE_EMAIL not in answer.text
        answer = client.get(ADDRESS_ROUTE)
        assert answer.status_code == 405, "the address route answers a read"
        assert "post" in answer.headers.get("allow", "").lower()
        wo07._clear_limiter()

        # ------------------------------------------- the limiter
        # The preview's per-token budget, spent by the preview, refuses
        # the address route; spent by the address route, it refuses the
        # preview: one budget, two routes.
        fresh = _create(client, world, LIMITED_EMAIL, analyst_token=analyst)
        with wo07._app_settings(
                PORTAL_RATE_LIMIT_TOKEN_MAX="2",
                PORTAL_RATE_LIMIT_TOKEN_WINDOW_SECONDS="60",
                PORTAL_RATE_LIMIT_ADDRESS_MAX="1000",
                PORTAL_RATE_LIMIT_ADDRESS_WINDOW_SECONDS="60"):
            assert client.post(
                PREVIEW_ROUTE, json={"token": fresh}).status_code == 200
            assert client.post(
                PREVIEW_ROUTE, json={"token": fresh}).status_code == 200
            limited = client.post(ADDRESS_ROUTE, json={"token": fresh})
            wo07._assert_error_shape(
                limited, status=429, code="too_many_requests")
            assert 1 <= int(limited.headers["Retry-After"]) <= 60
            wo07._clear_limiter()
            assert client.post(
                ADDRESS_ROUTE, json={"token": fresh}).status_code == 200
            assert client.post(
                ADDRESS_ROUTE, json={"token": fresh}).status_code == 200
            assert client.post(
                PREVIEW_ROUTE, json={"token": fresh}).status_code == 429

        # The preview's per-address budget holds the address route too,
        # and the limiter speaks before any lookup: over the budget a
        # known token and an unknown one answer alike.
        wo07._clear_limiter()
        with wo07._app_settings(
                PORTAL_RATE_LIMIT_TOKEN_MAX="1000",
                PORTAL_RATE_LIMIT_TOKEN_WINDOW_SECONDS="60",
                PORTAL_RATE_LIMIT_ADDRESS_MAX="2",
                PORTAL_RATE_LIMIT_ADDRESS_WINDOW_SECONDS="60"):
            assert client.post(
                PREVIEW_ROUTE, json={"token": fresh}).status_code == 200
            assert client.post(
                PREVIEW_ROUTE, json={"token": fresh}).status_code == 200
            known = client.post(ADDRESS_ROUTE, json={"token": fresh})
            unknown = client.post(
                ADDRESS_ROUTE, json={"token": wo07._UNKNOWN_TOKEN})
            wo07._assert_error_shape(
                known, status=429, code="too_many_requests")
            wo07._same_refusal(known, unknown)

        # The rows the address route wrote sit under the preview's
        # scope alone, keyed by the digest, never by the token.
        wo07._clear_limiter()
        assert client.post(
            ADDRESS_ROUTE, json={"token": fresh}).status_code == 200
        keys = _limiter_keys()
        assert f"preview:tok:{hash_invitation_token(fresh)}" in keys, (
            "the per-token row is not keyed by the digest")
        assert all(key.startswith("preview:") for key in keys), (
            "the address route wrote a budget that is not the preview's")
        assert not any(fresh in key for key in keys), (
            "a limiter row carries the token itself")
        wo07._clear_limiter()

        # ----------------- answers exactly when the preview says usable
        early_token = _create(client, world, USED_THEN_LATE_EMAIL,
                             analyst_token=analyst)
        _set_state(client, world, USED_THEN_LATE_EMAIL,
                   analyst_token=analyst, accepted=True, expired=True)
        cases = {
            "valid": token,
            "used": used_token,
            "used after its expiry": early_token,
            "expired": expired_token,
            "revoked": revoked_token,
            "unknown": wo07._UNKNOWN_TOKEN,
        }
        for name, invite in cases.items():
            preview = client.post(PREVIEW_ROUTE, json={"token": invite})
            answer = client.post(ADDRESS_ROUTE, json={"token": invite})
            status = (
                preview.json()["status"]
                if preview.status_code == 200 else None)
            expected = 200 if status in ("valid", "used") else 404
            assert answer.status_code == expected, (
                f"{name}: the preview says {status} and the address route"
                f" answered {answer.status_code}")

        # ---------------------- the preview route's own shape, mirrored
        preview_signature = inspect.signature(invitations.preview_invitation)
        address_signature = inspect.signature(invitations.invitation_address)
        assert [
            (parameter.name, parameter.annotation, parameter.kind)
            for parameter in preview_signature.parameters.values()
        ] == [
            (parameter.name, parameter.annotation, parameter.kind)
            for parameter in address_signature.parameters.values()
        ], "the address route does not take the preview route's dependencies"
        assert list(invitations.InvitationAddress.model_fields) == ["email"], (
            "the address route's answer carries a field other than the"
            " address")
