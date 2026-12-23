"""Admin routes for projects (WO-06 AC-2 and AC-3).

The organisation-side surface for projects: list, create, read one,
and patch. The role split, the request session and the audit seam are
the clients module's, with one addition — the per-project routes stack
``require_project_member`` (WO-05) behind the organisation-member
gate, so a foreign or missing project id is one indistinguishable 404
on both database legs: the dependency checks membership through the
service path, which is portable where row-level security is not
(SQLite), and the policies remain the second line on Postgres. A
project-only principal never reaches it — the organisation-member
gate refuses every client principal with 403 first, whatever id they
probe.

Creation names a client of the caller's own organisation or answers
the same 404 — never a 500 with the request's text in the error log:
the client row is read through the request session first (row-level
security already hides a foreign one on Postgres; the organisation
check covers the leg where it cannot), and the flush's integrity
refusal remains only as a backstop that answers the same 404 and logs
the exception's class name and nothing else.

``PATCH`` may set the status only through the closed state machine
(:mod:`app.projects.statuses`): a legal edge writes exactly one audit
event carrying the move, and an illegal edge answers 409 having
written nothing at all — not the status, not ``updated_at``, not an
event — because the check runs before any attribute is touched. A
status equal to the row's current status is no status change at all:
the patch saves its other fields and records no move, so a client
re-sending the whole editable form is never refused for the state it
already holds. And the move is raced safely: the row is read with
``FOR UPDATE`` on Postgres, so a second writer waits and checks
against the committed status, while on SQLite — where that clause is
a no-op — the status write itself is conditional on the status that
was checked and answers 409 when another writer moved it first.
"""

from __future__ import annotations

import datetime
import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.audit.recorder import record
from app.auth.dependencies import (
    RequestDB,
    require_org_member,
    require_project_member,
)
from app.auth.principals import OrgPrincipal
from app.models import Client, Project
from app.models.base import utcnow
from app.projects.statuses import STATES, transition_allowed

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/admin")

#: The longest description accepted: the column is unlimited ``Text``,
#: but a body without any cap is a body without a bound.
_DESCRIPTION_MAX_LENGTH = 20_000


class ProjectCreate(BaseModel):
    """The body of a project creation.

    Strict and closed, with the column's own caps: the client must
    belong to the caller's organisation, which the composite foreign
    key enforces and the route checks first, answering one
    indistinguishable 404 for a foreign or missing id. Whitespace is
    stripped, so a blank title is refused rather than stored.
    """

    model_config = ConfigDict(
        strict=True, extra="forbid", str_strip_whitespace=True)

    # JSON carries a uuid only as a string, and FastAPI validates a
    # body in python mode, where model-wide strictness would refuse
    # every string; this one field opts into lax coercion, which still
    # refuses a number, an object or a non-uuid string.
    client_id: uuid.UUID = Field(strict=False)
    title: str = Field(min_length=1, max_length=200)
    description: str | None = Field(
        default=None, max_length=_DESCRIPTION_MAX_LENGTH)


class ProjectUpdate(BaseModel):
    """The body of a project patch: at least one field, never an echo.

    Strict and closed; an empty body is a 422, because a patch that
    changes nothing has no audit-worthy meaning and no honest status
    answer. The status, when present, must name one of the eight
    states and is applied only through the state machine. An explicit
    ``null`` clears the description — the one nullable field — and is
    refused for the title and the status, which cannot be removed; an
    absent field is simply left alone.
    """

    model_config = ConfigDict(
        strict=True, extra="forbid", str_strip_whitespace=True)

    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(
        default=None, max_length=_DESCRIPTION_MAX_LENGTH)
    status: str | None = None

    @field_validator("title")
    @classmethod
    def _title_cannot_be_cleared(cls, value: str | None) -> str | None:
        """Refuse an explicit ``null``: the title cannot be removed."""
        if value is None:
            raise ValueError("the title cannot be removed")
        return value

    @field_validator("status")
    @classmethod
    def _known_status(cls, value: str | None) -> str | None:
        """Refuse a status outside the closed set, or its removal."""
        if value is None:
            raise ValueError("the status cannot be removed")
        if value not in STATES:
            raise ValueError("unknown project status")
        return value

    @model_validator(mode="after")
    def _at_least_one_field(self) -> ProjectUpdate:
        """Refuse a body that sets nothing at all."""
        if not self.model_fields_set:
            raise ValueError("at least one field must be set")
        return self


