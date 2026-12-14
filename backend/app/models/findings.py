"""The findings table: gaps and contradictions the engine reports (WO-11 S1).

A finding is something the discovery process noticed about a project's
requirements — the seven types of ``PRD.md`` §4.3. The
``missing_essential`` type belongs to the coverage engine; the six
judgement types may be added by the model only with a verbatim quote
and existing requirement ids (``ARCHITECTURE.md`` §5). Clients never
see this table: they meet findings as interview questions, which is
why the policy module grants a project member nothing on it at all.

Attributes mirror the requirements tables: tenancy column, composite
same-organisation key onto ``projects``, plain user identifiers where
identities appear.
"""

from __future__ import annotations

import uuid

from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import TenantBase, TimestampMixin

# The seven finding types of PRD §4.3 (ARCHITECTURE.md §5):
# missing_essential from the coverage engine, six judgement types.
_FINDING_TYPES = (
    "'missing_essential', 'contradiction', 'ambiguity',"
    " 'unrealistic_expectation', 'unclear_acceptance',"
    " 'security_privacy_risk', 'unclear_boundary'"
)


class Finding(TimestampMixin, TenantBase):
    """One finding a project's requirements have produced.

    Attributes:
        id: The finding's id.
        organisation_id: The owning organisation.
        project_id: The project the finding belongs to.
        finding_type: One of the seven types of PRD §4.3.
        severity: How much the finding matters.
        summary: What was noticed, in plain words.
        status: ``open``, ``resolved`` or ``dismissed``.
        area_id: The area the finding is about, when it is about one.
        slot_id: The slot the finding is about, when it is about one.
    """

    __tablename__ = "findings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
        ),
        CheckConstraint(
            f"finding_type IN ({_FINDING_TYPES})", name="finding_type_values"),
        CheckConstraint(
            "severity IN ('low', 'medium', 'high', 'critical')",
            name="severity_values"),
        CheckConstraint(
            "status IN ('open', 'resolved', 'dismissed')",
            name="status_values"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True,
                                          default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(nullable=False,
                                                  index=True)
    finding_type: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[str] = mapped_column(String(8), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False,
                                        default="open")
    area_id: Mapped[str | None] = mapped_column(String(64))
    slot_id: Mapped[str | None] = mapped_column(String(64))
