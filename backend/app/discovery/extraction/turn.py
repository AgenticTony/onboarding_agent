"""The typed seam a turn arrives through (WO-13 S2, for WO-14).

The interview's own tables — ``discovery_sessions`` and ``messages`` —
arrive with WO-14, which depends on this order. Until then, and from
then on, the extraction handler reads one turn only through this seam:

* a :class:`TurnInput`: the session's id, the turn's framework
  version, and the turn's messages, each with its id, its role and its
  text;
* one loader function, ``load_turn(organisation_id, project_id,
  payload) -> TurnInput``, that WO-14 implements in
  ``backend/app/interview/turns.py``. It must already scope its reads
  by the organisation and project it is handed — the handler trusts it
  for the turn's content and nothing else;
* the handler imports the loader at run time from that module path,
  so every process that drains — the API thread and
  ``python -m app.worker`` — holds the seam with no start-up step.

The models are validating and frozen: whatever constructs a
``TurnInput`` hands over data that already satisfies the caps, and
nothing the handler does can mutate it. Each message's role is exactly
``client`` or ``assistant`` — the loader sets it, and the extraction
rules read it: a quote is evidence only when the client sent the
message it cites. Message ids are opaque strings here: the
``messages`` table's UUID ids arrive as their canonical strings, and a
message the turn does not hold simply never matches a quote.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

#: The seam's cap on one turn's message count (WO-14 AC-9): a turn is
#: one client message and one assistant reply, and the cap sits far
#: above what any honest turn holds, so a loader bug that hands a
#: whole session through the seam is a typed refusal — never a prompt
#: that grew without bound.
TURN_MAX_MESSAGES: int = 8

#: The seam's cap on one message's length, in code points (WO-14
#: AC-9). It is never below the interview API's own message cap, so a
#: message the API accepted always passes the seam; only a corrupted
#: or hand-written transcript can meet it.
TURN_MESSAGE_MAX_LENGTH: int = 20000


class TurnMessage(BaseModel):
    """One message of the turn, as the loader read it.

    Attributes:
        id: The message's id, as its canonical string.
        role: Who sent it — exactly ``client`` or ``assistant``; the
            extraction rules treat only a client message as a source
            of evidence.
        text: What was said, verbatim.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=64)
    role: Literal["client", "assistant"]
    text: str = Field(min_length=1, max_length=TURN_MESSAGE_MAX_LENGTH)


class TurnInput(BaseModel):
    """One interview turn, scoped and typed, for the handler.

    Attributes:
        session_id: The discovery session the turn belongs to, as its
            canonical id string.
        framework_version: The framework release the session's slot
            vocabulary comes from; a slot id is valid only inside it.
        messages: The turn's messages, oldest first — never more than
            :data:`TURN_MAX_MESSAGES`.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: str = Field(min_length=1, max_length=64)
    framework_version: str = Field(min_length=1, max_length=16)
    messages: tuple[TurnMessage, ...] = Field(
        min_length=1, max_length=TURN_MAX_MESSAGES)
