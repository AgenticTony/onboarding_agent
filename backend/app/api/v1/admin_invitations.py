"""Admin routes for invitations (WO-06 AC-4 and AC-5).

The organisation-side surface for invitations, hanging off a project
exactly as the project routes do: the same principal gates
(``require_org_member`` for the role split, ``require_project_member``
stacked behind it), the same one indistinguishable 404 for a foreign
or missing project id, the same request session under row-level
security, and the same audit seam — one :func:`record_event` call per
write, on the caller's session, inside the same transaction.

**The token.** Thirty-two random bytes from ``secrets``, URL-safe in
the link, stored only as its SHA-256. The raw value lives in this
module's local variables and in the creation response's body — the
one place it is ever returned (201, RFC 9110: the response content
describes and links to the created resource). No ``GET`` returns it,
no ``Location`` header carries it (proxies log headers), no log line
or audit row holds it: the log calls here name classes and ids, never
values, and the audit details carry the role and the expiry days
alone. A client principal never reaches any of this — the
organisation-member gate refuses every project-only principal with
403 before an id is probed.

**The status rule (owner-confirmed 2026-12-14).** The order's wording
says every invitation moves the project to ``invited``; the confirmed
rule this route implements is narrower and is recorded as a deviation
from that wording: a ``draft`` project moves to ``invited`` when its
first invitation is created, through the closed state machine with its
audit event, and a project in any other state keeps its status — the
invitation is created and no transition is attempted. No edge is added
to the table for this (``draft → invited`` already exists; nothing
else may reach ``invited``), and the move consults
:func:`transition_allowed` before it writes, so a table that no longer
carries the edge is refused with 409 having written nothing.
``archived`` answers 409 having written nothing at all. And the move
is raced exactly as ``PATCH`` races it: the project row is read
``FOR UPDATE``, so a second creation for the same project waits and
re-reads the committed status, and the write is still conditional on
the status that was checked — a project that left ``draft`` under the
request leaves the move undone, and the invitation is created without
it, because the confirmed rule keeps any non-draft status; only a
project that left ``draft`` for ``archived`` answers 409, and the
request session's rollback takes every write back out.

**One pending invitation per pair.** The pair is keyed on the
case-folded address (``Invitation.email_key``): a mailbox is one
mailbox however it was typed, two spellings cannot hold two live
tokens, and the display column keeps the address as entered — the
body validator refuses an address whose folded form would overflow
the key column, because folding can grow a string and the refusal
must be a 422, not a database error with the value in its log. The
route revokes the pair's earlier pending invitations — the update
carries the same null predicates as the select and records
``invitation.revoked`` events only for the ids it actually stamped
(``RETURNING``), the revoke route's own rule, so a row another writer
touched inside the window keeps that writer's stamp and this
request's silence — and the partial unique index over
``(project_id, email_key)`` is what guarantees the rule under a race:
two concurrent creations end with one row pending, and the loser that
slips past the revocation window is refused by the database and
answers 409, never a 500.

**Revocation** sets ``revoked_at`` conditionally — only where it is
null — so two concurrent revokes leave one stamp and one event, and a
request that changes nothing records nothing. An accepted invitation
is not revokable: acceptance is a fact about the world, and a row that
is both accepted and revoked would answer no question honestly.
"""

from __future__ import annotations

import datetime
import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.exc import DataError, IntegrityError

from app.audit.recorder import record_event
from app.auth.dependencies import (
    RequestDB,
    require_org_member,
    require_project_member,
)
from app.auth.principals import OrgPrincipal
from app.core.config import get_settings
from app.invitations.tokens import (
    build_invitation_url,
    generate_invitation_token,
    hash_invitation_token,
)
from app.models import Invitation, Project
from app.models.base import utcnow
from app.projects.statuses import transition_allowed

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/admin")

#: The longest email accepted: the ``invitations.email`` column's own
#: cap, so a value that passes pydantic can never die at the database.
_EMAIL_MAX_LENGTH = 255

#: The expiry window, in days: one (an invitation born expired would
#: hand back a one-time URL that is dead on arrival and can never be
#: reissued) to ninety, the order's maximum. The default lives in
#: settings, always inside this window.
_EXPIRY_MIN_DAYS = 1
_EXPIRY_MAX_DAYS = 90


