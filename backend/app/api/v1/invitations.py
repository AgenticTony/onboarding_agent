"""The client-facing invitation routes: preview and accept (WO-07).

The other half of the invitation surface: the admin routes create,
list and revoke; these two are what the person holding the link
calls. Preview is anonymous — it happens before any sign-in — and
answers what the link opens, with the mailbox masked to its holder's
eye. Acceptance takes a verified session, checks that the session's
Supabase-confirmed address is the invitation's, and opens exactly one
door: one membership, one stamp, one event.

**One refusal, one body.** Every refusal — wrong address,
unconfirmed address, unknown token, expired, revoked, accepted by
someone else, a token of the wrong shape, an account already active in
another organisation, a suspended membership for this very project —
answers the same generic 403, byte for byte, and writes nothing: not
a membership, not a stamp, not an event. The 404 preview answers for
an unknown token is generic the same way. A caller who cannot tell
which refusal they met cannot enumerate invitations, probe addresses
or learn anything about another organisation.

**The order the request runs in.** The session is verified first (a
401 consumes no allowance), then the limiter runs, then the token is
looked up — no lookup happens before the limiter has spoken, and
attempts are counted whether the token is known or not. Within the
lookup, everything before the stamp is a read: the confirmed address
comes from the cache or the one Admin API seam (an outage is a loud
503 that writes nothing, and no address ever reaches a log line), the
one-organisation rule is checked against the subject's active rows on
both membership tables, and a suspended membership row for this
project is refused without being reactivated — a suspension is the
organisation's decision, not this route's to reverse.

**The stamp is a compare-and-set.** One conditional ``UPDATE`` — not
accepted, not revoked, not expired *at the moment of the stamp* — is
the arbiter: the request that stamps exactly one row writes the
membership and its one ``invitation.accepted`` event in the same
transaction; a request whose stamp touched nothing rolls back and
either finds its own earlier acceptance (the repeat: 200 with the
same project id, nothing new written) or answers the generic 403.
Two users racing the same invitation twenty times end with exactly
one membership, one stamp and one event.

**The service path.** Both routes run on the service factory: preview
has no principal to bind a request session to, and acceptance's own
work precedes the membership that would authorise one — the row-level
policies leave ``invitations`` invisible to every client role, and
that is exactly why the digest lookup belongs here, scoped by the
token alone. The address route runs on it too, for the same reason.

**The address route (WO-10).** ``POST /api/v1/invitations/address`` is
the preview's twin for the server that signs a client in (ADR-032): it
takes the same token body, sits behind the preview's own budgets and
answers the same generic 404 — and where the preview answers the
project, the organisation and a masked mailbox, it answers the invited
address, one field and nothing else, for an invitation the preview
calls ``valid`` or ``used``. It is called server to server by the
frontend's sign-in route and is never in the browser bridge's
allowlist, so the address never reaches a browser. Whoever holds a
live link and calls this API directly can learn the address, which
ADR-032 accepts in exchange for the client never typing one. Like the
preview it writes nothing, and no address reaches a log line.
"""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit.recorder import record
from app.auth.dependencies import VerifiedSubject
from app.core import ratelimit
from app.core.config import Settings, get_settings
from app.core.database import SessionLocal
from app.integrations.supabase_admin import (
    SupabaseAdminError,
    get_confirmed_email,
)
from app.invitations import confirmations
from app.invitations.tokens import TOKEN_LENGTH, hash_invitation_token
from app.models import (
    Invitation,
    Organisation,
    OrgMember,
    Project,
    ProjectMember,
)
from app.models.base import utcnow

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1")

#: The hard cap on the presented token's length: a value beyond a few
#: hundred characters is not a token trying to be accepted, and the
#: refusal is a 422 before anything else — before the limiter, before
#: any query. Within the cap, shape is judged after the limiter.
_TOKEN_MAX_LENGTH = 300

