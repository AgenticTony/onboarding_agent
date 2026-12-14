"""The discovery tables: requirements, evidence, questions, findings.

Creates the four tenant tables of WO-11 S1 with every index, CHECK
enumeration, composite same-organisation foreign key and the composite
unique ``(organisation_id, id)`` on ``requirements`` that its evidence
rows name, then applies the row-level-security package in the same
upgrade — the registry's discovery module adds the member policies,
the project-member reads and the confirmation-column guard triggers,
so no revision of this database ever leaves a discovery table
unprotected.

The downgrade removes the discovery policy layer first — triggers,
functions, policies, grants — then drops the four tables in reverse
foreign-key order on both dialects.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-14
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.core.rls import apply_rls, discovery_policies

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the four discovery tables and fail every one of them closed."""
    op.create_table(
        "findings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("finding_type", sa.String(length=32), nullable=False),
        sa.Column("severity", sa.String(length=8), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("area_id", sa.String(length=64), nullable=True),
        sa.Column("slot_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "finding_type IN ('missing_essential', 'contradiction',"
            " 'ambiguity', 'unrealistic_expectation',"
            " 'unclear_acceptance', 'security_privacy_risk',"
            " 'unclear_boundary')",
            name=op.f("ck_findings_finding_type_values")),
        sa.CheckConstraint(
            "severity IN ('low', 'medium', 'high', 'critical')",
            name=op.f("ck_findings_severity_values")),
        sa.CheckConstraint(
            "status IN ('open', 'resolved', 'dismissed')",
            name=op.f("ck_findings_status_values")),
        sa.ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
            name=op.f("fk_findings_organisation_id_project_id_projects")),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f("fk_findings_organisation_id_organisations")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_findings")),
    )
    op.create_index(
        op.f("ix_findings_organisation_id"), "findings",
        ["organisation_id"], unique=False)
    op.create_index(
        op.f("ix_findings_project_id"), "findings", ["project_id"],
        unique=False)
    op.create_table(
        "open_questions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("area_id", sa.String(length=64), nullable=False),
        sa.Column("slot_id", sa.String(length=64), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("client_response", sa.Text(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True),
                  nullable=True),
        sa.Column("confirmed_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "status IN ('open', 'answered', 'unresolved', 'dismissed')",
            name=op.f("ck_open_questions_status_values")),
        sa.ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
            name=op.f("fk_open_questions_organisation_id_project_id_projects")),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f("fk_open_questions_organisation_id_organisations")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_open_questions")),
    )
    op.create_index(
        op.f("ix_open_questions_organisation_id"), "open_questions",
        ["organisation_id"], unique=False)
    op.create_index(
        op.f("ix_open_questions_project_id"), "open_questions",
        ["project_id"], unique=False)
    op.create_index(
        op.f("ix_open_questions_slot_id"), "open_questions", ["slot_id"],
        unique=False)
    op.create_table(
        "requirements",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("framework_version", sa.String(length=16),
                  nullable=False),
        sa.Column("area_id", sa.String(length=64), nullable=False),
        sa.Column("slot_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("priority", sa.String(length=8), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True),
                  nullable=True),
        sa.Column("confirmed_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "priority IN ('must', 'should', 'could', 'wont')",
            name=op.f("ck_requirements_priority_values")),
        sa.CheckConstraint(
            "source IN ('extracted', 'manual', 'inferred')",
            name=op.f("ck_requirements_source_values")),
        sa.CheckConstraint(
            "status IN ('confirmed', 'derived', 'proposed', 'assumed',"
            " 'unresolved', 'rejected')",
            name=op.f("ck_requirements_status_values")),
        sa.ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
            name=op.f("fk_requirements_organisation_id_project_id_projects")),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f("fk_requirements_organisation_id_organisations")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_requirements")),
        sa.UniqueConstraint(
            "organisation_id", "id",
            name=op.f("uq_requirements_organisation_id_id")),
    )
    op.create_index(
        op.f("ix_requirements_area_id"), "requirements", ["area_id"],
        unique=False)
    op.create_index(
        op.f("ix_requirements_organisation_id"), "requirements",
        ["organisation_id"], unique=False)
    op.create_index(
        op.f("ix_requirements_project_id"), "requirements", ["project_id"],
        unique=False)
    op.create_index(
        op.f("ix_requirements_slot_id"), "requirements", ["slot_id"],
        unique=False)
    op.create_table(
        "requirement_evidence",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("requirement_id", sa.Uuid(), nullable=False),
        sa.Column("source_type", sa.String(length=16), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=True),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "source_type IN ('message', 'document', 'manual')",
            name=op.f("ck_requirement_evidence_source_type_values")),
        sa.ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
            name=op.f(
                "fk_requirement_evidence_organisation_id_project_id_projects")),
        sa.ForeignKeyConstraint(
            ["organisation_id", "requirement_id"],
            ["requirements.organisation_id", "requirements.id"],
            name=op.f(
                "fk_requirement_evidence_requirement_id_requirements")),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f("fk_requirement_evidence_organisation_id_organisations")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_requirement_evidence")),
    )
    op.create_index(
        op.f("ix_requirement_evidence_organisation_id"),
        "requirement_evidence", ["organisation_id"], unique=False)
    op.create_index(
        op.f("ix_requirement_evidence_project_id"), "requirement_evidence",
        ["project_id"], unique=False)
    op.create_index(
        op.f("ix_requirement_evidence_requirement_id"),
        "requirement_evidence", ["requirement_id"], unique=False)

    # The same transaction that creates the tables fails them closed
    # and attaches their policies and guard triggers, on PostgreSQL.
    apply_rls(op.get_bind())


def downgrade() -> None:
    """Remove the discovery policies, then drop the four tables."""
    discovery_policies.remove(op.get_bind())
    op.drop_index(
        op.f("ix_requirement_evidence_requirement_id"),
        table_name="requirement_evidence")
    op.drop_index(
        op.f("ix_requirement_evidence_project_id"),
        table_name="requirement_evidence")
    op.drop_index(
        op.f("ix_requirement_evidence_organisation_id"),
        table_name="requirement_evidence")
    op.drop_table("requirement_evidence")
    op.drop_index(
        op.f("ix_requirements_slot_id"), table_name="requirements")
    op.drop_index(
        op.f("ix_requirements_project_id"), table_name="requirements")
    op.drop_index(
        op.f("ix_requirements_organisation_id"), table_name="requirements")
    op.drop_index(
        op.f("ix_requirements_area_id"), table_name="requirements")
    op.drop_table("requirements")
    op.drop_index(
        op.f("ix_open_questions_slot_id"), table_name="open_questions")
    op.drop_index(
        op.f("ix_open_questions_project_id"), table_name="open_questions")
    op.drop_index(
        op.f("ix_open_questions_organisation_id"),
        table_name="open_questions")
    op.drop_table("open_questions")
    op.drop_index(
        op.f("ix_findings_project_id"), table_name="findings")
    op.drop_index(
        op.f("ix_findings_organisation_id"), table_name="findings")
    op.drop_table("findings")