class ProjectResponse(BaseModel):
    """One project, as an organisation member may see it."""

    id: uuid.UUID
    client_id: uuid.UUID
    title: str
    description: str | None
    status: str
    created_at: datetime.datetime


def _response(project: Project) -> ProjectResponse:
    """Render one project row as the response model."""
    return ProjectResponse(
        id=project.id,
        client_id=project.client_id,
        title=project.title,
        description=project.description,
        status=project.status,
        created_at=project.created_at,
    )


@router.get("/projects", response_model=list[ProjectResponse])
def list_projects(
    principal: Annotated[OrgPrincipal, Depends(require_org_member())],
    session: RequestDB,
) -> list[ProjectResponse]:
    """List the projects the caller's organisation rows let them see.

    No scope is added to the statement: row-level security is what one
    organisation's project list comes from.

    Args:
        principal: Any active organisation member.
        session: The request session bound to that principal.

    Returns:
        The projects visible to the caller, and nothing else.
    """
    del principal  # the session already carries the principal's subject
    projects = session.scalars(
        select(Project).order_by(Project.created_at, Project.id)
    ).all()
    return [_response(project) for project in projects]


@router.post("/projects", response_model=ProjectResponse, status_code=201)
def create_project(
    payload: ProjectCreate,
    principal: Annotated[
        OrgPrincipal, Depends(require_org_member("owner", "admin", "analyst"))
    ],
    session: RequestDB,
) -> ProjectResponse:
    """Create one project in the caller's organisation (201, RFC 9110).

    A project starts in ``draft`` — the model's default and the head
    of the status line — and may name a client of the caller's own
    organisation only. A foreign or missing client id is one
    indistinguishable 404: the policies hide a foreign client on
    Postgres, the organisation check covers the SQLite leg, and the
    composite foreign key at the flush is the backstop that answers
    the same 404 — with the exception's class name in the log and
    never the request's text.

    Args:
        payload: The validated creation body.
        principal: An active ``owner``, ``admin`` or ``analyst``.
        session: The request session bound to that principal.

    Returns:
        The created project, described in the response body.
    """
    client = session.scalars(
        select(Client).where(Client.id == payload.client_id)
    ).first()
    if client is None or client.organisation_id != principal.organisation_id:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": "No such client."})
    try:
        project = Project(
            organisation_id=principal.organisation_id,
            client_id=payload.client_id,
            title=payload.title,
            description=payload.description,
        )
        session.add(project)
        session.flush()
    except IntegrityError as error:
        # The backstop: a client id that passed the read but not the
        # composite foreign key. The log carries the class name only —
        # the request's title and description never reach a line.
        logger.info(
            "project create refused by the database: %s",
            type(error).__name__)
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": "No such client."},
        ) from error
    record(
        session,
        organisation_id=principal.organisation_id,
        project_id=project.id,
        actor_type="org_member",
        actor_user_id=principal.user_id,
        action="project.created",
        object_type="project",
        object_id=str(project.id),
    )
    return _response(project)


@router.get(
    "/projects/{project_id}", response_model=ProjectResponse)