#: The one generic preview refusal: a token the database does not
#: know, or a string that is not a token's shape. Identical bytes for
#: every caller, so nothing is enumerable.
_PREVIEW_REFUSAL_DETAIL = {
    "code": "not_found", "message": "No such invitation."}

#: The one generic acceptance refusal, returned from every path that
#: refuses — the constant this module's contract pins.
_ACCEPT_REFUSAL_DETAIL = {
    "code": "forbidden",
    "message": "The invitation cannot be accepted."}

#: The one 429 body: the same whether the token was valid or not.
_RATE_LIMITED_DETAIL = {
    "code": "too_many_requests",
    "message": "Too many attempts; try again later."}


class TokenBody(BaseModel):
    """The body of a preview or acceptance: the token alone.

    Strict and closed, with the hard length cap and printable ASCII
    only; no field of any other kind exists, and an unknown one is a
    422. Whitespace is not stripped on purpose: a padded string is not
    a token's shape, and the shape refusal — not a silent repair — is
    the honest answer. A real token is URL-safe base64, every byte of
    which is printable ASCII, so anything else is not a token trying to
    be presented: refused before any budget is touched, exactly like an
    over-long value, so a value from outside a token's world consumes
    no allowance.
    """

    model_config = ConfigDict(strict=True, extra="forbid")

    token: str = Field(max_length=_TOKEN_MAX_LENGTH)

    @field_validator("token")
    @classmethod
    def _printable_ascii_only(cls, value: str) -> str:
        """Refuse a value with any byte outside printable ASCII.

        The message never carries the value: the reason is
        structure, not data.

        Args:
            value: The presented token text.

        Returns:
            The value, when every character is printable ASCII
            (0x20 through 0x7E).

        Raises:
            ValueError: When any character is not — non-ASCII, or a
                control character, both of which are not a token
                trying to be accepted.
        """
        (all(0x20 <= ord(character) <= 0x7E for character in value)
         or (_raise_value_error("the token carries a character outside"
                                " printable ASCII")))
        return value


class InvitationPreview(BaseModel):
    """What a link opens, for the person holding it — and no more.

    The masked email keeps the local part's first character and the
    whole domain: the mailbox's holder recognises their address, and
    nobody else learns it.
    """

    project_title: str
    organisation_name: str
    masked_email: str
    status: str


class AcceptanceResponse(BaseModel):
    """What an acceptance returns: the opened project, alone."""

    project_id: uuid.UUID


class InvitationAddress(BaseModel):
    """What the address route returns: the invited address, alone.

    Answered only to the server that signs a client in (WO-10), never
    to a browser: the route is not in the frontend bridge's allowlist.
    """

    email: str


def looks_like_token(text: str) -> bool:
    """Return whether *text* has the shape of an invitation token.

    Length and alphabet, nothing more: 43 characters of the URL-safe
    base64 alphabet that encode 32 random bytes. A string of the wrong
    shape never reaches a query.

    Args:
        text: The presented value.

    Returns:
        True when the shape is exactly a token's.
    """
    return len(text) == TOKEN_LENGTH and all(
        character in
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        for character in text
    )


def mask_email(email: str) -> str:
    """Mask one address to its holder's eye.

    The local part keeps its first character, three stars follow, the
    domain stays whole: ``first.client@example.com`` becomes
    ``f***@example.com``.

    Args:
        email: The address as stored on the invitation.

    Returns:
        The masked form.
    """
    local, _, domain = email.partition("@")
    return f"{local[:1]}***@{domain}"


#: The statuses in which an invitation can still be signed into, and so
#: in which the address route answers. ``used`` is among them because the
#: link is also how the person who accepted an invitation comes back
#: (ADR-032).
_SIGNABLE_STATUSES = frozenset({"valid", "used"})


