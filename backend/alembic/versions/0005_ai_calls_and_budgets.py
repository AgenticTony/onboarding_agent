"""The ai_calls ledger and the organisation budget columns.

Creates the model-usage ledger of WO-12 S2 with its composite
same-organisation project key, its closed CHECK enumerations, the
exact-decimal cost column and the ``(organisation_id, created_at)``
index that serves each organisation's monthly budget sum, then applies
the row-level-security package in the same upgrade — the registry's
ai_calls module grants ``authenticated`` SELECT only, with one policy
for an active organisation member and nothing at all for a project
member. The ``inference_geo`` column carries no CHECK: the reference
types it a string or null, not a closed set, so it is recorded as the
provider reports it, cut to the column's 32 characters before the
insert — no geography string can lose a paid row.

``organisations`` gains exactly two additive nullable columns — the
monthly token budget and the monthly cost budget — each with one CHECK
(a budget, when set, is zero or more). NULL is the design: it means the
organisation has no budget of its own and the settings defaults bound
it (``PORTAL_LLM_DEFAULT_MONTHLY_TOKEN_BUDGET`` /
``PORTAL_LLM_DEFAULT_MONTHLY_COST_BUDGET``), never "unlimited". The
default is not frozen into the database: a new value applies to every
NULL-budget organisation as soon as the process has loaded it — no
migration, no change to any row. A nullable
column with no default lets Postgres add it without touching a row.
The most central table in the system is only ever added to here — no
type change, no rewrite of existing rows, and no index: the budget sum
reads ``ai_calls`` alone.

The downgrade removes the ai_calls policy layer first, then drops the
table and the two budget columns, on both dialects.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-14
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import CheckConstraint

from alembic import op
from app.core.rls import ai_call_policies, apply_rls

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the ledger, add the budgets, fail the table closed."""
    op.create_table(
        "ai_calls",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("purpose", sa.String(length=32), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=False),
        sa.Column("prompt_version", sa.String(length=64), nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), nullable=False),
        sa.Column("cost", sa.Numeric(precision=12, scale=6),
                  nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("stop_reason", sa.String(length=32), nullable=True),
        sa.Column("inference_geo", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "purpose IN ('interview_reply', 'extraction', 'gap_analysis',"
            " 'followup_generation', 'complexity_assessment',"
            " 'prd_narrative', 'document_grounding', 'image_description')",
            name=op.f("ck_ai_calls_purpose_values")),
        sa.CheckConstraint(
            "outcome IN ('ok', 'refusal', 'truncated', 'malformed_output',"
            " 'spend_limit', 'provider_error', 'connection_error',"
            " 'incomplete_turn')",
            name=op.f("ck_ai_calls_outcome_values")),
        sa.CheckConstraint(
            "input_tokens >= 0", name=op.f("ck_ai_calls_input_tokens_non_negative")),
        sa.CheckConstraint(
            "output_tokens >= 0",
            name=op.f("ck_ai_calls_output_tokens_non_negative")),
        sa.CheckConstraint(
            "cost >= 0", name=op.f("ck_ai_calls_cost_non_negative")),
        sa.CheckConstraint(
            "latency_ms >= 0", name=op.f("ck_ai_calls_latency_non_negative")),
        sa.ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
            name=op.f("fk_ai_calls_organisation_id_project_id_projects")),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f("fk_ai_calls_organisation_id_organisations")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_calls")),
    )
    op.create_index(
        op.f("ix_ai_calls_organisation_id"), "ai_calls",
        ["organisation_id"], unique=False)
    op.create_index(
        "ix_ai_calls_organisation_id_created_at", "ai_calls",
        ["organisation_id", "created_at"], unique=False)

    # exactly two additive nullable columns, no default, no rewrite:
    # NULL means the organisation has no budget of its own and the
    # settings defaults bound it — not frozen here, so a new default
    # reaches every NULL-budget organisation as soon as the process
    # has loaded it, with no migration and no row change. One CHECK
    # each, inline in the column — SQLite can ALTER no other way —
    # stating a budget, when set, is zero or more.
    op.add_column(
        "organisations",
        sa.Column(
            "monthly_token_budget", sa.BigInteger(),
            CheckConstraint(
                "monthly_token_budget IS NULL"
                " OR monthly_token_budget >= 0",
                name=op.f(
                    "ck_organisations_monthly_token_budget_non_negative")),
            nullable=True,
            comment=(
                "The organisation's monthly model-token budget, or NULL"
                " when it has none of its own — NULL means the settings"
                " default bounds it, never 'unlimited'.")),
    )
    op.add_column(
        "organisations",
        sa.Column(
            "monthly_cost_budget", sa.Numeric(precision=12, scale=6),
            CheckConstraint(
                "monthly_cost_budget IS NULL OR monthly_cost_budget >= 0",
                name=op.f(
                    "ck_organisations_monthly_cost_budget_non_negative")),
            nullable=True,
            comment=(
                "The organisation's monthly model-cost budget, exact"
                " decimal, or NULL when it has none of its own — NULL"
                " means the settings default bounds it, never"
                " 'unlimited'.")),
    )

    # The same transaction that creates the table fails it closed and
    # attaches its one policy, on PostgreSQL.
    apply_rls(op.get_bind())


def downgrade() -> None:
    """Remove the ledger policies, then the table and the budgets."""
    ai_call_policies.remove(op.get_bind())
    op.drop_index(
        "ix_ai_calls_organisation_id_created_at", table_name="ai_calls")
    op.drop_index(
        op.f("ix_ai_calls_organisation_id"), table_name="ai_calls")
    op.drop_table("ai_calls")
    op.drop_column("organisations", "monthly_cost_budget")
    op.drop_column("organisations", "monthly_token_budget")
