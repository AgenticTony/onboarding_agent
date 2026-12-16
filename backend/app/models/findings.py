"""The findings tables: what the engine reports (WO-11 S1, WO-13 S2).

A finding is something the discovery process noticed about a project's
requirements — the seven types of ``PRD.md`` §4.3. The
``missing_essential`` type belongs to the coverage engine; the six
judgement types may be added by the model only with a verbatim quote
and existing requirement ids (``ARCHITECTURE.md`` §5). Clients never
see these tables: they meet findings as interview questions, which is
why the policy module grants a project member nothing on them at all.

WO-13 S2 adds the stable key and the links. A finding's key is stable
across re-runs and unique inside its project: the extraction pipeline
derives it from the finding's type and the ids it is about (never from
its wording, which a reworded re-run changes), so running the same
turn twice opens one finding, not two. Findings a creator has no
stable identity for may hold none: the uniqueness is enforced by a
partial index over the rows that carry one. The ``finding_requirements``
table links a finding to each requirement it is about — a
contradiction to both of the requirements that disagree.

Attributes mirror the requirements tables: tenancy column, composite
same-organisation keys onto ``projects`` and onto the parents the
links name, plain user identifiers where identities appear.
"""

from __future__ import annotations

import uuid

from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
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

# The partial condition of the key's unique index: only rows that
# carry a key are constrained by it (PostgreSQL "Partial Indexes":
# a unique index over a subset enforces uniqueness among the rows
# that satisfy the predicate; SQLite's CREATE INDEX carries the same
# WHERE clause).
_KEYED_CONDITION = text("finding_key IS NOT NULL")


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
        finding_key: The finding's stable identity, unique inside the
            project among the rows that carry one; ``None`` for a
            creator that has no stable identity to derive.
    """

    __tablename__ = "findings"
    __table_args__ = (
        # the composite-foreign-key target for the link rows
        UniqueConstraint("organisation_id", "id"),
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
        Index(
            "uq_findings_project_finding_key",
            "organisation_id", "project_id", "finding_key",
            unique=True,
            postgresql_where=_KEYED_CONDITION,
            sqlite_where=_KEYED_CONDITION),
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
    finding_key: Mapped[str | None] = mapped_column(String(100))


class FindingRequirement(TimestampMixin, TenantBase):
    """One link: a finding is about one requirement.

    A contradiction opens one finding linked to each of the
    requirements that disagree; other judgement types link the
    requirements they judge. The link is a tenant row of its own, with
    composite same-organisation keys onto the finding and onto the
    requirement, so no link can point at another organisation's row
    even though foreign-key checks run below row-level security.

    Attributes:
        id: The link's id.
        organisation_id: The owning organisation.
        project_id: The project the link belongs to.
        finding_id: The finding that is about the requirement.
        requirement_id: The requirement it is about.
    """

    __tablename__ = "finding_requirements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "finding_id"],
            ["findings.organisation_id", "findings.id"],
            name="fk_finding_requirements_finding_id_findings",
        ),
        ForeignKeyConstraint(
            ["organisation_id", "requirement_id"],
            ["requirements.organisation_id", "requirements.id"],
            name="fk_finding_requirements_requirement_id_requirements",
        ),
        # The explicit name: the naming convention's rendering is 65
        # characters, over PostgreSQL's 63-byte identifier limit, which
        # the server would truncate into a name matching neither the
        # metadata nor a later DROP CONSTRAINT — the same rule
        # requirement_evidence's key follows (WO-11).
        UniqueConstraint(
            "organisation_id", "finding_id", "requirement_id",
            name="uq_finding_requirements_finding_id_requirement_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True,
                                          default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(nullable=False,
                                                  index=True)
    finding_id: Mapped[uuid.UUID] = mapped_column(nullable=False,
                                                  index=True)
    requirement_id: Mapped[uuid.UUID] = mapped_column(nullable=False,
                                                      index=True)