def get_project(
    project_id: uuid.UUID,
    principal: Annotated[OrgPrincipal, Depends(require_org_member())],
    admitted: Annotated[object, Depends(require_project_member)],
    session: RequestDB,
) -> ProjectResponse:
    """Answer one project, for a caller who may see it.

    The membership gate has already turned every foreign or missing id
    into one 404 — on both legs — and row-level security is the second
    line behind it.

    Args:
        project_id: The route's project id.
        principal: Any active organisation member.
        admitted: The project-membership gate's principal, unused
            beyond its refusal.
        session: The request session bound to that principal.

    Returns:
        The project row the policies still let through.
    """
    del principal, admitted
    project = session.scalars(
        select(Project).where(Project.id == project_id)
    ).first()
    if project is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": "No such project."})
    return _response(project)


@router.patch(
    "/projects/{project_id}", response_model=ProjectResponse)
def update_project(
    project_id: uuid.UUID,
    payload: ProjectUpdate,
    principal: Annotated[
        OrgPrincipal, Depends(require_org_member("owner", "admin", "analyst"))
    ],
    admitted: Annotated[object, Depends(require_project_member)],
    session: RequestDB,
) -> ProjectResponse:
    """Patch one project: fields, and the status through the machine.

    An illegal status move is a 409 that writes nothing: the check
    runs before any attribute is touched, so the row, its
    ``updated_at`` and the audit trail are all exactly as they were.
    A status equal to the current one is not a move and never refuses
    the patch. A concurrent move is raced safely: on Postgres the row
    is read ``FOR UPDATE``, so a second writer waits and re-checks
    against the committed status; on SQLite, where that clause is a
    no-op, the status write is conditional on the checked status and
    answers 409 when another writer moved the row first.

    Args:
        project_id: The route's project id.
        payload: The validated patch body; at least one field set.
        principal: An active ``owner``, ``admin`` or ``analyst``.
        admitted: The project-membership gate's principal, unused
            beyond its refusal.
        session: The request session bound to that principal.

    Returns:
        The updated project.

    Raises:
        HTTPException: 404 for a foreign or missing id (the gates
            above); 409 for a status move the closed table refuses or
            that another writer's move has made stale.
    """
    del admitted
    project = session.scalars(
        select(Project).where(Project.id == project_id).with_for_update()
    ).first()
    if project is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": "No such project."})
    current_status = project.status
    changed: list[str] = []
    if payload.title is not None:
        project.title = payload.title
        changed.append("title")
    if "description" in payload.model_fields_set:
        # an explicit null clears the one nullable field; an absent
        # one leaves it alone
        project.description = payload.description
        changed.append("description")
    status_move: tuple[str, str] | None = None
    if payload.status is not None and payload.status != current_status:
        if not transition_allowed(current_status, payload.status):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "conflict",
                    "message": (
                        "The project status cannot move from"
                        f" {current_status} to {payload.status}."),
                })
        status_move = (current_status, payload.status)
    if not changed and status_move is None:
        # nothing effectively changes — the row and the audit trail
        # stay exactly as they are
        return _response(project)
    details: dict[str, str] = {}
    if status_move is not None:
        # conditional on the status the move was checked against: on
        # Postgres the row lock already serialised the writers, and on
        # SQLite this is what refuses a move off a status another
        # writer changed after this read
        moved = session.execute(
            update(Project)
            .where(Project.id == project_id,
                   Project.status == status_move[0])
            .values(status=status_move[1], updated_at=utcnow())
        )
        if moved.rowcount != 1:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "conflict",
                    "message": (
                        "The project status changed while the request"
                        " was being applied."),
                })
        session.expire(project, ["status", "updated_at"])
        details["status_from"] = status_move[0]
        details["status_to"] = status_move[1]
        changed.append("status")
    details["fields"] = ",".join(sorted(changed))
    session.flush()
    record(
        session,
        organisation_id=principal.organisation_id,
        project_id=project.id,
        actor_type="org_member",
        actor_user_id=principal.user_id,
        action="project.updated",
        object_type="project",
        object_id=str(project.id),
        details=details,
    )
    return _response(project)
