"""Project routes: what row-level security lets the caller see (WO-05).

Three read routes are the whole surface here — the admin API is
WO-06's. All of them run their queries through the request session
bound to the verified principal, so the list needs no ``WHERE``
clause at all: the policies decide which rows exist for this subject.
The detail route's 404s are indistinguishable between a foreign
project and a missing one, so project ids cannot be enumerated, and
the organisation route is the organisation-member-only one.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from app.auth.dependencies import (
    CurrentPrincipal,
    RequestDB,
    require_org_member,
    require_project_member,
)
from app.auth.principals import OrgPrincipal
from app.models import Organisation, Project

router = APIRouter(prefix="/api/v1")


class ProjectResponse(BaseModel):
    """One project, as a caller may see it."""

    id: uuid.UUID
    title: str
    status: str


@router.get("/projects", response_model=list[ProjectResponse])
def list_projects(
    principal: CurrentPrincipal, session: RequestDB,
) -> list[ProjectResponse]:
    """List the projects the caller's rows let them see.

    No scope is added to the statement: the request session runs as
    the verified subject under row-level security, and the policies
    are what an organisation member's whole organisation and a
    client's single project come from.

    Args:
        principal: The resolved principal (any member).
        session: The request session bound to that principal.

    Returns:
        The projects visible to the caller, and nothing else.
    """
    del principal  # the session already carries the principal's subject
    projects = session.scalars(
        select(Project).order_by(Project.created_at, Project.id)
    ).all()
    return [
        ProjectResponse(id=project.id, title=project.title,
                        status=project.status)
        for project in projects
    ]


@router.get("/projects/{project_id}", response_model=ProjectResponse)
def get_project(
    project_id: uuid.UUID,
    principal: Annotated[object, Depends(require_project_member)],
    session: RequestDB,
) -> ProjectResponse:
    """Answer one project, for a caller who may see it.

    Args:
        project_id: The route's project id; the dependency has
            already turned every foreign or missing id into one
            404, on both legs — row-level security remains the
            second line on Postgres.
        principal: The admitted principal.
        session: The request session bound to that principal.

    Returns:
        The project row the policies still let through — the second
        line behind the dependency's membership check.
    """
    del principal
    project = session.scalars(
        select(Project).where(Project.id == project_id)
    ).first()
    if project is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": "No such project."})
    return ProjectResponse(
        id=project.id, title=project.title, status=project.status)


class OrganisationResponse(BaseModel):
    """The caller's organisation."""

    id: uuid.UUID
    name: str


@router.get("/organisation", response_model=OrganisationResponse)
def my_organisation(
    principal: Annotated[
        OrgPrincipal, Depends(require_org_member())
    ],
    session: RequestDB,
) -> OrganisationResponse:
    """Answer the caller's organisation — organisation members only.

    The organisation-member-only route of this order: a client
    (project-only principal) is refused with 403 here, which is what
    proves the role split end to end.

    Args:
        principal: An active organisation member.
        session: The request session bound to that principal.

    Returns:
        The organisation row the policies let the member read.
    """
    organisation = session.scalars(
        select(Organisation).where(
            Organisation.id == principal.organisation_id)
    ).first()
    if organisation is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "not_found", "message": "No such organisation."})
    return OrganisationResponse(
        id=organisation.id, name=organisation.name)
