"""The organisation's audit read and export (WO-26 S1).

``GET /api/v1/admin/audit`` lists the caller's organisation's events,
filtered by project, actor, action and an aware-anchored date range —
``from`` inclusive, ``to`` exclusive — under the one fixed order,
paged by cursor. ``GET /api/v1/admin/audit/export?format=json|csv``
carries the same filter's rows as one attachment, whole or refused.
Both are for any active organisation member — a ``viewer`` included —
because the trail is the organisation's own record of itself; a
project member is refused at the gate, and a filter naming a project
the caller cannot see answers one 404, never an empty page: an empty
page would assert that nothing happened in a project the caller
cannot see, which is a claim the portal is in no position to make.

Every parameter is validated by the query models — closed, capped,
typed — and the cursors are opaque positions the reader issued. No
event is recorded for a read of the trail: reads change nothing, and
an audit of audit reads is its own order's question.
"""

from __future__ import annotations

import csv
import datetime
import io
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)
from sqlalchemy import Select

from app.audit import reader
from app.auth.dependencies import RequestDB, require_org_member
from app.auth.principals import OrgPrincipal, may_access_project

router = APIRouter(prefix="/api/v1/admin")

# Both shapes are anchored: pydantic searches for a pattern, so one
# without its ends admits any value that merely contains a valid part.
#: The action filter's shape: the seam's own naming scheme.
_ACTION_PATTERN = r"^[a-z][a-z0-9_]{0,99}\.[a-z][a-z0-9_]{0,31}$"
#: The cursor filter's shape: URL-safe base64 with its padding, bounded.
_CURSOR_PATTERN = r"^[A-Za-z0-9_-]{1,254}={0,2}$"


def _as_utc(moment: datetime.datetime) -> datetime.datetime:
    """Return *moment* in UTC, the clock the trail is kept in.

    Args:
        moment: The aware timestamp a caller gave.

    Returns:
        The same instant in UTC.

    Raises:
        ValueError: When the instant has no UTC form: year 1 east of
            Greenwich and year 9999 west of it fall outside the calendar.
    """
    try:
        return moment.astimezone(datetime.UTC)
    except OverflowError as error:
        raise ValueError("not an instant the calendar holds") from error


#: An aware timestamp, held in UTC.
_Instant = Annotated[AwareDatetime, AfterValidator(_as_utc)]


class AuditFilters(BaseModel):
    """The filters every audit read admits.

    Strict and closed: an unknown parameter is a 422, so is a bad
    uuid, an action outside the naming scheme, a naive or date-only
    timestamp, a range that runs backwards, or both cursors at once.
    The timestamps must carry their timezone — a date means an
    instant, not a wall clock.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    project_id: uuid.UUID | None = None
    actor_user_id: uuid.UUID | None = None
    action: str | None = Field(
        default=None, min_length=1, max_length=100, pattern=_ACTION_PATTERN)
    from_: _Instant | None = Field(default=None, alias="from")
    to: _Instant | None = None

    @model_validator(mode="after")
    def _coherent_range(self) -> AuditFilters:
        """Refuse a range that runs backwards."""
        if (self.from_ is not None and self.to is not None
                and self.from_ > self.to):
            raise ValueError("from must not be later than to")
        return self


class AuditQuery(AuditFilters):
    """The list's parameters: the filters, the page size, one cursor."""

    limit: int = Field(
        default=reader.DEFAULT_LIMIT, ge=1, le=reader.MAX_LIMIT)
    before: str | None = Field(default=None, pattern=_CURSOR_PATTERN)
    after: str | None = Field(default=None, pattern=_CURSOR_PATTERN)

    @model_validator(mode="after")
    def _one_cursor(self) -> AuditQuery:
        """Refuse a walk in two directions at once."""
        if self.before is not None and self.after is not None:
            raise ValueError("before and after cannot be combined")
        return self


class AuditExportQuery(AuditFilters):
    """The export's parameters: the filters and the one format."""

    format: str = Field(pattern=r"^(json|csv)$")


class AuditEventItem(BaseModel):
    """One event, as an organisation member may see it.

    The unknowns of a row that predates the columns are shown as
    ``null`` — the record says what it knows.
    """

    id: uuid.UUID
    created_at: datetime.datetime
    actor_type: str | None
    actor_user_id: uuid.UUID | None
    action: str
    object_type: str
    object_id: str | None
    project_id: uuid.UUID | None
    request_id: str | None
    details: dict[str, Any]


class AuditPage(BaseModel):
    """One page of the trail, with the cursors that walk it."""

    items: list[AuditEventItem]
    next_before: str | None
    next_after: str | None
    has_older: bool
    has_newer: bool


