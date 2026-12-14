"""The requirements, their evidence and the open questions (WO-11 S1).

Three of the four discovery tenant tables. Tenancy travels with every
reference, exactly as in the foundation: ``requirements`` carries the
composite unique ``(organisation_id, id)`` its evidence rows name, and
every project reference is a composite same-organisation foreign key,
so no row can point at another organisation's project or requirement
even though foreign-key checks run below row-level security.

User identifiers stay plain UUID columns, never foreign keys into
Supabase's ``auth`` schema (``ARCHITECTURE.md`` §10). The confirmation
columns — ``status``, ``confirmed_at``, ``confirmed_by_user_id`` on
``requirements``; ``status``, ``client_response`` and the two stamps
on ``open_questions`` — are the only columns a project member may
write, and that rule is enforced by the ``BEFORE UPDATE`` triggers the
discovery policy module installs, not by a remembered ``WHERE``.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import TenantBase, TimestampMixin, utcnow

# The six requirement statuses of PRD §4.2, as the CHECK constraint
# spells them; the closed transition table lives in
# app.discovery.statuses.
_REQUIREMENT_STATUSES = (
    "'confirmed', 'derived', 'proposed', 'assumed', 'unresolved',"
    " 'rejected'"
)
# The four open-question statuses.
_QUESTION_STATUSES = "'open', 'answered', 'unresolved', 'dismissed'"


class Requirement(TimestampMixin, TenantBase):
    """One requirement a project has collected, with its status.

    Attributes:
        id: The requirement's id, unique with its organisation.
        organisation_id: The owning organisation (from ``TenantBase``).
        project_id: The project the requirement belongs to.
        framework_version: The framework the slot vocabulary comes
            from; a slot id is only valid inside one version.
        area_id: The discovery area the slot belongs to.
        slot_id: The discovery slot the requirement fills.
        kind: The requirement kind the slot produces.
        statement: What the requirement says, verbatim.
        priority: The MoSCoW class of PRD §3.4.
        status: One of the six statuses of PRD §4.2.
        source: Where the requirement came from.
        confirmed_at: When a person last confirmed or rejected it. A
            client-supplied value is never trusted and never refused:
            the guard trigger overwrites it with ``now()`` on every
            client-path confirmation, so it cannot be backdated.
        confirmed_by_user_id: Who did; stamped by the database trigger,
            never trusted from the client.
    """

    __tablename__ = "requirements"
    __table_args__ = (
        # the composite-foreign-key target for evidence rows
        UniqueConstraint("organisation_id", "id"),
        ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
        ),
        CheckConstraint(
            "priority IN ('must', 'should', 'could', 'wont')",
            name="priority_values"),
        CheckConstraint(
            f"status IN ({_REQUIREMENT_STATUSES})", name="status_values"),
        CheckConstraint(
            "source IN ('extracted', 'manual', 'inferred')",
            name="source_values"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True,
                                          default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(nullable=False,
                                                  index=True)
    framework_version: Mapped[str] = mapped_column(String(16),
                                                   nullable=False)
    area_id: Mapped[str] = mapped_column(String(64), nullable=False,
                                         index=True)
    slot_id: Mapped[str] = mapped_column(String(64), nullable=False,
                                         index=True)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    confirmed_at: Mapped[datetime.datetime | None] = mapped_column()
    confirmed_by_user_id: Mapped[uuid.UUID | None] = mapped_column()


class RequirementEvidence(TenantBase):
    """One verbatim quote tying a requirement to its source.

    Evidence is immutable: no ``updated_at``, no edits — a correction
    is a new row. The quote must be a substring of the source it cites
    (Invariant 3 of ``CLAUDE.md``); that verification is the extraction
    pipeline's job (WO-13), the table just refuses to be anything but
    a record of it. ``source_id`` is a plain column: the ``messages``
    and ``documents`` tables arrive with WO-14 and WO-16.

    Attributes:
        id: The evidence row's id.
        organisation_id: The owning organisation.
        project_id: The project the evidence belongs to.
        requirement_id: The requirement the quote supports.
        source_type: What kind of source the quote comes from.
        source_id: The source row's id, when the source is stored.
        quote: The verbatim quote.
        created_at: When the evidence was recorded.
    """

    __tablename__ = "requirement_evidence"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
        ),
        # The explicit name: the naming convention's rendering of this
        # key is 67 characters, over PostgreSQL's 63-byte identifier
        # limit, which the server would truncate into a name matching
        # neither the metadata nor a later DROP CONSTRAINT. The
        # explicit name keeps the convention's shape minus one column
        # qualifier, under the limit.
        ForeignKeyConstraint(
            ["organisation_id", "requirement_id"],
            ["requirements.organisation_id", "requirements.id"],
            name="fk_requirement_evidence_requirement_id_requirements",
        ),
        CheckConstraint(
            "source_type IN ('message', 'document', 'manual')",
            name="source_type_values"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True,
                                          default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(nullable=False,
                                                  index=True)
    requirement_id: Mapped[uuid.UUID] = mapped_column(nullable=False,
                                                      index=True)
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    source_id: Mapped[uuid.UUID | None] = mapped_column()
    quote: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        default=utcnow, nullable=False)


class OpenQuestion(TimestampMixin, TenantBase):
    """One clarification the interview has raised and not yet settled.

    A project member may answer or dismiss a question — the
    confirmation columns — and nothing else about it; the question
    text itself belongs to the organisation's side of the interview.

    Attributes:
        id: The question's id.
        organisation_id: The owning organisation.
        project_id: The project the question belongs to.
        area_id: The discovery area the question is about.
        slot_id: The discovery slot the question is about.
        question: What was asked, verbatim.
        status: ``open``, ``answered``, ``unresolved`` or ``dismissed``.
        client_response: The client's answer, when they gave one.
        confirmed_at: When a person last acted on it.
        confirmed_by_user_id: Who did; stamped by the trigger.
    """

    __tablename__ = "open_questions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
        ),
        CheckConstraint(
            f"status IN ({_QUESTION_STATUSES})", name="status_values"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True,
                                          default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(nullable=False,
                                                  index=True)
    area_id: Mapped[str] = mapped_column(String(64), nullable=False)
    slot_id: Mapped[str] = mapped_column(String(64), nullable=False,
                                         index=True)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False,
                                        default="open")
    client_response: Mapped[str | None] = mapped_column(Text)
    confirmed_at: Mapped[datetime.datetime | None] = mapped_column()
    confirmed_by_user_id: Mapped[uuid.UUID | None] = mapped_column()
