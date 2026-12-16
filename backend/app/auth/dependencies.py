"""The principal dependencies every protected route declares (WO-05).

Identity enters exactly here: ``HTTPBearer`` takes the Authorization
header, the verifier checks it against the project's JWKS, and the
resolver turns the verified subject into membership rows. Every
route-level dependency builds on :func:`get_verified_subject` or
:func:`get_current_principal`, which itself builds on the former —
one verification path, no second way around it — and nothing in this
module reads a cookie, a query parameter, a body or an editable
claim.

Status codes, fail closed everywhere:

* 401 with ``WWW-Authenticate: Bearer`` — no, malformed or refused
  credential. The message never echoes the token.
* 403 ``not_a_member`` — a verified subject with no active
  membership; suspended memberships are none (AC-2).
* 403 ``forbidden`` — a member of the wrong shape or role, or an
  ambiguous multi-organisation membership.
* 404 ``not_found`` — a project outside the caller's membership,
  including ids that do not exist: never 403, so project ids are not
  enumerable (AC-3).
* 503 ``service_unavailable`` — the verifier is not configured or
  the JWKS cannot be fetched: a server-side fault the client cannot
  fix by re-authenticating.

:func:`get_request_db` is the database dependency routes use: it
opens a ``RequestSessionLocal`` bound to the principal's verified
subject, so every statement the route runs executes under
row-level security as that subject (WO-04 S2) — isolation comes from
the policies, not from a remembered ``WHERE``.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterator
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.auth.principals import (
    AmbiguousMembershipError,
    OrgPrincipal,
    Principal,
    ProjectPrincipal,
    may_access_project,
    resolve_principal,
)
from app.core.database import RequestSessionLocal, bind_request_subject
from app.core.security import (
    JwksUnavailableError,
    JWTVerifier,
    TokenVerificationError,
    VerifierConfigurationError,
)

logger = logging.getLogger(__name__)

_bearer = HTTPBearer()


def _raise(
    status_code: int, code: str, message: str,
    *, headers: dict[str, str] | None = None,
) -> None:
    """Raise one error in the WO-02 shape with an explicit code.

    Args:
        status_code: The HTTP status.
        code: The machine error code the body carries.
        message: The human message; static, no personal data.
        headers: Extra headers — ``WWW-Authenticate`` on a 401.
    """
    raise HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message},
        headers=headers,
    )


@lru_cache(maxsize=1)
def _verifier_from_settings() -> JWTVerifier:
    """Build the process verifier once, from the application settings."""
    from app.core.config import get_settings

    return JWTVerifier(get_settings().supabase_url)


def get_jwt_verifier() -> JWTVerifier:
    """Return the process's JWT verifier.

    Built from ``PORTAL_SUPABASE_URL`` on first use and reused, JWKS
    cache and all. Tests override this dependency with a stub-fetched
    verifier; production gets the one network fetcher.
    """
    return _verifier_from_settings()


def reset_jwt_verifier() -> None:
    """Forget the cached verifier (tests, and settings reloads)."""
    _verifier_from_settings.cache_clear()


def get_verified_subject(
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(_bearer)],
    verifier: Annotated[JWTVerifier, Depends(get_jwt_verifier)],
) -> uuid.UUID:
    """Verify the bearer credential and return its subject id.

    The verification half of :func:`get_current_principal`, split out
    for the routes that need a verified session without a membership:
    invitation acceptance (WO-07) runs before any membership could
    exist — the acceptance is what creates it — so it depends on this
    and resolves nothing. The status codes, messages and headers are
    :func:`get_current_principal`'s own, byte for byte, because a
    caller cannot tell which dependency refused.

    Args:
        credentials: The Authorization header, parsed by
            ``HTTPBearer`` — already 401 with
            ``WWW-Authenticate: Bearer`` when absent, not Bearer, or
            empty.
        verifier: The process verifier (overridden in tests).

    Returns:
        The verified subject's user id.

    Raises:
        HTTPException: 401 for a refused token; 503 when the verifier
            cannot run.
    """
    try:
        user_id = verifier.verify_access_token(credentials.credentials)
    except TokenVerificationError as error:
        # the reason is a static category; the token never reaches a
        # log line (AC-6)
        logger.info("access token rejected: %s", error)
        _raise(
            401, "unauthorized", "The access token is missing, expired"
            " or invalid.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except (VerifierConfigurationError, JwksUnavailableError) as error:
        logger.error("token verification unavailable: %s", error)
        _raise(
            503, "service_unavailable",
            "Authentication is temporarily unavailable.",
        )
    assert isinstance(user_id, uuid.UUID)
    return user_id


#: A verified session without a membership requirement (WO-07).
VerifiedSubject = Annotated[uuid.UUID, Depends(get_verified_subject)]


def get_current_principal(
    subject: Annotated[uuid.UUID, Depends(get_verified_subject)],
) -> Principal:
    """Verify the bearer credential and resolve it to a principal.

    Built on :func:`get_verified_subject`, so the two share one
    verification path — there is no second way around it.

    Args:
        subject: The verified subject id.

    Returns:
        The principal the membership rows justify.

    Raises:
        HTTPException: 401 for a refused token; 503 when the verifier
            cannot run; 403 ``not_a_member`` with no active
            membership; 403 ``forbidden`` on an ambiguous membership.
    """
    try:
        principal = resolve_principal(subject)
    except AmbiguousMembershipError:
        logger.warning("ambiguous membership refused")
        _raise(
            403, "forbidden",
            "This account's memberships do not name one organisation.",
        )
    if principal is None:
        logger.info("verified subject has no active membership")
        _raise(
            403, "not_a_member",
            "This account is not an active member of any organisation"
            " or project.",
        )
    logger.info(
        "principal resolved: %s", type(principal).__name__)
    return principal


CurrentPrincipal = Annotated[Principal, Depends(get_current_principal)]


def get_request_db(
    principal: CurrentPrincipal,
) -> Iterator[Session]:
    """Yield a request session bound to the verified principal.

    Every statement the route runs on this session executes under
    row-level security, as the ``authenticated`` role, with the
    principal's subject as the claim — the database does the
    isolation, not the query.

    Args:
        principal: The resolved principal; the dependency chain has
            already refused every unauthenticated or membership-less
            caller before this opens.

    Yields:
        The bound session. Committed when the route function returns
        and before the response is sent — :data:`RequestDB` declares
        this dependency with ``scope="function"``, so the exit code
        below runs ahead of the reply and a write is committed before
        the client is told it exists. Rolled back and closed on any
        outcome else.
    """
    session = bind_request_subject(RequestSessionLocal(), principal.user_id)
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


RequestDB = Annotated[Session, Depends(get_request_db, scope="function")]


def require_org_member(
    *roles: str,
) -> Callable[..., Principal]:
    """Return a dependency admitting active organisation members.

    Args:
        *roles: The organisation roles admitted; any active role when
            empty.

    Returns:
        The dependency: an :class:`~app.auth.principals.OrgPrincipal`
        whose role is in *roles*, or 403 — ``not_a_member`` for a
        verified subject with no membership, ``forbidden`` for a
        project-only principal or a role outside *roles*.
    """
    def dependency(
        principal: Annotated[Principal, Depends(get_current_principal)],
    ) -> Principal:
        """Admit an organisation member with one of the given roles."""
        if isinstance(principal, ProjectPrincipal):
            _raise(
                403, "forbidden",
                "This route is for organisation members.",
            )
        assert isinstance(principal, OrgPrincipal)
        if roles and principal.role not in roles:
            _raise(
                403, "forbidden",
                "This route requires a different organisation role.",
            )
        return principal

    return dependency


#: The organisation-administrator dependency: owners and admins only.
require_org_admin: Callable[..., Principal] = require_org_member(
    "owner", "admin")


def require_project_member(
    project_id: uuid.UUID,
    principal: CurrentPrincipal,
) -> Principal:
    """Admit exactly this project's members (AC-3).

    An active ``project_members`` row for the named project, or an
    active ``org_members`` row for its organisation. Anything else —
    a sibling project of the same organisation, another
    organisation's project, a project id that does not exist — is one
    indistinguishable 404, so project ids are never enumerable.

    Args:
        project_id: The route's path parameter, injected by FastAPI.
        principal: The resolved principal from
            :func:`get_current_principal`.

    Returns:
        The principal, for the route to use.

    Raises:
        HTTPException: 404 ``not_found`` when the subject may not see
            this project. The 401/403 branches come from the principal
            dependency itself.
    """
    if not may_access_project(principal.user_id, project_id):
        logger.info("project access refused")
        _raise(404, "not_found", "No such project.")
    return principal
