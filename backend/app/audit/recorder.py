"""The audit seam: one helper every write calls (WO-06 AC-2, WO-26 S1).

Every state-changing route records exactly one audit event through
:func:`record`, on the caller's own session, inside the same
transaction as the write itself: if the write fails there is no event,
and if the event cannot be written the write fails with it — the
helper flushes, so a refusal surfaces before the route returns, and
the request session's rollback takes the write back out. A route that
adds its row and forgets this helper is a review finding, not a
logged gap.

How a writer calls it, in one line each:

* a **route** passes the principal's organisation and user id with
  ``actor_type="org_member"`` — ``"client"`` on the client-side
  routes — and lets the seam read the request id;
* a **job** passes ``actor_type="job"``, no user id, and the job's id
  among the details;
* the **bootstrap** (and whatever else runs outside any request)
  passes ``actor_type="system"`` and no user id.

Nobody chooses a request id: the seam reads the one the request
already carries — the same id the response's ``X-Request-Id`` holds —
and refuses rather than store a malformed one. A job and the bootstrap
run inside no request, and their events carry ``None``.

Details hold identifiers and verdicts, never prose: keys are
snake_case names, values are lowercase identifier words, short
numbers and booleans. The wrong thing is hard to write — an address,
a token, a sentence, a number long enough to be a card is refused
here, so the write it describes fails whole rather than leaking into
the record. The refusal names the field and the rule, never the
value: it ends in a log line.

Action names are ``<object_type>.<verb>``, past tense:
``organisation.bootstrapped``, ``client.created``, ``project.updated``.
Later orders extend the list; they never invent a second naming
scheme.

The table itself is WO-04's; the append-only guard that refuses every
``UPDATE``, ``DELETE`` and ``TRUNCATE`` is the policy package's
(``app.core.rls.member_policies``). This module only inserts — and it
is the only door: a source-level test fails on any insert into the
table anywhere else under ``app/``.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.core.logging import get_request_id
from app.models import AuditEvent

#: The closed set of who may act: a person in an organisation, a
#: client, a job, the system.
ACTOR_TYPES = frozenset({"org_member", "client", "job", "system"})

#: The request id's shape, the one ``app.main`` stamps on responses:
#: the seam accepts no id the middleware would never have made.
_REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}")

# A detail key: snake_case, a letter first, at most 32 characters.
_KEY_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,31}")
# An identifier word: lowercase letters, digits, hyphens and
# underscores, at most 36 characters — a uuid is 36.
_WORD_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,35}")
# An object type: like a key, with room for the column.
_OBJECT_TYPE_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,63}")
# An object id: the word rule with the column's own room.
_OBJECT_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,254}")
# The whole action: an object type, a dot, a past-tense verb.
_ACTION_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,99}\.[a-z][a-z0-9_]{0,31}")
# A run of digits long enough to be a card or a phone number: a
# number that long is data, not an identifier, and belongs nowhere in
# the details.
# Written in groups it is the same number: the separators do not count.
# A uuid is an identifier even when chance gives it no letter.
_LONG_DIGITS_PATTERN = re.compile(
    r"(?![0-9]{8}(?:-[0-9]{4}){3}-[0-9]{12}\Z)"
    r"[0-9](?:[-_]*[0-9]){8,}[-_]*")

#: The most keys and the longest comma-joined value a detail map holds.
_MAX_DETAIL_KEYS = 32
_MAX_DETAIL_VALUE_LENGTH = 64


class AuditRefused(ValueError):
    """The audit seam refused to record one event.

    Raised before anything is staged, so the write the event belongs
    to fails whole; the message names the field and the rule and
    never a value.
    """


def _refuse(field: str, reason: str) -> None:
    """Raise one refusal naming the field and the rule, never a value.

    Args:
        field: The refused field's name, ``details.<key>`` for a value.
        reason: The rule the value broke.

    Raises:
        AuditRefused: Always.
    """
    raise AuditRefused(f"audit event refused: {field}: {reason}")


def _check_word(field: str, value: str) -> None:
    """Refuse a string that is not an identifier word or short list.

    Args:
        field: The field's name, for the refusal.
        value: The candidate value.
    """
    if not value or len(value) > _MAX_DETAIL_VALUE_LENGTH:
        _refuse(field, "empty or past the length cap")
    for part in value.split(","):
        if not _WORD_PATTERN.fullmatch(part):
            _refuse(field, "not an identifier word")
        if _LONG_DIGITS_PATTERN.fullmatch(part):
            _refuse(field, "a digit run that long is not an identifier")


def _check_details(details: dict[str, Any]) -> None:
    """Refuse a detail map that holds anything but identifiers and verdicts.

    Args:
        details: The candidate map.
    """
    if len(details) > _MAX_DETAIL_KEYS:
        _refuse("details", "too many keys")
    for key, value in details.items():
        if not _KEY_PATTERN.fullmatch(key):
            # the key itself is the caller's string here: it is not named
            _refuse("details", "a key is not a snake_case name")
        if value is None or isinstance(value, bool):
            continue
        if isinstance(value, int):
            if _LONG_DIGITS_PATTERN.fullmatch(str(abs(value))):
                _refuse(f"details.{key}",
                        "a digit run that long is not an identifier")
            continue
        if isinstance(value, str):
            _check_word(f"details.{key}", value)
            continue
        _refuse(f"details.{key}",
                "only identifiers, numbers and booleans are recorded")


def record(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    actor_type: str,
    action: str,
    object_type: str,
    object_id: str | None = None,
    project_id: uuid.UUID | None = None,
    actor_user_id: uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
) -> AuditEvent:
    """Append one audit event on *session*, in the caller's transaction.

    The caller adds and flushes its own row first, then calls this;
    the flush here is what makes an unwritable event fail the write
    before the route returns instead of after it has answered 201.

    Args:
        session: The session the write ran on — a request session
            under the principal's identity for routes, the service
            session for a job or the bootstrap command.
        organisation_id: The organisation the event belongs to.
        actor_type: Who acted, one of :data:`ACTOR_TYPES` — a person
            (``org_member``, ``client``) names ``actor_user_id``, a
            job and the system leave it ``None``.
        action: The action name, ``<object_type>.<verb>`` past tense.
        object_type: What was acted on, for example ``client``.
        object_id: The acted-on row's id as a string, when there is
            one.
        project_id: The project the event is about, when there is
            one; the composite foreign key keeps it inside the same
            organisation.
        actor_user_id: The acting principal's user id, required for a
            person and refused for a job or the system.
        details: Structured, non-personal context — field names,
            status values, verdicts — never a request body. The map
            is copied, not kept.

    Returns:
        The appended event, flushed and carrying its id.

    Raises:
        AuditRefused: When any field breaks its rule; nothing is
            staged, so the caller's write fails whole.
    """
    if actor_type not in ACTOR_TYPES:
        _refuse("actor_type", "not one of the closed set of actors")
    if actor_type in ("org_member", "client"):
        if actor_user_id is None:
            _refuse("actor_user_id",
                    "a person carries a user id")
    elif actor_user_id is not None:
        _refuse("actor_user_id",
                "a job and the system carry no user id")
    if not _ACTION_PATTERN.fullmatch(action):
        _refuse("action", "not an <object_type>.<verb> name, past tense")
    if not _OBJECT_TYPE_PATTERN.fullmatch(object_type):
        _refuse("object_type", "not a lowercase type name")
    if action.split(".", 1)[0] != object_type:
        _refuse("action", "the action names another object type")
    if (object_id is not None
            and (not _OBJECT_ID_PATTERN.fullmatch(object_id)
                 or _LONG_DIGITS_PATTERN.fullmatch(object_id))):
        _refuse("object_id", "not an identifier")
    checked = details if details is not None else {}
    _check_details(checked)
    request_id = get_request_id()
    if request_id is not None and not _REQUEST_ID_PATTERN.fullmatch(
            request_id):
        _refuse("request_id", "the request carries no well-formed id")
    event = AuditEvent(
        organisation_id=organisation_id,
        project_id=project_id,
        actor_user_id=actor_user_id,
        actor_type=actor_type,
        request_id=request_id,
        action=action,
        object_type=object_type,
        object_id=object_id,
        details=dict(checked),
    )
    session.add(event)
    session.flush()
    return event
