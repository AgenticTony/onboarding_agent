"""The authenticated caller's own identity (WO-05).

``GET /api/v1/auth/me`` answers with the principal the membership
rows justify — the one place a caller can see what the server
resolved them to. Every field comes from the database, never from a
token claim: a caller whose ``user_metadata`` claims another role or
organisation sees exactly their rows here.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.auth.dependencies import CurrentPrincipal
from app.auth.principals import OrgPrincipal

router = APIRouter(prefix="/api/v1/auth")


class MeResponse(BaseModel):
    """What the caller was resolved to."""

    user_id: uuid.UUID
    kind: str = Field(description="'org_member' or 'project_member'")
    role: str
    organisation_id: uuid.UUID
    project_ids: list[uuid.UUID] = Field(
        default_factory=list,
        description="The projects an active membership names; empty"
                    " for an organisation member, who sees them all",
    )


@router.get("/me", response_model=MeResponse)
def me(principal: CurrentPrincipal) -> MeResponse:
    """Answer with the resolved principal.

    Args:
        principal: The membership-row principal of the verified token.

    Returns:
        The caller's user id, membership kind, role and scope, all
        from the database.
    """
    if isinstance(principal, OrgPrincipal):
        return MeResponse(
            user_id=principal.user_id,
            kind="org_member",
            role=principal.role,
            organisation_id=principal.organisation_id,
            project_ids=[],
        )
    return MeResponse(
        user_id=principal.user_id,
        kind="project_member",
        role=principal.role,
        organisation_id=principal.organisation_id,
        project_ids=sorted(principal.project_ids),
    )