def _invitation_status(invitation: Invitation) -> str:
    """Name one invitation's state as the person holding the link meets it.

    One definition for every route that asks: the preview answers it and
    the address route decides by it, so the two can never disagree about
    what a link opens. The order is the rule. An invitation that was
    accepted is ``used`` whatever else happened to it afterwards — the
    acceptance route answers for the accepting user alone, expiry or
    not. Then revoked, then expired, then ``valid``.

    Args:
        invitation: The invitation row.

    Returns:
        One of ``valid``, ``expired``, ``revoked`` or ``used``.
    """
    if invitation.accepted_at is not None:
        return "used"
    if invitation.revoked_at is not None:
        return "revoked"
    if invitation.expires_at <= utcnow():
        return "expired"
    return "valid"


def _raise_value_error(message: str) -> None:
    """Raise a pydantic validator's refusal.

    Args:
        message: The static reason, carrying no value from the
            request.
    """
    raise ValueError(message)


def _refuse_preview() -> None:
    """Answer the one generic preview refusal."""
    raise HTTPException(
        status_code=404, detail=dict(_PREVIEW_REFUSAL_DETAIL))


def _refuse_accept() -> None:
    """Answer the one generic acceptance refusal."""
    raise HTTPException(
        status_code=403, detail=dict(_ACCEPT_REFUSAL_DETAIL))


def _enforce_limits(
    action: str, address: str, token: str, settings: Settings,
) -> None:
    """Run the limiter for one request, answering its verdict.

    Args:
        action: The route's scope — ``preview`` or ``accept``.
        address: The resolved source address.
        token: The presented token text.
        settings: The application settings.

    Raises:
        HTTPException: 429 with the exact ``Retry-After`` seconds when
            either budget is exhausted; 503 when the limiter's own
            state cannot be written — fail closed, like every outage.
    """
    try:
        decision = ratelimit.enforce_invitation_rate_limits(
            action=action, address=address, token=token,
            settings=settings)
    except ratelimit.RateLimiterUnavailable:
        logger.error("rate limiter unavailable: refusing closed")
        raise HTTPException(
            status_code=503,
            detail={
                "code": "service_unavailable",
                "message": "The service is temporarily unavailable.",
            }) from None
    if not decision.allowed:
        raise HTTPException(
            status_code=429, detail=dict(_RATE_LIMITED_DETAIL),
            headers={"Retry-After": str(decision.retry_after)})


@router.post(
    "/invitations/preview", response_model=InvitationPreview)
def preview_invitation(payload: TokenBody, request: Request) -> InvitationPreview:
    """Answer what one invitation link opens, to its holder alone.

    Anonymous: no session, no membership, no principal — the person
    holding the link sees what it opens before they sign in. The four
    fields and nothing else: the project's title, the organisation's
    name, the masked email, and one of ``valid``, ``expired``,
    ``revoked`` or ``used``. A token the database does not know is a
    generic 404; a string that is not a token's shape is the same 404
    without a query; a value over the cap is a 422 before anything.
    Past either rate budget the answer is 429 with ``Retry-After``.

    Args:
        payload: The token body.
        request: The inbound request, for the source address.

    Returns:
        The preview — four fields, no other.
    """
    settings = get_settings()
    address = ratelimit.resolve_client_address(request, settings)
    _enforce_limits("preview", address, payload.token, settings)
    if not looks_like_token(payload.token):
        _refuse_preview()
    digest = hash_invitation_token(payload.token)
    with SessionLocal() as session:
        row = session.execute(
            select(
                Invitation, Project.title, Organisation.name)
            .join(
                Project,
                Project.id == Invitation.project_id)
            .join(
                Organisation,
                Organisation.id == Project.organisation_id)
            .where(Invitation.token_hash == digest)
        ).first()
    if row is None:
        _refuse_preview()
    invitation, title, organisation_name = row
    return InvitationPreview(
        project_title=title,
        organisation_name=organisation_name,
        masked_email=mask_email(invitation.email),
        status=_invitation_status(invitation),
    )


