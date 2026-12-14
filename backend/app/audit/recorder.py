"""The audit seam: one helper every write calls (WO-06 AC-2).

Every state-changing route records exactly one audit event through
:func:`record_event`, on the caller's own session, inside the same
transaction as the write itself: if the write fails there is no event,
and if the event cannot be written the write fails with it — the
helper flushes, so a constraint violation on the event surfaces before
the route returns, and the request session's rollback takes the write
back out. A route that adds its row and forgets this helper is a
review finding, not a logged gap.

The table itself is WO-04's and the append-only trigger is WO-26's;
this module only inserts. Action names are ``<object_type>.<verb>``,
past tense: ``organisation.bootstrapped``, ``client.created``,
``project.created``, ``project.updated``. Later orders extend the
list; they never invent a second naming scheme.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.models import AuditEvent


def record_event(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    action: str,
    object_type: str,
    object_id: str | None = None,
    project_id: uuid.UUID | None = None,
    actor_user_id: uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Append one audit event on *session*, in the caller's transaction.

    The caller adds and flushes its own row first, then calls this;
    the flush here is what makes an unwritable event fail the write
    before the route returns instead of after it has answered 201.

    Args:
        session: The session the write ran on — a request session
            under the principal's identity for routes, the service
            session for the bootstrap command.
        organisation_id: The organisation the event belongs to.
        action: The action name, ``<object_type>.<verb>`` past tense.
        object_type: What was acted on, for example ``client``.
        object_id: The acted-on row's id as a string, when there is
            one.
        project_id: The project the event is about, when there is
            one; the composite foreign key keeps it inside the same
            organisation.
        actor_user_id: The acting principal's user id; ``None`` for
            the CLI and system actions, which act as no user.
        details: Structured, non-personal context — field names,
            status values — never a request body.
    """
    session.add(AuditEvent(
        organisation_id=organisation_id,
        project_id=project_id,
        actor_user_id=actor_user_id,
        action=action,
        object_type=object_type,
        object_id=object_id,
        details=details or {},
    ))
    session.flush()
