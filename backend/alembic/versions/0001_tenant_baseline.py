"""The tenant baseline: the six tenant tables, failed closed.

Creates the six tables of WO-04 S1 with every index and constraint, then
applies the row-level-security package in the same upgrade, so no
revision of this database ever leaves a tenant table unprotected. The
package is the live registry: whatever modules it holds when this
revision runs are what a fresh database converges to — since WO-04 S2
that includes the member policies.

Revision ID: 0001
Revises:
Create Date: 2026-12-14
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.core.rls import apply_rls

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the six tenant tables and fail every one of them closed."""
    op.create_table(
        "organisations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("slug", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_organisations")),
        sa.UniqueConstraint("slug", name=op.f("uq_organisations_slug")),
    )
    op.create_table(
        "org_members",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "role IN ('owner', 'admin', 'analyst', 'viewer')",
            name=op.f("ck_org_members_role_values")),
        sa.CheckConstraint(
            "status IN ('active', 'suspended')",
            name=op.f("ck_org_members_status_values")),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f("fk_org_members_organisation_id_organisations")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_org_members")),
        sa.UniqueConstraint(
            "organisation_id", "user_id",
            name=op.f("uq_org_members_organisation_id_user_id")),
    )
    op.create_index(
        op.f("ix_org_members_organisation_id"), "org_members",
        ["organisation_id"], unique=False)
    op.create_index(
        op.f("ix_org_members_user_id"), "org_members", ["user_id"],
        unique=False)
    op.create_table(
        "clients",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("contact_email", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f("fk_clients_organisation_id_organisations")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_clients")),
        sa.UniqueConstraint(
            "organisation_id", "id",
            name=op.f("uq_clients_organisation_id_id")),
    )
    op.create_index(
        op.f("ix_clients_organisation_id"), "clients", ["organisation_id"],
        unique=False)
    op.create_table(
        "projects",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "status IN ('draft', 'invited', 'in_progress',"
            " 'discovery_complete', 'in_review', 'approved',"
            " 'handed_over', 'archived')",
            name=op.f("ck_projects_status_values")),
        sa.ForeignKeyConstraint(
            ["organisation_id", "client_id"],
            ["clients.organisation_id", "clients.id"],
            name=op.f("fk_projects_organisation_id_client_id_clients")),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f("fk_projects_organisation_id_organisations")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects")),
        sa.UniqueConstraint(
            "organisation_id", "id",
            name=op.f("uq_projects_organisation_id_id")),
    )
    op.create_index(
        op.f("ix_projects_client_id"), "projects", ["client_id"],
        unique=False)
    op.create_index(
        op.f("ix_projects_organisation_id"), "projects",
        ["organisation_id"], unique=False)
    op.create_table(
        "project_members",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "status IN ('active', 'suspended')",
            name=op.f("ck_project_members_status_values")),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f("fk_project_members_organisation_id_organisations")),
        sa.ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
            name=op.f("fk_project_members_organisation_id_project_id_projects")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_project_members")),
        sa.UniqueConstraint(
            "project_id", "user_id",
            name=op.f("uq_project_members_project_id_user_id")),
    )
    op.create_index(
        op.f("ix_project_members_organisation_id"), "project_members",
        ["organisation_id"], unique=False)
    op.create_index(
        op.f("ix_project_members_project_id"), "project_members",
        ["project_id"], unique=False)
    op.create_index(
        op.f("ix_project_members_user_id"), "project_members", ["user_id"],
        unique=False)
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(length=100), nullable=False),
        sa.Column("object_type", sa.String(length=100), nullable=False),
        sa.Column("object_id", sa.String(length=255), nullable=True),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f("fk_audit_events_organisation_id_organisations")),
        sa.ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
            name=op.f("fk_audit_events_organisation_id_project_id_projects")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_events")),
    )
    op.create_index(
        op.f("ix_audit_events_created_at"), "audit_events", ["created_at"],
        unique=False)
    op.create_index(
        op.f("ix_audit_events_organisation_id"), "audit_events",
        ["organisation_id"], unique=False)
    op.create_index(
        op.f("ix_audit_events_project_id"), "audit_events", ["project_id"],
        unique=False)

    # The same transaction that creates the tables fails them closed:
    # provisioning, REVOKE, ENABLE and FORCE, on PostgreSQL only.
    apply_rls(op.get_bind())


def downgrade() -> None:
    """Drop the six tables in reverse foreign-key order.

    Provisioned roles, the ``auth`` schema and its function are cluster
    objects shared by every database of the deployment and stay; they are
    idempotently reused by the next upgrade.
    """
    op.drop_index(
        op.f("ix_audit_events_project_id"), table_name="audit_events")
    op.drop_index(
        op.f("ix_audit_events_organisation_id"), table_name="audit_events")
    op.drop_index(
        op.f("ix_audit_events_created_at"), table_name="audit_events")
    op.drop_table("audit_events")
    op.drop_index(
        op.f("ix_project_members_user_id"), table_name="project_members")
    op.drop_index(
        op.f("ix_project_members_project_id"), table_name="project_members")
    op.drop_index(
        op.f("ix_project_members_organisation_id"),
        table_name="project_members")
    op.drop_table("project_members")
    op.drop_index(
        op.f("ix_projects_organisation_id"), table_name="projects")
    op.drop_index(op.f("ix_projects_client_id"), table_name="projects")
    op.drop_table("projects")
    op.drop_index(op.f("ix_org_members_user_id"), table_name="org_members")
    op.drop_index(
        op.f("ix_org_members_organisation_id"), table_name="org_members")
    op.drop_table("org_members")
    op.drop_index(
        op.f("ix_clients_organisation_id"), table_name="clients")
    op.drop_table("clients")
    op.drop_table("organisations")
