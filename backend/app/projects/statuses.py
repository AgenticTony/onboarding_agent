"""The project status state machine (WO-06 AC-3).

One closed table owns every legal move a project's status may make
(``allowed_transitions``); ``PATCH`` may set the status only through
it, and an illegal move is a 409 that writes nothing. The eight values
are the model's own ``CHECK`` values (``projects.status_values``) and
the shape of the line is ``ARCHITECTURE.md`` §10: the forward line
``draft → invited → in_progress → discovery_complete → in_review →
approved → handed_over``, one way back from ``in_review`` to
``in_progress``, and ``archived`` reachable from every state — with
nothing ever leaving ``archived``, not even a self-loop.

``invited`` is in the table because the architecture names it; it
becomes reachable when WO-06 S2 creates the invitation that performs
the move. This module adds no transition to make a later order easier.
"""

from __future__ import annotations

#: The closed set of project states — exactly the values the model's
#: ``CHECK`` constraint admits, proven equal by test_ac_3.
STATES: frozenset[str] = frozenset({
    "draft",
    "invited",
    "in_progress",
    "discovery_complete",
    "in_review",
    "approved",
    "handed_over",
    "archived",
})

# The line's forward edges and the one way back; `archived` is added
# from every other state below, and has no outgoing edge at all.
_FORWARD: dict[str, frozenset[str]] = {
    "draft": frozenset({"invited"}),
    "invited": frozenset({"in_progress"}),
    "in_progress": frozenset({"discovery_complete"}),
    "discovery_complete": frozenset({"in_review"}),
    "in_review": frozenset({"approved", "in_progress"}),
    "approved": frozenset({"handed_over"}),
    "handed_over": frozenset(),
    "archived": frozenset(),
}


def allowed_transitions() -> dict[str, frozenset[str]]:
    """Return the whole closed transition table, the one place it lives.

    Every state maps to the set of states its status may move to:
    the forward line, the ``in_review → in_progress`` way back, and
    ``archived`` from every state but itself. ``archived`` maps to an
    empty set — nothing leaves it, and a self-loop is not an edge.

    Returns:
        A fresh mapping of every state to its legal targets; mutating
        the returned value changes nothing the function will return.
    """
    table = {
        state: targets | {"archived"} if state != "archived" else targets
        for state, targets in _FORWARD.items()
    }
    return table


def transition_allowed(current: str, target: str) -> bool:
    """Return whether a project may move from *current* to *target*.

    Args:
        current: The status the project is in.
        target: The status the move names.

    Returns:
        True only for an edge of the closed table. A state outside the
        table admits nothing — fail closed, like every status the
        database's own ``CHECK`` would refuse.
    """
    return target in allowed_transitions().get(current, frozenset())
