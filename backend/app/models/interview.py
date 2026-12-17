"""The interview tables: the session and its messages (WO-14 S1).

A discovery session is one interview about one project: a client and
the assistant take turns, every turn is two messages — the client's
words stored before the reply is asked for, the assistant's reply
stored after it streamed — and the extraction job of WO-13 reads one
turn back through the loader seam
(:func:`app.interview.turns.load_turn`).

**One active session per project.** The partial unique index over
``(organisation_id, project_id)`` covering only the rows whose status
is ``active`` is the rule itself, not a reminder of it: two session
starts that race produce one row, and a paused or completed session
does not block a fresh start. The status set is closed — ``active``,
``paused``, ``completed`` — with exactly one way to end a session
(``completed``; S2's completion builds on it), and pause is not an
end: a paused session is resumed, not replaced.

**The transcript is immutable.** A message is never edited and never
deleted: a failed reply leaves the client's words as the turn's only
message, and a retry is a new turn — history is the record (invariant
4's spirit, applied to the interview). Each message names the user who
sent it; an assistant message names nobody. The assistant message
also records the slot ids the planner targeted that turn, which is
exactly what the next turn's ``recent_slots`` input is made of
(``ARCHITECTURE.md`` §5).

Attributes mirror the other tenant tables: the tenancy column,
composite same-organisation keys onto ``projects`` and onto the
session, plain user identifiers where identities appear.
"""

from __future__ import annotations

import uuid

from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import TenantBase, TimestampMixin

# The partial condition of the one-active-session index: only rows
# whose session is active are constrained by it (PostgreSQL "Partial
# Indexes"; SQLite's CREATE INDEX carries the same WHERE clause).
_ACTIVE_CONDITION = text("status = 'active'")

# The closed status set: active, paused, completed. One way to end a
# session; pause is resumable, not an end.
_SESSION_STATUSES = "'active', 'paused', 'completed'"

# The closed role set: exactly the two roles the extraction seam's
# ``TurnMessage`` admits.
_MESSAGE_ROLES = "'client', 'assistant'"


class DiscoverySession(TimestampMixin, TenantBase):
    """One interview session about one project.

    Attributes:
        id: The session's id.
        organisation_id: The owning organisation.
        project_id: The project the session interviews for.
        status: ``active``, ``paused`` or ``completed``.
        framework_version: The framework release the session's slot
            vocabulary comes from, pinned when the session starts.
    """

    __tablename__ = "discovery_sessions"
    __table_args__ = (
        # the composite-foreign-key target for the message rows
        UniqueConstraint("organisation_id", "id"),
        ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
        ),
        CheckConstraint(
            f"status IN ({_SESSION_STATUSES})", name="status_values"),
        # the rule itself: one active session per project
        Index(
            "uq_discovery_sessions_project_active",
            "organisation_id", "project_id", unique=True,
            postgresql_where=_ACTIVE_CONDITION,
            sqlite_where=_ACTIVE_CONDITION),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True,
                                          default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(nullable=False,
                                                  index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False,
                                        default="active")
    framework_version: Mapped[str] = mapped_column(
        String(16), nullable=False, default="v1")


class Message(TimestampMixin, TenantBase):
    """One message of one turn of one session.

    Attributes:
        id: The message's id — the id an extraction quote cites.
        organisation_id: The owning organisation.
        project_id: The project the session interviews for.
        session_id: The session the message belongs to.
        turn: The turn's number, 1 or greater; a turn is one client
            message and, when the reply completed, one assistant
            message.
        role: Exactly ``client`` or ``assistant``.
        sender_user_id: The user who sent a client message; ``None``
            for an assistant message, whose author is the assistant.
        text: What was said, verbatim.
        targeted_slots: The assistant message's JSON-encoded list of
            the slot ids the planner targeted that turn; ``None`` on
            client messages.
    """

    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("organisation_id", "id"),
        ForeignKeyConstraint(
            ["organisation_id", "session_id"],
            ["discovery_sessions.organisation_id",
             "discovery_sessions.id"],
            name="fk_messages_session_id_discovery_sessions",
        ),
        ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
        ),
        CheckConstraint(
            f"role IN ({_MESSAGE_ROLES})", name="role_values"),
        CheckConstraint("turn >= 1", name="turn_at_least_one"),
        # one message per role per turn: a racing second POST of the
        # same turn loses here, and a half-written turn cannot gain a
        # second assistant reply
        UniqueConstraint(
            "organisation_id", "session_id", "turn", "role",
            name="uq_messages_session_turn_role"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True,
                                          default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(nullable=False,
                                                  index=True)
    session_id: Mapped[uuid.UUID] = mapped_column(nullable=False,
                                                  index=True)
    turn: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    sender_user_id: Mapped[uuid.UUID | None] = mapped_column()
    text: Mapped[str] = mapped_column(Text, nullable=False)
    targeted_slots: Mapped[str | None] = mapped_column(Text)