@router.post(
    "/invitations/address", response_model=InvitationAddress)
def invitation_address(
    payload: TokenBody, request: Request,
) -> JSONResponse:
    """Answer the invited address of one live invitation (WO-10 AC-7).

    The preview's twin, for the server that signs a client in and never
    for a browser. Anonymous, like the preview; the same token body, with
    the token in the body and nowhere else; the preview's own two rate
    budgets, spent from the same rows; the same refusal for a token the
    database does not know, a string that is not a token's shape, and
    every invitation the preview does not call ``valid`` or ``used`` —
    expired, revoked — byte for byte, so a caller learns nothing about
    which it met. For a live invitation it answers the address, one
    field and nothing else, and writes nothing.

    The answer is personal data, so it is returned as a ``JSONResponse``
    the route builds itself — sent as-is, per FastAPI's own
    documentation for returning a response directly — carrying
    ``cache-control: no-store``, while the decorator's ``response_model``
    still documents the one field. The dependencies are the preview's
    own, in the preview's order, with nothing added and nothing between:
    like the preview, the route needs no request session, because it
    writes nothing.

    Args:
        payload: The token body.
        request: The inbound request, for the source address.

    Returns:
        The invited address, alone, in a response that forbids caching.

    Raises:
        HTTPException: 429 with ``Retry-After`` past either of the
            preview's budgets; 503 when the limiter's own state cannot
            be written; 404 — the preview's generic one — for an
            expired, revoked or unknown invitation and for a token of
            the wrong shape.
    """
    settings = get_settings()
    address = ratelimit.resolve_client_address(request, settings)
    _enforce_limits("preview", address, payload.token, settings)
    if not looks_like_token(payload.token):
        _refuse_preview()
    digest = hash_invitation_token(payload.token)
    with SessionLocal() as session:
        invitation = session.scalars(
            select(Invitation).where(Invitation.token_hash == digest)
        ).first()
    if (invitation is None
            or _invitation_status(invitation) not in _SIGNABLE_STATUSES):
        # The reason is never named: unknown, expired and revoked are one
        # answer, and neither the address nor the token is logged.
        _refuse_preview()
    answer = InvitationAddress(email=invitation.email)
    return JSONResponse(
        content=answer.model_dump(mode="json"),
        headers={"cache-control": "no-store"})


@router.post(
    "/invitations/accept", response_model=AcceptanceResponse)
def accept_invitation(
    payload: TokenBody, subject: VerifiedSubject, request: Request,
) -> AcceptanceResponse:
    """Accept one invitation and return the project it opened.

    The session is verified first — a 401 consumes no allowance — then
    the limiter runs, then the token is looked up. The confirmed
    address comes from the cache or the one Admin API seam and must,
    trimmed and case-folded, be the invitation's mailbox. The subject
    may hold no active row in another organisation, and a suspended
    membership row for this project is refused, not reactivated. The
    stamp is a compare-and-set judged at the moment it lands; the
    request that stamps exactly one row writes the membership and one
    ``invitation.accepted`` event with it; the accepting user's repeat
    call returns the same project id having written nothing new. Every
    refusal is the same generic 403 and writes nothing at all.

    Args:
        payload: The token body.
        subject: The verified session's subject id.
        request: The inbound request, for the source address.

    Returns:
        The accepted project's id.

    Raises:
        HTTPException: 401 with ``WWW-Authenticate`` without a session
            (from the dependency); 429 with ``Retry-After`` past
            either budget; 503 when the confirmation lookup or the
            limiter is unavailable; 403 — one body — for every
            refusal; 200 also for the accepting user's repeat call.
    """
    settings = get_settings()
    address = ratelimit.resolve_client_address(request, settings)
    _enforce_limits("accept", address, payload.token, settings)
    if not looks_like_token(payload.token):
        _refuse_accept()
    # the confirmed address: the cache first, the seam on a miss, and
    # never a cached refusal. An outage is loud and writes nothing.
    email = confirmations.cached_address(subject)
    if email is None:
        try:
            email = get_confirmed_email(subject)
        except SupabaseAdminError as error:
            logger.error(
                "confirmation lookup unavailable: %s",
                type(error).__name__)
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "service_unavailable",
                    "message": "The service is temporarily unavailable.",
                }) from error
        if email is None:
            logger.info(
                "invitation acceptance refused: unconfirmed address")
            _refuse_accept()
        confirmations.remember_address(subject, email)
    email_key = email.strip().casefold()
    project_id = _perform_acceptance(
        subject=subject, digest=hash_invitation_token(payload.token),
        email_key=email_key)
    if project_id is None:
        _refuse_accept()
    return AcceptanceResponse(project_id=project_id)