class InvitationCreate(BaseModel):
    """The body of an invitation creation.

    Strict and closed, with the column's own cap on the email — and on
    its case-folded pair key, which is what the address costs in the
    database: case folding can grow a string (a single Greek iota with
    dialytika and tonos becomes three characters), so an address that
    fits the column raw can still overflow its key, and the refusal is
    a 422 here, before anything is written and before any value can
    reach a log line. The expiry is whole days inside the 1-90 window;
    absent means the setting's default. The role is deliberately not a
    body field: an invitation's role is ``client``, set by the route —
    the invitee's role is not the caller's to choose, and a body that
    tries to name one is refused by ``extra="forbid"`` (a 422 that the
    suite pins).
    """

    model_config = ConfigDict(
        strict=True, extra="forbid", str_strip_whitespace=True)

    email: EmailStr = Field(max_length=_EMAIL_MAX_LENGTH)
    expiry_in_days: int | None = Field(
        default=None, ge=_EXPIRY_MIN_DAYS, le=_EXPIRY_MAX_DAYS)

    @field_validator("email")
    @classmethod
    def _folded_form_fits_the_column(
            cls, value: EmailStr) -> EmailStr:
        """Refuse an address whose case-folded key exceeds the column.

        The message never carries the address: a validator's reason is
        structure, not data.

        Args:
            value: The validated address.

        Returns:
            The address, when its case-folded form fits the
            ``email_key`` column.

        Raises:
            ValueError: When the folded form would overflow the
                column — the pair key, not the display form, is what
                the database stores.
        """
        if len(value.casefold()) > _EMAIL_MAX_LENGTH:
            raise ValueError(
                "the address is too long once case-folded for its"
                " pair key")
        return value


class InvitationResponse(BaseModel):
    """One invitation, as an organisation member may see it.

    No token material: not the raw token (which nobody holds any
    more), and not the stored hash — the digest is a lookup key for
    acceptance, never a value to display.
    """

    id: uuid.UUID
    project_id: uuid.UUID
    email: EmailStr
    role: str
    expires_at: datetime.datetime
    created_at: datetime.datetime
    accepted_at: datetime.datetime | None
    revoked_at: datetime.datetime | None


class InvitationCreated(InvitationResponse):
    """A freshly created invitation, plus its URL — exactly once.

    The URL is the only form in which the raw token ever leaves the
    process, and this is the only response that carries it. Nothing
    can return it again: not the list, not a read, not an error.
    """

    invitation_url: str


def _response(invitation: Invitation) -> InvitationResponse:
    """Render one invitation row as the response model."""
    return InvitationResponse(
        id=invitation.id,
        project_id=invitation.project_id,
        email=invitation.email,
        role=invitation.role,
        expires_at=invitation.expires_at,
        created_at=invitation.created_at,
        accepted_at=invitation.accepted_at,
        revoked_at=invitation.revoked_at,
    )


@router.post(
    "/projects/{project_id}/invitations",
    response_model=InvitationCreated, status_code=201)
