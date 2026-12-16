"""Finding keys and finding links (WO-13 S2).

Gives ``findings`` the stable key idempotent re-runs deduplicate on —
a partial unique index over ``(organisation_id, project_id,
finding_key)`` covering only the rows that carry a key, so creators
without a stable identity may hold none (PostgreSQL "Partial
Indexes": a unique index over a subset enforces uniqueness among the
rows satisfying the predicate; SQLite's CREATE INDEX carries the same
WHERE clause) — plus the composite unique ``(organisation_id, id)``
the link rows reference, and the one new table:

``finding_requirements`` links a finding to each requirement it is
about — a contradiction to both of the requirements that disagree.
It is a tenant table: the tenancy column, composite same-organisation
keys onto ``projects``, ``findings`` and ``requirements``, and one
unique row per (organisation, finding, requirement).

The upgrade applies the row-level-security package in the same
transaction: the registry's finding-link module gives the new table
the same policies ``findings`` holds — organisation members read and
the working roles write — and a project member nothing at all.

The downgrade removes the policy layer first — the levelling revoke —
then drops the link table's indexes and the table itself, the key's
partial index, the composite unique and the key column.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-16
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.core.rls import apply_rls, finding_link_policies

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

# The partial condition of the key's unique index, identical to the
# ORM model's (app/models/findings.py).
_KEYED_CONDITION = sa.text("finding_key IS NOT NULL")


def upgrade() -> None:
    """Add the key, its index, and the link table; fail it closed."""
    # Batch mode: SQLite has no ALTER ADD CONSTRAINT, so the column
    # and the composite unique travel through Alembic's copy-and-move
    # there and as plain statements on PostgreSQL.
    with op.batch_alter_table("findings") as batch:
        batch.add_column(
            sa.Column("finding_key", sa.String(length=100),
                      nullable=True))
        batch.create_unique_constraint(
            "uq_findings_organisation_id_id",
            ["organisation_id", "id"])
    op.create_index(
        "uq_findings_project_finding_key", "findings",
        ["organisation_id", "project_id", "finding_key"], unique=True,
        postgresql_where=_KEYED_CONDITION,
        sqlite_where=_KEYED_CONDITION)

    op.create_table(
        "finding_requirements",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("finding_id", sa.Uuid(), nullable=False),
        sa.Column("requirement_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
            name=op.f(
                "fk_finding_requirements_organisation_id_project_id"
                "_projects")),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f(
                "fk_finding_requirements_organisation_id_organisations")),
        sa.ForeignKeyConstraint(
            ["organisation_id", "finding_id"],
            ["findings.organisation_id", "findings.id"],
            name="fk_finding_requirements_finding_id_findings"),
        sa.ForeignKeyConstraint(
            ["organisation_id", "requirement_id"],
            ["requirements.organisation_id", "requirements.id"],
            name="fk_finding_requirements_requirement_id_requirements"),
        sa.PrimaryKeyConstraint(
            "id", name=op.f("pk_finding_requirements")),
        # The explicit name, shared with the model: the convention's
        # rendering is 65 characters, over PostgreSQL's 63-byte limit.
        sa.UniqueConstraint(
            "organisation_id", "finding_id", "requirement_id",
            name="uq_finding_requirements_finding_id_requirement_id"),
    )
    op.create_index(
        op.f("ix_finding_requirements_organisation_id"),
        "finding_requirements", ["organisation_id"], unique=False)
    op.create_index(
        op.f("ix_finding_requirements_project_id"),
        "finding_requirements", ["project_id"], unique=False)
    op.create_index(
        op.f("ix_finding_requirements_finding_id"),
        "finding_requirements", ["finding_id"], unique=False)
    op.create_index(
        op.f("ix_finding_requirements_requirement_id"),
        "finding_requirements", ["requirement_id"], unique=False)

    # The same transaction that creates the table fails it closed, on
    # PostgreSQL.
    apply_rls(op.get_bind())


def downgrade() -> None:
    """Remove the policy layer, then the links and the key."""
    finding_link_policies.remove(op.get_bind())
    op.drop_index(
        op.f("ix_finding_requirements_requirement_id"),
        table_name="finding_requirements")
    op.drop_index(
        op.f("ix_finding_requirements_finding_id"),
        table_name="finding_requirements")
    op.drop_index(
        op.f("ix_finding_requirements_project_id"),
        table_name="finding_requirements")
    op.drop_index(
        op.f("ix_finding_requirements_organisation_id"),
        table_name="finding_requirements")
    op.drop_table("finding_requirements")
    op.drop_index(
        "uq_findings_project_finding_key", table_name="findings")
    with op.batch_alter_table("findings") as batch:
        batch.drop_constraint(
            "uq_findings_organisation_id_id", type_="unique")
        batch.drop_column("finding_key")