#: The advisory-lock class id that namespaces acceptance
#: serialisation: any stable constant; the subject id is the other
#: half of the key.
_ACCEPTANCE_LOCK_CLASS = 0x57_07


def _acquire_acceptance_lock(session: Session, subject: uuid.UUID) -> None:
    """Serialise acceptance per subject, before the transaction's reads.

    ``pg_advisory_xact_lock(classid, objid)`` — transaction-scoped,
    released at the commit or rollback of the transaction that took
    it, never before: the second acceptance of the same subject waits
    here and then reads the first's committed world. Both keys are
    cast to integer, the two-argument form's own type, and the
    subject's first four bytes masked to 31 bits are the objid — any
    stable derivation would do, because a collision with another
    subject only over-serialises, never under-serialises the subject
    that matters. On any non-PostgreSQL dialect this is a documented
    no-op: SQLite's one writer at a time refuses one of two racing
    transactions instead.

    Args:
        session: The open service session, at the transaction's start.
        subject: The verified subject whose acceptance is serialised.
    """
    from sqlalchemy import text as _text

    from app.core.database import get_engine

    if get_engine().dialect.name != "postgresql":
        return
    session.execute(_text(
        "SELECT pg_advisory_xact_lock("
        "CAST(:class_id AS integer), CAST(:subject_id AS integer))"), {
            "class_id": _ACCEPTANCE_LOCK_CLASS,
            "subject_id": (
                int.from_bytes(subject.bytes[:4], "big") & 0x7FFFFFFF),
        })