def create_invitation(
    project_id: uuid.UUID,
    payload: InvitationCreate,
    principal: Annotated[
        OrgPrincipal, Depends(require_org_member("owner", "admin", "analyst"))
    ],
    admitted: Annotated[object, Depends(require_project_member)],
    session: RequestDB,
) -> InvitationCreated:
    """Create one invitation and return its URL exactly once (201).

    The invitation is bound to one email and one role — ``client``,
    the only role this order's invitations carry — with an expiry the
    body may set anywhere in 1 to 90 days and the setting defaults to
    fourteen. A project that is ``archived`` answers 409 having
    written nothing. A ``draft`` project moves to ``invited`` through
    the closed state machine, with one audit event for the move; any
    other status is kept, no transition is attempted (the
    owner-confirmed rule the module docstring records as a deviation
    from the order's wording), and a ``draft`` project that left
    ``draft`` for a live status under this very request keeps that
    status and still gets its invitation. The pair's earlier pending
    invitations are revoked by the same transaction — each with its
    own ``invitation.revoked`` event naming the superseder's reason —
    and the database's partial unique index is what holds the
    one-pending rule if two creations race: the loser answers 409.

    Args:
        project_id: The route's project id.
        payload: The validated creation body.
        principal: An active ``owner``, ``admin`` or ``analyst``.
        admitted: The project-membership gate's principal, unused
            beyond its refusal.
        session: The request session bound to that principal.

    Returns:
        The created invitation and its URL — the one response that
        ever carries the token.

    Raises:
        HTTPException: 404 for a foreign or missing project id (the
            gates above); 409 for an archived project, for a move the
            closed table does not carry, or for a second pending
            invitation the pair's partial unique index refused; 503
            when the invitation URL base is not configured.
    """
    del admitted
    # FOR UPDATE, the PATCH route's own race guard: a second creation
    # for this project waits here and re-reads the committed status
    project = session.scalars(
        select(Project).where(Project.id == project_id).with_for_update()
    ).first()
    if project is None:
        # the second line: the gates have already answered the foreign
        # and missing ids alike, and the policies hide a foreign row
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": "No such project."})
    if project.status == "archived":
        raise HTTPException(
            status_code=409,
            detail={
                "code": "conflict",
                "message": (
                    "An archived project cannot receive an invitation."),
            })
    settings = get_settings()
    base = (settings.invitation_url_base or "").strip()
    if not base:
        # fail closed before any write: an invitation whose URL cannot
        # be built would burn the one response that carries the token
        logger.info(
            "invitation creation refused: the invitation URL base is"
            " not configured")
        raise HTTPException(
            status_code=503,
            detail={
                "code": "service_unavailable",
                "message": (
                    "The invitation link base is not configured."),
            })
    expiry_days = (
        payload.expiry_in_days
        if payload.expiry_in_days is not None
        else settings.invitation_default_expiry_days
    )
    # the pair's earlier pending invitations, keyed on the folded
    # address: revoked by this same transaction for a clean history.
    # The update carries the same null predicates the select did and
    # returns the ids it actually stamped, so a row another writer
    # revoked or accepted inside the window between the two statements
    # keeps that writer's stamp and gets no event from this request —
    # the revoke route's own rule. The partial unique index remains
    # the rule that holds under a race.
    email_key = payload.email.casefold()
    superseded_ids = session.scalars(
        select(Invitation.id).where(
            Invitation.project_id == project_id,
            Invitation.email_key == email_key,
            Invitation.accepted_at.is_(None),
            Invitation.revoked_at.is_(None),
        )
    ).all()
    stamped_ids: list[uuid.UUID] = []
    if superseded_ids:
        stamped_ids = list(session.scalars(
            update(Invitation)
            .where(Invitation.id.in_(superseded_ids),
                   Invitation.accepted_at.is_(None),
                   Invitation.revoked_at.is_(None))
            .values(revoked_at=utcnow(), updated_at=utcnow())
            .returning(Invitation.id)
        ).all())
    # generate, hash, discard: the raw token exists in these local
    # variables and in the response, and nowhere else
    token = generate_invitation_token()
    invitation = Invitation(
        organisation_id=principal.organisation_id,
        project_id=project_id,
        email=payload.email,
        email_key=email_key,
        role="client",
        token_hash=hash_invitation_token(token),
        expires_at=utcnow() + datetime.timedelta(days=expiry_days),
    )
    session.add(invitation)
    try:
        session.flush()
    except IntegrityError as error:
        # the race the revocation above cannot see: the partial unique
        # index refused a second pending row for the pair. The log
        # carries the class name only — no value from the request.
        logger.info(
            "invitation create refused by the database: %s",
            type(error).__name__)
        raise HTTPException(
            status_code=409,
            detail={
                "code": "conflict",
                "message": (
                    "An invitation for this address is already pending"
                    " for the project."),
            }) from error
    except DataError as error:
        # the backstop: a value that reached the flush too long for
        # its column (a future cap this route does not know about).
        # A 500 here would hand the unhandled-exception log a dump of
        # the statement's parameters — row values, on a public
        # repository's log — so the class name is all the log gets.
        logger.info(
            "invitation create refused by the database: %s",
            type(error).__name__)
        raise HTTPException(
            status_code=422,
            detail={
                "code": "validation_error",
                "message": (
                    "A value in the request does not fit its column."),
            }) from error
    if project.status == "draft":
        if not transition_allowed("draft", "invited"):
            # the closed table owns every legal move; a table without
            # this edge is refused before anything is written
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "conflict",
                    "message": (
                        "The project status table does not carry the"
                        " move to invited."),
                })
        # conditional on the status the move was checked against, the
        # same write PATCH performs
        moved = session.execute(
            update(Project)
            .where(Project.id == project_id,
                   Project.status == "draft")
            .values(status="invited", updated_at=utcnow())
        )
        if moved.rowcount == 1:
            session.expire(project, ["status", "updated_at"])
            record_event(
                session,
                organisation_id=principal.organisation_id,
                project_id=project_id,
                actor_user_id=principal.user_id,
                action="project.updated",
                object_type="project",
                object_id=str(project_id),
                details={
                    "fields": "status",
                    "status_from": "draft",
                    "status_to": "invited",
                },
            )
        else:
            # the project left draft under this request. Only archived
            # refuses: the confirmed rule keeps any other live status
            # and the invitation still stands
            current = session.scalars(
                select(Project.status).where(Project.id == project_id)
            ).scalar_one_or_none()
            if current == "archived":
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "conflict",
                        "message": (
                            "An archived project cannot receive an"
                            " invitation."),
                    })
    # the supersede events come first, so the trail reads in order:
    # the earlier row's revocation, then the new row's creation. Only
    # the ids the update actually stamped are recorded.
    for stamped_id in stamped_ids:
        record_event(
            session,
            organisation_id=principal.organisation_id,
            project_id=project_id,
            actor_user_id=principal.user_id,
            action="invitation.revoked",
            object_type="invitation",
            object_id=str(stamped_id),
            details={"reason": "superseded"},
        )
    record_event(
        session,
        organisation_id=principal.organisation_id,
        project_id=project_id,
        actor_user_id=principal.user_id,
        action="invitation.created",
        object_type="invitation",
        object_id=str(invitation.id),
        details={
            "role": invitation.role,
            "expiry_days": expiry_days,
            "superseded": len(stamped_ids),
        },
    )
    return InvitationCreated(
        id=invitation.id,
        project_id=invitation.project_id,
        email=invitation.email,
        role=invitation.role,
        expires_at=invitation.expires_at,
        created_at=invitation.created_at,
        accepted_at=invitation.accepted_at,
        revoked_at=invitation.revoked_at,
        invitation_url=build_invitation_url(base, token),
    )


