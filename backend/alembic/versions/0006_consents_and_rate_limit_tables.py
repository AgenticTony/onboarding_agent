"""The consents table and the limiter's buckets (WO-07).

Creates the two tables of WO-07: ``consents``, a tenant table with
its composite same-organisation foreign key onto ``projects`` and its
unique row per project, user and notice version; and
``rate_limit_buckets``, which is not tenant data — it carries no
``organisation_id`` because the limiter speaks before a principal
exists — holding one key's sliding window as a JSON array of attempt
epochs with integer epoch stamps, the shapes the limiter's one atomic
statement binds on both dialects.

The upgrade applies the row-level-security package in the same
transaction: the registry's consents module adds the member read and
the project member's read-own and insert-own policies with no update
or delete for anyone, and the rate-limit module fails its table
closed with no grant and no policy at all — only the service path's
``BYPASSRLS`` login role may reach it.

The downgrade removes both policy layers first — the consents
policies and grants, the limiter's levelling revoke — then drops the
tables' indexes and the tables themselves on both dialects.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-14
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.core.rls import apply_rls, consents_policies, ratelimit_policies

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the two tables and fail them closed."""
    op.create_table(
        "consents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("notice_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
            name=op.f("fk_consents_organisation_id_project_id_projects")),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f("fk_consents_organisation_id_organisations")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_consents")),
        sa.UniqueConstraint(
            "project_id", "user_id", "notice_version",
            name=op.f("uq_consents_project_id_user_id_notice_version")),
    )
    op.create_index(
        op.f("ix_consents_organisation_id"), "consents",
        ["organisation_id"], unique=False)
    op.create_index(
        op.f("ix_consents_project_id"), "consents",
        ["project_id"], unique=False)
    op.create_index(
        op.f("ix_consents_user_id"), "consents",
        ["user_id"], unique=False)
    op.create_table(
        "rate_limit_buckets",
        sa.Column("bucket_key", sa.String(length=255), nullable=False),
        sa.Column("events", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("bucket_key", name=op.f(
            "pk_rate_limit_buckets")),
    )
    op.create_index(
        op.f("ix_rate_limit_buckets_updated_at"), "rate_limit_buckets",
        ["updated_at"], unique=False)

    # The same transaction that creates the tables fails them closed
    # and attaches their policies, on PostgreSQL.
    apply_rls(op.get_bind())


def downgrade() -> None:
    """Remove the policy layers, then drop the tables."""
    consents_policies.remove(op.get_bind())
    ratelimit_policies.remove(op.get_bind())
    op.drop_index(
        op.f("ix_rate_limit_buckets_updated_at"),
        table_name="rate_limit_buckets")
    op.drop_table("rate_limit_buckets")
    op.drop_index(op.f("ix_consents_user_id"), table_name="consents")
    op.drop_index(op.f("ix_consents_project_id"), table_name="consents")
    op.drop_index(
        op.f("ix_consents_organisation_id"), table_name="consents")
    op.drop_table("consents")
