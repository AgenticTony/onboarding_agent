"""The six tenant tables of the foundation (WO-04 S1).

User identifiers are plain UUID columns, never foreign keys into
Supabase's ``auth`` schema (ARCHITECTURE.md §10), so the test database
can be an ordinary Postgres. ``audit_events`` is append-only by design;
its update-refusing trigger is WO-26's, not this order's.

Tenancy travels with every reference: parent tables carry a composite
unique ``(organisation_id, id)`` and children reference it with a
composite foreign key, so no row can point at another organisation's
row — foreign-key checks run as the table owner and bypass row-level
security, which makes this the database's last line against cross-tenant
references.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    ForeignKeyConstraint,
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
    """

    __tablename__ = "organisations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)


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

    No ``updated_at``: an audit row is never edited. The
    update-and-delete-refusing trigger is WO-26's.
    """

    __tablename__ = "audit_events"
    __table_args__ = (
        # NULL project_id stays legal: MATCH SIMPLE skips the check when
        # any column of the pair is NULL, on both dialects
        ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # CLI and system actions have no user; org-level actions no project.
    project_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column()
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    object_type: Mapped[str] = mapped_column(String(100), nullable=False)
    object_id: Mapped[str | None] = mapped_column(String(255))
    details: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict)
    created_at: Mapped[datetime.datetime] = mapped_column(
        default=utcnow, nullable=False, index=True)
