"""The audit reader: the organisation's filtered, paged view (WO-26 S1).

One query shape serves the list and both exports: the caller's
organisation (row-level security is the isolation — no ``WHERE`` of
ours remembers it), each filter the API admits, and the one fixed
order ``created_at DESC, id DESC`` — the id tiebreaker is what makes
the order total, so a page is a position and not a coincidence
(docs.sqlalchemy.org, "Why is ORDER BY recommended with LIMIT?").

Paging is keyset, not offset: a cursor names the position of one row,
and walking ``before`` it (older) or ``after`` it (newer) cannot skip
or repeat a row when new events arrive above the walk — an offset
would shift with every insert. The cursors are opaque strings built
from the row's own two order keys.

The export carries the same filter's rows whole: past the row cap it
is refused rather than truncated, because a file that silently stops
halfway asserts a false record. Inside the cap it is rendered in
memory — the count is known first, so the bound is honest — and the
CSV defuses any cell that a spreadsheet would run as a formula
(owasp.org, CSV Injection: prefix the value with a single quote),
including each value inside the rendered detail map.
"""

from __future__ import annotations

import base64
import datetime
import json
import uuid
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.models import AuditEvent

#: The page sizes the API admits: this default, at most this cap.
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
#: The most rows one export holds; above it the export is refused.
EXPORT_MAX_ROWS = 10_000

#: The characters a spreadsheet may treat as the start of a formula
#: (owasp.org, CSV Injection — tab and carriage return included).
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


class CursorError(ValueError):
    """A cursor that is not one this reader issued."""


def filtered_query(
    organisation_id: uuid.UUID,
    *,
    project_id: uuid.UUID | None = None,
    actor_user_id: uuid.UUID | None = None,
    action: str | None = None,
    from_at: datetime.datetime | None = None,
    to_at: datetime.datetime | None = None,
) -> Select[tuple[AuditEvent]]:
    """Return the one filtered query every read builds on.

    Args:
        organisation_id: The caller's organisation, from the principal
            alone.
        project_id: Only this project's events, when given.
        actor_user_id: Only this actor's events, when given.
        action: Only this action's events, when given.
        from_at: The inclusive lower end of the range, when given.
        to_at: The exclusive upper end of the range, when given.

    Returns:
        The unordered query: the caller adds the fixed order, or a
        count, or both.
    """
    query = select(AuditEvent).where(
        AuditEvent.organisation_id == organisation_id)
    if project_id is not None:
        query = query.where(AuditEvent.project_id == project_id)
    if actor_user_id is not None:
        query = query.where(AuditEvent.actor_user_id == actor_user_id)
    if action is not None:
        query = query.where(AuditEvent.action == action)
    if from_at is not None:
        query = query.where(AuditEvent.created_at >= from_at)
    if to_at is not None:
        query = query.where(AuditEvent.created_at < to_at)
    return query


def _ordered(query: Select[tuple[AuditEvent]]) -> Select[tuple[AuditEvent]]:
    """Return *query* under the one fixed order."""
    return query.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())