@router.get(
    "/projects/{project_id}/invitations",
    response_model=list[InvitationResponse])
def list_invitations(
    project_id: uuid.UUID,
    principal: Annotated[OrgPrincipal, Depends(require_org_member())],
    admitted: Annotated[object, Depends(require_project_member)],
    session: RequestDB,
) -> list[InvitationResponse]:
    """List one project's invitations, without any token material.

    Open to every active organisation role, like every read. The rows
    are the project's, scoped by the route's own project filter and by
    row-level security behind it; the response model cannot carry the
    hash, and the raw token is in nobody's hands to return.

    Args:
        project_id: The route's project id.
        principal: Any active organisation member.
        admitted: The project-membership gate's principal, unused
            beyond its refusal.
        session: The request session bound to that principal.

    Returns:
        The project's invitations, oldest first, and nothing else.
    """
    del principal, admitted
    invitations = session.scalars(
        select(Invitation)
        .where(Invitation.project_id == project_id)
        .order_by(Invitation.created_at, Invitation.id)
    ).all()
    return [_response(invitation) for invitation in invitations]


@router.post(
    "/projects/{project_id}/invitations/{invitation_id}/revoke",
    response_model=InvitationResponse)
def revoke_invitation(
    project_id: uuid.UUID,
    invitation_id: uuid.UUID,
    principal: Annotated[
        OrgPrincipal, Depends(require_org_member("owner", "admin", "analyst"))
    ],
    admitted: Annotated[object, Depends(require_project_member)],
    session: RequestDB,
) -> InvitationResponse:
    """Revoke one invitation, idempotently and race-safely.

    The stamp is written conditionally — only where ``revoked_at`` is
    null — so the first call sets it and records exactly one
    ``invitation.revoked`` event, a concurrent or later call that
    changes no row writes nothing at all, and two revokes racing each
    other leave one stamp and one event. An invitation that has been
    accepted is not revokable: acceptance is a fact about the world,
    and a row both accepted and revoked would answer no question
    honestly. An invitation id that is foreign to the organisation,
    missing, or belongs to another project is one indistinguishable
    404: the id and project filters run on the request session, where
    the policies have already hidden every other organisation's rows
    on Postgres and the project filter covers the leg where they
    cannot.

    Args:
        project_id: The route's project id.
        invitation_id: The invitation to revoke.
        principal: An active ``owner``, ``admin`` or ``analyst``.
        admitted: The project-membership gate's principal, unused
            beyond its refusal.
        session: The request session bound to that principal.

    Returns:
        The invitation, with its ``revoked_at`` set or left as it was.

    Raises:
        HTTPException: 404 for a foreign, missing or cross-project
            invitation id (and for a foreign project id, from the
            gates above); 409 for an invitation that has been
            accepted.
    """
    del admitted
    invitation = session.scalars(
        select(Invitation).where(
            Invitation.id == invitation_id,
            Invitation.project_id == project_id,
        )
    ).first()
    if invitation is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "not_found",
                "message": "No such invitation."})
    if invitation.accepted_at is not None:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "conflict",
                "message": (
                    "An accepted invitation cannot be revoked."),
            })
    moved = session.execute(
        update(Invitation)
        .where(Invitation.id == invitation_id,
               Invitation.project_id == project_id,
               Invitation.accepted_at.is_(None),
               Invitation.revoked_at.is_(None))
        .values(revoked_at=utcnow(), updated_at=utcnow())
    )
    if moved.rowcount == 1:
        record_event(
            session,
            organisation_id=principal.organisation_id,
            project_id=project_id,
            actor_user_id=principal.user_id,
            action="invitation.revoked",
            object_type="invitation",
            object_id=str(invitation.id),
        )
    # expire either way: with no row changed, another writer may have
    # stamped or accepted the invitation after this request read it,
    # and the response must carry the committed truth, not the stale
    # snapshot this request loaded
    session.expire(invitation, ["revoked_at", "updated_at"])
    return _response(invitation)