def _admitted_project(
    principal: OrgPrincipal, project_id: uuid.UUID | None,
) -> uuid.UUID | None:
    """Return the project filter once the caller may see it.

    Args:
        principal: The calling organisation member.
        project_id: The filter's project, or ``None``.

    Returns:
        The project id, when the filter names one the caller may see.

    Raises:
        HTTPException: 404 ``not_found`` for a project outside the
            caller's membership — the same one answer for another
            organisation's project and for an id that does not exist,
            so project ids are never enumerable.
    """
    if project_id is None:
        return None
    if not may_access_project(principal.user_id, project_id):
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": "No such project."},
        )
    return project_id


def _query_for(
    principal: OrgPrincipal, filters: AuditFilters,
) -> Select:
    """Return the filtered query for the caller's organisation."""
    return reader.filtered_query(
        principal.organisation_id,
        project_id=filters.project_id,
        actor_user_id=filters.actor_user_id,
        action=filters.action,
        from_at=filters.from_,
        to_at=filters.to,
    )


def _decoded(cursor: str | None, field: str) -> None:
    """Require that *cursor* is one the reader issued.

    Args:
        cursor: The cursor string, or ``None``.
        field: The parameter's name, for the refusal.

    Raises:
        HTTPException: 422 naming *field* when the string decodes to
            nothing this reader issued.
    """
    if cursor is None:
        return
    try:
        reader.decode_cursor(cursor)
    except reader.CursorError as error:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "validation_error",
                "message": f"field {field} rejected: {error}",
            },
        ) from error


def _item(event: object) -> AuditEventItem:
    """Return one row as the API's item."""
    return AuditEventItem(
        id=event.id,
        created_at=event.created_at,
        actor_type=event.actor_type,
        actor_user_id=event.actor_user_id,
        action=event.action,
        object_type=event.object_type,
        object_id=event.object_id,
        project_id=event.project_id,
        request_id=event.request_id,
        details=event.details,
    )


_CSV_HEADER = (
    "created_at", "id", "actor_type", "actor_user_id", "action",
    "object_type", "object_id", "project_id", "request_id", "details",
)


@router.get("/audit", response_model=AuditPage)
def list_audit_events(
    filters: Annotated[AuditQuery, Query()],
    principal: Annotated[OrgPrincipal, Depends(require_org_member())],
    session: RequestDB,
) -> AuditPage:
    """List one page of the caller's organisation's audit trail.

    Args:
        filters: The validated filters, page size and cursor.
        principal: Any active organisation member.
        session: The request session bound to that principal.

    Returns:
        The page: the items newest first, the cursors that walk
        older and newer, and the flags saying which way stands.
    """
    _admitted_project(principal, filters.project_id)
    _decoded(filters.before, "before")
    _decoded(filters.after, "after")
    body = reader.page(
        session, _query_for(principal, filters),
        limit=filters.limit, before=filters.before, after=filters.after)
    return AuditPage(
        items=[_item(event) for event in body["items"]],
        next_before=body["next_before"],
        next_after=body["next_after"],
        has_older=body["has_older"],
        has_newer=body["has_newer"],
    )


@router.get("/audit/export")
def export_audit_events(
    filters: Annotated[AuditExportQuery, Query()],
    principal: Annotated[OrgPrincipal, Depends(require_org_member())],
    session: RequestDB,
) -> Response:
    """Export the caller's organisation's filtered trail.

    The rows are exactly the list's for the same filter, inside the
    row cap: past it the export is refused rather than truncated,
    because a file that silently stops halfway asserts a false
    record. The CSV defuses every cell a spreadsheet would run as a
    formula; the JSON carries the values as stored.

    Args:
        filters: The validated filters and the one format.
        principal: Any active organisation member.
        session: The request session bound to that principal.

    Returns:
        The attachment: JSON or UTF-8 CSV, never rendered inline.
    """
    _admitted_project(principal, filters.project_id)
    try:
        rows = reader.export_rows(session, _query_for(principal, filters))
    except ValueError as error:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "export_too_large",
                "message": (
                    "The export is past its row cap; narrow the filter."
                    f" {error}"),
            },
        ) from error
    stamp = datetime.datetime.now(
        datetime.UTC).strftime("%Y%m%dT%H%M%SZ")

    def _headers(extension: str) -> dict[str, str]:
        """Return the attachment headers for one format."""
        return {
            "Content-Disposition":
                f'attachment; filename="audit-events-{stamp}.{extension}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        }

    items = [_item(event) for event in rows]
    if filters.format == "json":
        return JSONResponse(
            content=[item.model_dump(mode="json") for item in items],
            headers=_headers("json"))
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(_CSV_HEADER)
    for event in rows:
        writer.writerow(reader.csv_row(event))
    return Response(
        content=buffer.getvalue(), media_type="text/csv; charset=utf-8",
        headers=_headers("csv"))
