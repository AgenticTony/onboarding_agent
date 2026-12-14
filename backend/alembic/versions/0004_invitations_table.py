"""The invitations table (WO-06 S2).

Creates the one tenant table of WO-06 Slice S2 with its indexes, the
closed role ``CHECK``, the unique constraint on the token hash and the
composite same-organisation foreign key onto ``projects``, then applies
the row-level-security package in the same upgrade — the registry's
invitation module adds the member policies and the working-role
writes, with no project-member policy at all, so no revision of this
database ever leaves the table reachable by a client.

The one-pending-per-pair rule is the partial unique index
``uq_invitations_pending_pair`` over ``(project_id, email_key)`` where
both ``accepted_at`` and ``revoked_at`` are null — the same partial
index on Postgres and on SQLite, so both dialects refuse a second
pending row for one pair under a race. The pair is keyed on
``email_key``, the case-folded form of the address: one mailbox is one
pair however it was typed, and the display column ``email`` keeps the
address exactly as entered.

The downgrade removes the invitation policy layer first — policies,
grants — then drops the table's indexes and the table itself on both
dialects.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-14
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.core.rls import apply_rls, invitation_policies

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

#: The partial-index condition, spelled once: an invitation is pending
#: exactly while it is neither accepted nor revoked.
_PENDING_PAIR = "accepted_at IS NULL AND revoked_at IS NULL"


def upgrade() -> None:
    """Create the invitations table and fail it closed."""
    op.create_table(
        "invitations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("email_key", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True),
                  nullable=True),
        sa.Column("accepted_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True),
                  nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "role IN ('client')",
            name=op.f("ck_invitations_role_values")),
        sa.ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
            name=op.f("fk_invitations_organisation_id_project_id_projects")),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f("fk_invitations_organisation_id_organisations")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invitations")),
        sa.UniqueConstraint(
            "token_hash", name=op.f("uq_invitations_token_hash")),
    )
    op.create_index(
        op.f("ix_invitations_organisation_id"), "invitations",
        ["organisation_id"], unique=False)
    op.create_index(
        op.f("ix_invitations_project_id"), "invitations",
        ["project_id"], unique=False)
    op.create_index(
        "uq_invitations_pending_pair", "invitations",
        ["project_id", "email_key"], unique=True,
        postgresql_where=sa.text(_PENDING_PAIR),
        sqlite_where=sa.text(_PENDING_PAIR))

    # The same transaction that creates the table fails it closed and
    # attaches its policies, on PostgreSQL.
    apply_rls(op.get_bind())


def downgrade() -> None:
    """Remove the invitation policies, then drop the table."""
    invitation_policies.remove(op.get_bind())
    op.drop_index(
        "uq_invitations_pending_pair", table_name="invitations")
    op.drop_index(
        op.f("ix_invitations_project_id"), table_name="invitations")
    op.drop_index(
        op.f("ix_invitations_organisation_id"), table_name="invitations")
    op.drop_table("invitations")
