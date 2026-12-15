"""The consent route (WO-07 AC-6).

One POST: a project member records their consent to the current
privacy notice, for one project, once. The notice's version is a
constant pinned here — next to nothing else that can drift — and its
text lives under ``legal/`` as ``privacy-notice-v{version}.md``; the
body may echo the version the caller is consenting to, and any other
value is a 422, because a consent must name the document its holder
saw. The user id never enters the body: it comes from the verified
principal, and a body that tries to name one — or anything else
unknown — is refused by ``extra="forbid"``.

An organisation member cannot consent for a client: the route is for
project members, and the database's own insert policy repeats the
same rule behind it (a project member inserts rows that name
themselves, alone). A foreign or missing project id is one
indistinguishable 404. A repeat returns the existing row and writes
nothing new — one row per user, project and version is a database
constraint, and the route treats its firing under a race the same
way: re-read, return what exists.
"""

from __future__ import annotations

import uuid
from typing import Final, Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.auth.dependencies import CurrentPrincipal, RequestDB
from app.auth.principals import ProjectPrincipal
from app.models import Consent

router = APIRouter(prefix="/api/v1")

#: The current privacy notice's version. The one constant that pins
#: what "the current notice" means; its text is
#: ``legal/privacy-notice-v{version}.md`` at the repository root.
PRIVACY_NOTICE_VERSION: Final = 1


class ConsentRequest(BaseModel):
    """The body of a consent recording.

    The project the consent is recorded for, and the notice version
    the caller is consenting to — which must be exactly the current
    one: a ``Literal`` pinned to the constant, so any other value is
    a 422 and not a quiet recording against a version nobody read.
    The user id is deliberately absent: it comes from the principal.
    """

    model_config = ConfigDict(strict=True, extra="forbid")

    # The one lax field, exactly as the admin bodies type their ids: a
    # UUID arrives as a JSON string and is parsed, never coerced from
    # another type.
    project_id: uuid.UUID = Field(strict=False)
    notice_version: Literal[PRIVACY_NOTICE_VERSION]  # type: ignore[valid-type]


class ConsentResponse(BaseModel):
    """One recorded consent, as its holder may see it."""

    id: uuid.UUID
    project_id: uuid.UUID
    user_id: uuid.UUID
    notice_version: int
    created_at: str


def _response(consent: Consent) -> ConsentResponse:
    """Render one consent row as the response model."""
    return ConsentResponse(
        id=consent.id,
        project_id=consent.project_id,
        user_id=consent.user_id,
        notice_version=consent.notice_version,
        created_at=consent.created_at.isoformat(),
    )


@router.post("/consents", response_model=None)
def record_consent(
    payload: ConsentRequest, principal: CurrentPrincipal, session: RequestDB,
) -> object:
    """Record one project member's consent to the current notice.

    The first recording answers 201 with the row; a repeat answers 200
    with the existing row and writes nothing at all. No
    ``consent.recorded`` event is written on either path: the
    append-only audit trail's insert policy admits organisation
    members only (WO-04's design, not this order's to widen), no
    client-facing route writes audit rows today, and the consent row
    is itself the durable, legally operative record of the fact — the
    comment at the write below says the same.

    Args:
        payload: The project id and the echoed current version.
        principal: The verified principal — a project member.
        session: The request session bound to that principal.

    Returns:
        The recorded consent.

    Raises:
        HTTPException: 403 for an organisation member — the route is
            for the person whose consent it is; 404 for a project the
            caller is not a member of, foreign and missing alike.
    """
    if not isinstance(principal, ProjectPrincipal):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "forbidden",
                "message": "This route is for project members.",
            })
    if payload.project_id not in principal.project_ids:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": "No such project."})
    existing = session.scalars(
        select(Consent).where(
            Consent.project_id == payload.project_id,
            Consent.user_id == principal.user_id,
            Consent.notice_version == PRIVACY_NOTICE_VERSION)
    ).first()
    if existing is not None:
        return _response(existing)
    consent = Consent(
        organisation_id=principal.organisation_id,
        project_id=payload.project_id,
        user_id=principal.user_id,
        notice_version=PRIVACY_NOTICE_VERSION,
    )
    session.add(consent)
    try:
        session.flush()
    except IntegrityError as error:
        # the unique pair lost a race: re-read and return what exists
        session.rollback()
        existing = session.scalars(
            select(Consent).where(
                Consent.project_id == payload.project_id,
                Consent.user_id == principal.user_id,
                Consent.notice_version == PRIVACY_NOTICE_VERSION)
        ).first()
        if existing is not None:
            return _response(existing)
        raise error
    # No audit_events row: the append-only audit trail's insert policy
    # admits organisation members only (WO-04), and widening it is not
    # this order's to do — the consent row is itself the durable,
    # legally operative record of the fact, on a table whose own
    # policies admit exactly the person whose consent it is.
    body = _response(consent).model_dump(mode="json")
    return JSONResponse(status_code=201, content=body)
