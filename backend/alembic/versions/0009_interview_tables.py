"""The interview tables: discovery sessions and messages (WO-14 S1).

Two tenant tables. ``discovery_sessions`` holds one interview about
one project, with the closed status set ``active``/``paused``/
``completed`` and the partial unique index over
``(organisation_id, project_id)`` covering only the active rows —
the one-active-session-per-project rule itself. ``messages`` holds
the transcript: one row per message, one client message and at most
one assistant message per ``(session, turn, role)``, the sender's
user id on client rows and nobody's on assistant rows, and the
planner's targeted slots recorded on the assistant row.

The upgrade applies the row-level-security package in the same
transaction: the registry's interview module gives both tables the
policies of ``ARCHITECTURE.md`` §4's matrix and the session table its
column-freezing guard trigger.

The downgrade removes the policy layer first — trigger, function,
policies, grants — then drops the indexes and both tables.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-17
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.core.rls import apply_rls, interview_policies

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

# The partial condition of the one-active-session index, identical to
# the ORM model's (app/models/interview.py).
_ACTIVE_CONDITION = sa.text("status = 'active'")


def upgrade() -> None:
    """Create both interview tables; fail them closed."""
    op.create_table(
        "discovery_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("framework_version", sa.String(length=16),
                  nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
            name=op.f(
                "fk_discovery_sessions_organisation_id_project_id"
                "_projects")),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f(
                "fk_discovery_sessions_organisation_id_organisations")),
        sa.PrimaryKeyConstraint(
            "id", name=op.f("pk_discovery_sessions")),
        sa.UniqueConstraint(
            "organisation_id", "id",
            name=op.f("uq_discovery_sessions_organisation_id_id")),
        sa.CheckConstraint(
            "status IN ('active', 'paused', 'completed')",
            name="status_values"),
    )
    op.create_index(
        op.f("ix_discovery_sessions_organisation_id"),
        "discovery_sessions", ["organisation_id"], unique=False)
    op.create_index(
        op.f("ix_discovery_sessions_project_id"),
        "discovery_sessions", ["project_id"], unique=False)
    op.create_index(
        "uq_discovery_sessions_project_active", "discovery_sessions",
        ["organisation_id", "project_id"], unique=True,
        postgresql_where=_ACTIVE_CONDITION,
        sqlite_where=_ACTIVE_CONDITION)

    op.create_table(
        "messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("turn", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("sender_user_id", sa.Uuid(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("targeted_slots", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["organisation_id", "session_id"],
            ["discovery_sessions.organisation_id",
             "discovery_sessions.id"],
            name="fk_messages_session_id_discovery_sessions"),
        sa.ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
            name=op.f("fk_messages_organisation_id_project_id_projects")),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f("fk_messages_organisation_id_organisations")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_messages")),
        sa.UniqueConstraint(
            "organisation_id", "id",
            name=op.f("uq_messages_organisation_id_id")),
        sa.CheckConstraint("role IN ('client', 'assistant')",
                           name="role_values"),
        sa.CheckConstraint("turn >= 1", name="turn_at_least_one"),
        sa.UniqueConstraint(
            "organisation_id", "session_id", "turn", "role",
            name="uq_messages_session_turn_role"),
    )
    op.create_index(
        op.f("ix_messages_organisation_id"),
        "messages", ["organisation_id"], unique=False)
    op.create_index(
        op.f("ix_messages_project_id"),
        "messages", ["project_id"], unique=False)
    op.create_index(
        op.f("ix_messages_session_id"),
        "messages", ["session_id"], unique=False)

    # The same transaction that creates the tables fails them closed,
    # on PostgreSQL.
    apply_rls(op.get_bind())


def downgrade() -> None:
    """Remove the policy layer, then both tables and their indexes."""
    interview_policies.remove(op.get_bind())
    op.drop_index(op.f("ix_messages_session_id"), table_name="messages")
    op.drop_index(op.f("ix_messages_project_id"), table_name="messages")
    op.drop_index(op.f("ix_messages_organisation_id"),
                  table_name="messages")
    op.drop_table("messages")
    op.drop_index(
        "uq_discovery_sessions_project_active",
        table_name="discovery_sessions")
    op.drop_index(
        op.f("ix_discovery_sessions_project_id"),
        table_name="discovery_sessions")
    op.drop_index(
        op.f("ix_discovery_sessions_organisation_id"),
        table_name="discovery_sessions")
    op.drop_table("discovery_sessions")