def _perform_acceptance(
    *, subject: uuid.UUID, digest: str, email_key: str,
) -> uuid.UUID | None:
    """Run the acceptance's database work on the service path.

    One transaction: read the invitation by digest, refuse every way
    there is to refuse, stamp conditionally, and write the membership
    and the one audit event only when exactly one row was stamped. A
    lost race re-reads: the subject's own earlier acceptance is the
    repeat (the caller answers 200); anything else is a refusal.

    The transaction is serialised per subject (PostgreSQL:
    transaction-level advisory lock, below) before its first read,
    because the one-organisation check alone loses a race: two
    concurrent acceptances of two invitations into two organisations
    both read "no active row elsewhere", both stamp, both write —
    two memberships in two organisations, the account then
    ambiguous and locked out of both, exactly what the rule exists
    to prevent, with no route able to repair it. Under the lock the
    second acceptance re-reads the first's committed membership and
    refuses. SQLite needs no lock of its own: its single writer
    refuses one of the two racing transactions instead.

    Args:
        subject: The verified session's subject id.
        digest: The presented token's SHA-256 hexdigest.
        email_key: The confirmed address, trimmed and case-folded.

    Returns:
        The accepted project's id, or ``None`` when the acceptance is
        refused.
    """
    for attempt in range(2):
        try:
            with SessionLocal() as session:
                _acquire_acceptance_lock(session, subject)
                invitation = session.scalars(
                    select(Invitation).where(
                        Invitation.token_hash == digest)
                ).first()
                if invitation is None:
                    session.rollback()
                    return None
                if invitation.accepted_at is not None:
                    if invitation.accepted_by_user_id == subject:
                        session.rollback()
                        return invitation.project_id
                    session.rollback()
                    return None
                if (invitation.revoked_at is not None
                        or invitation.expires_at <= utcnow()
                        or invitation.email_key != email_key):
                    session.rollback()
                    return None
                if not _membership_allows(session, subject, invitation):
                    return None
                existing = session.scalars(
                    select(ProjectMember).where(
                        ProjectMember.project_id == invitation.project_id,
                        ProjectMember.user_id == subject)
                ).first()
                now = utcnow()
                stamped = session.execute(
                    update(Invitation)
                    .where(
                        Invitation.id == invitation.id,
                        Invitation.accepted_at.is_(None),
                        Invitation.revoked_at.is_(None),
                        Invitation.expires_at > now)
                    .values(
                        accepted_at=now,
                        accepted_by_user_id=subject,
                        updated_at=now)
                    .returning(Invitation.id)
                ).first()
                if stamped is None:
                    # the state changed under this request: the repeat
                    # rule and the generic refusal both re-read here
                    session.rollback()
                    fresh = session.scalars(
                        select(Invitation).where(
                            Invitation.token_hash == digest)
                    ).first()
                    if (fresh is not None
                            and fresh.accepted_by_user_id == subject):
                        return fresh.project_id
                    return None
                if existing is None:
                    session.add(ProjectMember(
                        id=uuid.uuid4(),
                        organisation_id=invitation.organisation_id,
                        project_id=invitation.project_id,
                        user_id=subject,
                        role=invitation.role,
                        status="active",
                    ))
                record(
                    session,
                    organisation_id=invitation.organisation_id,
                    project_id=invitation.project_id,
                    actor_type="client",
                    actor_user_id=subject,
                    action="invitation.accepted",
                    object_type="invitation",
                    object_id=str(invitation.id),
                    details={"role": invitation.role},
                )
                session.commit()
                return invitation.project_id
        except IntegrityError as error:
            # the membership's unique pair lost a race this request's
            # reads could not see — the second attempt re-reads the
            # committed world. The log names the class only.
            logger.info(
                "invitation accept raced on membership: %s",
                type(error).__name__)
            if attempt == 1:
                return None
    return None


def _membership_allows(
    session: Session, subject: uuid.UUID, invitation: Invitation,
) -> bool:
    """Check the subject's memberships against the one-organisation rule.

    An active row in another organisation refuses — the account still
    works there, and nothing is written here. A membership row for
    this very project and subject that is not active refuses too —
    a suspension is the organisation's decision, and this route does
    not reverse it. Every refusal line names its category alone: the
    subject and the project are personal data in a public
    repository's log, the request id already correlates a line to
    its request, and the audit rows carry the actor.

    Args:
        session: The open service session.
        subject: The verified subject.
        invitation: The invitation being accepted.

    Returns:
        True when the subject's rows allow this acceptance.
    """
    other_org = session.scalars(
        select(OrgMember.organisation_id).where(
            OrgMember.user_id == subject,
            OrgMember.status == "active",
            OrgMember.organisation_id != invitation.organisation_id)
    ).first()
    if other_org is not None:
        logger.info(
            "invitation acceptance refused: subject active in another"
            " organisation")
        return False
    other_project_org = session.scalars(
        select(ProjectMember.organisation_id).where(
            ProjectMember.user_id == subject,
            ProjectMember.status == "active",
            ProjectMember.organisation_id != invitation.organisation_id)
    ).first()
    if other_project_org is not None:
        logger.info(
            "invitation acceptance refused: subject active in another"
            " organisation")
        return False
    row = session.scalars(
        select(ProjectMember.status).where(
            ProjectMember.project_id == invitation.project_id,
            ProjectMember.user_id == subject)
    ).first()
    if row is not None and row != "active":
        logger.warning(
            "invitation acceptance refused: suspended project member")
        return False
    return True
