"""The requirement status transition table, closed by construction.

The six statuses of ``PRD.md`` §4.2 move only along the paths
``ARCHITECTURE.md`` §5 draws, and nothing else: no code path lets a
job or a model create or set a requirement to ``confirmed`` —
Invariant 2 of ``CLAUDE.md`` — ``rejected`` is terminal, and a human
actor acts only with an explicit ``actor_user_id``, because an
anonymous actor cannot confirm anything.

The table is data and one guard function; there is nothing to write to
and nothing to mutate, so an illegal transition raises before any
caller could persist anything. Callers that store requirements pass
their intended transition through :func:`assert_transition` first and
let the refusal stop the write.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType


class RequirementStatus(StrEnum):
    """The six requirement statuses of ``PRD.md`` §4.2."""

    CONFIRMED = "confirmed"
    DERIVED = "derived"
    PROPOSED = "proposed"
    ASSUMED = "assumed"
    UNRESOLVED = "unresolved"
    REJECTED = "rejected"


class ActorKind(StrEnum):
    """Who is acting on a requirement.

    Attributes:
        JOB: A model or background job — never a person.
        CLIENT: An identified project member, through the confirm
            control.
        ORG_MEMBER: An identified organisation member, by hand.
    """

    JOB = "job"
    CLIENT = "client"
    ORG_MEMBER = "org_member"


class IllegalStatusTransitionError(ValueError):
    """Raised when an actor asks for a status move the table forbids.

    A ``ValueError`` subclass on purpose: the caller handed the engine
    a transition that cannot exist, and the message names the move and
    the rule it breaks. Nothing is written anywhere — the raise is the
    whole effect.
    """


_HUMANS = frozenset({ActorKind.CLIENT, ActorKind.ORG_MEMBER})
#: The closed transition table of ``ARCHITECTURE.md`` §5, creation
#: included: ``(from_status, to_status)`` -> the actors allowed to make
#: that move. A missing cell allows nobody. ``None`` as *from_status*
#: is creation. The mapping is immutable; the actor sets are frozen.
ALLOWED_TRANSITIONS: Mapping[
    tuple[RequirementStatus | None, RequirementStatus],
    frozenset[ActorKind],
] = MappingProxyType({
    # creation: a job proposes, derives or leaves unresolved after
    # validation; an organisation member may also record a confirmed
    # client agreement by hand. Nobody creates rejected or assumed.
    (None, RequirementStatus.PROPOSED): frozenset(
        {ActorKind.JOB, ActorKind.ORG_MEMBER}),
    (None, RequirementStatus.DERIVED): frozenset({ActorKind.JOB}),
    (None, RequirementStatus.UNRESOLVED): frozenset({ActorKind.JOB}),
    (None, RequirementStatus.CONFIRMED): frozenset({ActorKind.ORG_MEMBER}),
    # proposed: a job may support it with a verified quote later, mark
    # it as an inference, or a human may confirm or reject it
    (RequirementStatus.PROPOSED, RequirementStatus.DERIVED): frozenset(
        {ActorKind.JOB}),
    (RequirementStatus.PROPOSED, RequirementStatus.CONFIRMED): _HUMANS,
    (RequirementStatus.PROPOSED, RequirementStatus.ASSUMED): frozenset(
        {ActorKind.JOB, ActorKind.ORG_MEMBER}),
    (RequirementStatus.PROPOSED, RequirementStatus.REJECTED): _HUMANS,
    # derived and unresolved: a human confirms or rejects; a job or an
    # organisation member may mark an inference as assumed
    (RequirementStatus.DERIVED, RequirementStatus.CONFIRMED): _HUMANS,
    (RequirementStatus.DERIVED, RequirementStatus.ASSUMED): frozenset(
        {ActorKind.JOB, ActorKind.ORG_MEMBER}),
    (RequirementStatus.DERIVED, RequirementStatus.REJECTED): _HUMANS,
    (RequirementStatus.UNRESOLVED, RequirementStatus.CONFIRMED): _HUMANS,
    (RequirementStatus.UNRESOLVED, RequirementStatus.ASSUMED): frozenset(
        {ActorKind.JOB, ActorKind.ORG_MEMBER}),
    (RequirementStatus.UNRESOLVED, RequirementStatus.REJECTED): _HUMANS,
    # assumed: only a human settles an assumption, either way
    (RequirementStatus.ASSUMED, RequirementStatus.CONFIRMED): _HUMANS,
    (RequirementStatus.ASSUMED, RequirementStatus.REJECTED): _HUMANS,
    # confirmed: only rejection follows a confirmation
    (RequirementStatus.CONFIRMED, RequirementStatus.REJECTED): _HUMANS,
    # rejected: terminal — no cell, for any actor
})


def _coerce_status(
    status: RequirementStatus | str | None,
    *,
    allow_none: bool,
) -> RequirementStatus | None:
    """Coerce one status argument to its enum member.

    Args:
        status: A status enum member, its string value, or ``None``.
        allow_none: Whether ``None`` is a legal value here — it is, for
            the status moved from (creation); it is not, for the
            status moved to, which must name one of the closed set.

    Returns:
        The enum member, or ``None`` unchanged when allowed.

    Raises:
        IllegalStatusTransitionError: When the value is ``None`` where
            that is not legal, or when the string names no status of
            the closed set.
    """
    if status is None:
        if allow_none:
            return None
        raise IllegalStatusTransitionError(
            "unknown requirement status None: the status moved to must"
            " name one of the closed set"
        )
    if isinstance(status, RequirementStatus):
        return status
    try:
        return RequirementStatus(status)
    except ValueError as error:
        raise IllegalStatusTransitionError(
            f"unknown requirement status {status!r}"
        ) from error


def _coerce_actor(actor: ActorKind | str) -> ActorKind:
    """Coerce one actor argument to its enum member.

    Args:
        actor: An actor enum member or its string value.

    Returns:
        The enum member.

    Raises:
        IllegalStatusTransitionError: When the string names no actor
            kind of the closed set.
    """
    if isinstance(actor, ActorKind):
        return actor
    try:
        return ActorKind(actor)
    except ValueError as error:
        raise IllegalStatusTransitionError(
            f"unknown actor kind {actor!r}"
        ) from error


def transition_allowed(
    from_status: RequirementStatus | str | None,
    to_status: RequirementStatus | str | None,
    actor: ActorKind | str,
    actor_user_id: uuid.UUID | None = None,
) -> bool:
    """Return whether the closed table admits one transition.

    Args:
        from_status: The status moved from, or ``None`` for creation.
        to_status: The status moved to.
        actor: The actor kind asking to make the move.
        actor_user_id: The acting person's id; required for the human
            actors, forbidden for a job.

    Returns:
        True only when the actor may make exactly this move.
    """
    try:
        assert_transition(from_status, to_status, actor, actor_user_id)
    except IllegalStatusTransitionError:
        return False
    return True


def assert_transition(
    from_status: RequirementStatus | str | None,
    to_status: RequirementStatus | str | None,
    actor: ActorKind | str,
    actor_user_id: uuid.UUID | None = None,
) -> None:
    """Assert one status transition, or refuse it with the rule it breaks.

    Statuses and the actor may be passed as their string values — the
    shape the database column holds — and are coerced to the closed
    enums first, so a misspelled or missing status is refused as
    illegal rather than slipping past the table.

    Args:
        from_status: The status moved from, or ``None`` for creation.
        to_status: The status moved to.
        actor: The actor kind asking to make the move.
        actor_user_id: The acting person's id; an identified human actor
            passes one, a job passes none.

    Raises:
        IllegalStatusTransitionError: When the actor is a human without
            a ``uuid.UUID`` ``actor_user_id`` (or a job with one), when
            a status names no member of the closed set (``None``
            included, as a target), or when the closed table admits no
            such move — including every move out of ``rejected`` and
            every move a job could make into ``confirmed``.
    """
    from_member = _coerce_status(from_status, allow_none=True)
    to_member = _coerce_status(to_status, allow_none=False)
    actor_member = _coerce_actor(actor)
    if actor_member in _HUMANS:
        if not isinstance(actor_user_id, uuid.UUID):
            raise IllegalStatusTransitionError(
                f"an unidentified {actor_member.value} cannot change a"
                " requirement's status: an explicit actor_user_id"
                " (uuid.UUID) is required"
            )
    elif actor_user_id is not None:
        raise IllegalStatusTransitionError(
            "a job acts for no person: actor_user_id must be None"
        )
    allowed = ALLOWED_TRANSITIONS.get((from_member, to_member))
    if allowed is None or actor_member not in allowed:
        if from_member is RequirementStatus.REJECTED:
            raise IllegalStatusTransitionError(
                "rejected is terminal: no actor moves a requirement out"
                f" of it (to {to_member.value!r} as"
                f" {actor_member.value})"
            )
        from_text = from_member.value if from_member is not None else None
        raise IllegalStatusTransitionError(
            f"illegal transition {from_text!r} -> {to_member.value!r}"
            f" for actor {actor_member.value!r}"
        )
