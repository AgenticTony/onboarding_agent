"""The jobs table: one Postgres-backed queue with leases (WO-13 S1).

Creates the queue's single table: a tenant row carrying its
organisation and project, its registered kind and idempotency job key
(unique within one project and kind, never across tenants), the
attempt counters, the lease columns, the back-off gate ``run_at``
and the last error's class and status — never its message text, which
may carry anything a client said.

The upgrade applies the row-level-security package in the same
transaction: the registry's jobs module fails the table closed with no
grant and no policy at all — the policy matrix gives ``jobs`` no client
read, and only the service path's ``BYPASSRLS`` login role may reach
it.

The downgrade removes the policy layer first — the levelling revoke —
then drops the table's indexes and the table itself on both dialects.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-15
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.core.rls import apply_rls, job_policies

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the jobs table and fail it closed."""
    op.create_table(
        "jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=100), nullable=False),
        sa.Column("job_key", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("lease_holder", sa.String(length=255), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True),
                  nullable=True),
        sa.Column("run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error_class", sa.String(length=255),
                  nullable=True),
        sa.Column("last_error_status", sa.Integer(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
            name=op.f("fk_jobs_organisation_id_project_id_projects")),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f("fk_jobs_organisation_id_organisations")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_jobs")),
        sa.UniqueConstraint(
            "organisation_id", "project_id", "kind", "job_key",
            name=op.f("uq_jobs_organisation_id_project_id_kind_job_key")),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'dead')",
            name=op.f("ck_jobs_status_values")),
        sa.CheckConstraint(
            "attempts >= 0 AND max_attempts >= 1"
            " AND attempts <= max_attempts",
            name=op.f("ck_jobs_attempts_within_budget")),
    )
    op.create_index(
        op.f("ix_jobs_organisation_id"), "jobs",
        ["organisation_id"], unique=False)
    op.create_index(
        op.f("ix_jobs_project_id"), "jobs", ["project_id"], unique=False)
    op.create_index(op.f("ix_jobs_kind"), "jobs", ["kind"], unique=False)

    # The same transaction that creates the table fails it closed, on
    # PostgreSQL.
    apply_rls(op.get_bind())


def downgrade() -> None:
    """Remove the policy layer, then drop the table."""
    job_policies.remove(op.get_bind())
    op.drop_index(op.f("ix_jobs_kind"), table_name="jobs")
    op.drop_index(op.f("ix_jobs_project_id"), table_name="jobs")
    op.drop_index(op.f("ix_jobs_organisation_id"), table_name="jobs")
    op.drop_table("jobs")
