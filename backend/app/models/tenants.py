"""The six tenant tables of the foundation (WO-04 S1).

User identifiers are plain UUID columns, never foreign keys into
Supabase's ``auth`` schema (ARCHITECTURE.md §10), so the test database
can be an ordinary Postgres. ``audit_events`` is append-only by design:
the policy package's guard trigger refuses every ``UPDATE``, ``DELETE``
and ``TRUNCATE`` on it, for every role.

Tenancy travels with every reference: parent tables carry a composite
unique ``(organisation_id, id)`` and children reference it with a
composite foreign key, so no row can point at another organisation's
row — foreign-key checks run as the table owner and bypass row-level
security, which makes this the database's last line against cross-tenant
references.
"""

from __future__ import annotations

import datetime
import decimal
import uuid
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantBase, TimestampMixin, utcnow


class Organisation(TimestampMixin, Base):
    """The tenant root: one organisation, the unit of isolation.

    Its primary key *is* the organisation identifier, so it carries no
    redundant ``organisation_id`` column — every other tenant table
    references this one.

    The two monthly model budgets (WO-12 S2) are nullable on purpose:
    NULL means the organisation has no budget of its own, and the call
    helper bounds it by the settings defaults
    (``PORTAL_LLM_DEFAULT_MONTHLY_TOKEN_BUDGET`` and
    ``PORTAL_LLM_DEFAULT_MONTHLY_COST_BUDGET``) — never "unlimited". A
    value, when set, bounds that organisation whatever the settings
    say, and is zero or more.
    """

    __tablename__ = "organisations"
    __table_args__ = (
        CheckConstraint(
            "monthly_token_budget IS NULL OR monthly_token_budget >= 0",
            name="monthly_token_budget_non_negative"),
        CheckConstraint(
            "monthly_cost_budget IS NULL OR monthly_cost_budget >= 0",
            name="monthly_cost_budget_non_negative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    monthly_token_budget: Mapped[int | None] = mapped_column(
        BigInteger,
        comment=(
            "The organisation's monthly model-token budget, or NULL"
            " when it has none of its own — NULL means the settings"
            " default bounds it, never 'unlimited'."))
    monthly_cost_budget: Mapped[decimal.Decimal | None] = mapped_column(
        Numeric(12, 6),
        comment=(
            "The organisation's monthly model-cost budget, exact"
            " decimal, or NULL when it has none of its own — NULL"
            " means the settings default bounds it, never"
            " 'unlimited'."))


class OrgMember(TimestampMixin, TenantBase):
    """A person's membership of one organisation, with a role."""

    __tablename__ = "org_members"
    __table_args__ = (
        UniqueConstraint("organisation_id", "user_id"),
        CheckConstraint(
            "role IN ('owner', 'admin', 'analyst', 'viewer')",
            name="role_values"),
        CheckConstraint(
            "status IN ('active', 'suspended')", name="status_values"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active")


class Client(TimestampMixin, TenantBase):
    """An organisation's customer, the party a discovery project serves."""

    __tablename__ = "clients"
    __table_args__ = (
        # the composite-foreign-key target: a project can only name a
        # client of its own organisation
        UniqueConstraint("organisation_id", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    contact_email: Mapped[str | None] = mapped_column(String(255))


class Project(TimestampMixin, TenantBase):
    """One discovery project for one client, with its lifecycle state.

    The status set is the closed state machine of WO-06 AC-3; an illegal
    value stops at the database here and at the API there.
    """

    __tablename__ = "projects"
    __table_args__ = (
        # the composite-foreign-key target for members and audit events
        UniqueConstraint("organisation_id", "id"),
        ForeignKeyConstraint(
            ["organisation_id", "client_id"],
            ["clients.organisation_id", "clients.id"],
        ),
        CheckConstraint(
            "status IN ('draft', 'invited', 'in_progress',"
            " 'discovery_complete', 'in_review', 'approved',"
            " 'handed_over', 'archived')",
            name="status_values"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="draft")


class ProjectMember(TimestampMixin, TenantBase):
    """A person's membership of one project; a client's way in."""

    __tablename__ = "project_members"
    __table_args__ = (
        UniqueConstraint("project_id", "user_id"),
        ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
        ),
        CheckConstraint(
            "status IN ('active', 'suspended')", name="status_values"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    role: Mapped[str] = mapped_column(
        String(16), nullable=False, default="client")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active")


class AuditEvent(TenantBase):
    """One append-only audit row.

    No ``updated_at``: an audit row is never edited, and the policy
    package's guard trigger refuses any attempt to. The actor is a
    closed pair: a person — an organisation member or a client —
    carries a user id, a job or the system carries none. Rows written
    before the columns existed carry ``NULL`` for both the type and
    the request id, and the reads show that honestly rather than
    back-filling a guess into history.
    """

    __tablename__ = "audit_events"
    __table_args__ = (
        # NULL project_id stays legal: MATCH SIMPLE skips the check when
        # any column of the pair is NULL, on both dialects
        ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
        ),
        CheckConstraint(
            "actor_type IS NULL"
            " OR (actor_type IN ('org_member', 'client')"
            "     AND actor_user_id IS NOT NULL)"
            " OR (actor_type IN ('job', 'system')"
            "     AND actor_user_id IS NULL)",
            name="actor_shape"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # CLI and system actions have no user; org-level actions no project.
    project_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column()
    actor_type: Mapped[str | None] = mapped_column(
        String(16),
        comment=(
            "Who acted: an organisation member or a client carries a"
            " user id; a job or the system carries none. NULL marks the"
            " rows written before this column existed."))
    request_id: Mapped[str | None] = mapped_column(
        String(64),
        comment=(
            "The request the event was written in, the id the response"
            " carried. NULL outside a request — a job, the bootstrap."))
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    object_type: Mapped[str] = mapped_column(String(100), nullable=False)
    object_id: Mapped[str | None] = mapped_column(String(255))
    details: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict)
    created_at: Mapped[datetime.datetime] = mapped_column(
        default=utcnow, nullable=False, index=True)