def encode_cursor(event: AuditEvent) -> str:
    """Return the opaque cursor naming one row's position.

    Args:
        event: The row whose order keys the cursor carries.

    Returns:
        The URL-safe encoding of the row's ``(created_at, id)``.
    """
    payload = json.dumps(
        {"t": event.created_at.isoformat(), "i": str(event.id)},
        separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")


def decode_cursor(cursor: str) -> tuple[datetime.datetime, uuid.UUID]:
    """Return the position one cursor names.

    Args:
        cursor: The opaque string the reader issued.

    Returns:
        The ``(created_at, id)`` pair the cursor carries.

    Raises:
        CursorError: When the string is not a cursor this reader
            issued — not base64, not the JSON, not the types, not an
            instant with a UTC form.
    """
    try:
        payload = json.loads(
            base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8"))
        moment = datetime.datetime.fromisoformat(payload["t"])
        row_id = uuid.UUID(payload["i"])
        if moment.tzinfo is None:
            raise ValueError("a cursor's instant carries its timezone")
        return moment.astimezone(datetime.UTC), row_id
    except (ValueError, LookupError, TypeError, AttributeError,
            OverflowError, RecursionError) as error:
        # A cursor is a caller's string: whatever is wrong with it is the
        # one refusal, never a failure of ours.
        raise CursorError("not a cursor this reader issued") from error


def _below(query: Select[tuple[AuditEvent]],
           position: tuple[datetime.datetime, uuid.UUID],
           ) -> Select[tuple[AuditEvent]]:
    """Return *query* narrowed to rows strictly below *position*."""
    moment, row_id = position
    return query.where(
        (AuditEvent.created_at < moment)
        | ((AuditEvent.created_at == moment) & (AuditEvent.id < row_id)))


def _above(query: Select[tuple[AuditEvent]],
           position: tuple[datetime.datetime, uuid.UUID],
           ) -> Select[tuple[AuditEvent]]:
    """Return *query* narrowed to rows strictly above *position*."""
    moment, row_id = position
    return query.where(
        (AuditEvent.created_at > moment)
        | ((AuditEvent.created_at == moment) & (AuditEvent.id > row_id)))


def page(
    session: Session,
    query: Select[tuple[AuditEvent]],
    *,
    limit: int,
    before: str | None = None,
    after: str | None = None,
) -> dict[str, Any]:
    """Read one page of the filtered trail.

    A downward walk — no cursor, or ``before`` — takes the newest rows
    of what remains. An upward walk takes the rows *nearest the
    cursor* — the oldest of what stands above it — and shows them
    newest first like every page: taking the newest of the above-set
    instead would strand the middle rows behind a ``next_after`` that
    has nothing above it.

    Args:
        session: The request session, bound to the caller.
        query: The unordered filtered query.
        limit: The page size, already validated.
        before: The cursor the page starts below, when walking older.
        after: The cursor the page starts above, when walking newer.

    Returns:
        The page's body: ``items`` under the fixed order, the
        ``next_before``/``next_after`` cursors and the
        ``has_older``/``has_newer`` flags — a cursor is offered only
        in a direction where another row stands.

    Raises:
        CursorError: When a cursor string is not one this reader
            issued.
    """
    walked = query
    if before is not None:
        walked = _below(walked, decode_cursor(before))
    if after is not None:
        walked = _above(walked, decode_cursor(after))
    if after is None:
        items = list(session.scalars(_ordered(walked).limit(limit)))
    else:
        ascending = session.scalars(
            walked.order_by(AuditEvent.created_at, AuditEvent.id)
            .limit(limit))
        items = list(reversed(list(ascending)))
    if not items:
        return {"items": [], "next_before": None, "next_after": None,
                "has_older": False, "has_newer": False}
    oldest, newest = items[-1], items[0]
    has_older = session.execute(
        select(func.count()).select_from(
            _below(query, (oldest.created_at, oldest.id)).subquery()
        )).scalar_one() > 0
    has_newer = session.execute(
        select(func.count()).select_from(
            _above(query, (newest.created_at, newest.id)).subquery()
        )).scalar_one() > 0
    return {
        "items": items,
        "next_before": encode_cursor(oldest) if has_older else None,
        "next_after": encode_cursor(newest) if has_newer else None,
        "has_older": has_older,
        "has_newer": has_newer,
    }


def export_rows(session: Session, query: Select[tuple[AuditEvent]]
                ) -> list[AuditEvent]:
    """Return every row of the filtered trail, inside the bound.

    Args:
        session: The request session, bound to the caller.
        query: The unordered filtered query.

    Returns:
        The rows under the fixed order, at most
        :data:`EXPORT_MAX_ROWS` of them.

    Raises:
        ValueError: When the filter matches more rows than the cap —
            the caller refuses rather than truncate.
    """
    total = session.execute(
        select(func.count()).select_from(query.subquery())).scalar_one()
    if total > EXPORT_MAX_ROWS:
        raise ValueError(
            f"the filter matches {total} rows, past the export cap of"
            f" {EXPORT_MAX_ROWS}: narrow the filter")
    return list(session.scalars(_ordered(query)))


def defuse(value: str) -> str:
    """Return *value* as a cell no spreadsheet will run as a formula.

    Args:
        value: The rendered cell.

    Returns:
        The value unchanged, unless it begins with a character a
        spreadsheet treats as a formula — then prefixed with a single
        quote (owasp.org, CSV Injection).
    """
    if value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def csv_row(event: AuditEvent) -> list[str]:
    """Return one event as the CSV's columns, defused for a spreadsheet.

    Args:
        event: The row to render.

    Returns:
        The ten cells, in the header's order; the detail map is
        rendered as compact JSON with each of its values defused.
    """
    details = json.dumps(
        {key: defuse(value) if isinstance(value, str) else value
         for key, value in event.details.items()},
        ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return [
        defuse(event.created_at.isoformat()),
        defuse(str(event.id)),
        defuse(event.actor_type or ""),
        defuse(str(event.actor_user_id or "")),
        defuse(event.action),
        defuse(event.object_type),
        defuse(event.object_id or ""),
        defuse(str(event.project_id or "")),
        defuse(event.request_id or ""),
        details,
    ]
