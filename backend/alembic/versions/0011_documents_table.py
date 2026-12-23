"""The documents table (WO-16 S1).

One row per uploaded client document: the validated original name as
metadata, the declared and sniffed types, the generated storage key
under the quarantine/clean prefixes, the closed status set only the
upload route and the scan job write, the streamed size and content
hash, and the scan verdict's evidence columns. A partial unique
index over ``(organisation_id, project_id, content_sha256)``
covering only rows that carry a hash makes a retried upload of the
same content one row (the keyed-findings shape of 0008), and the
storage key itself is unique — it is generated, and a collision
would mean one object wearing two documents.

The upgrade applies the row-level-security package in the same
transaction: the registry's document module gives the table the
policy matrix row of ``ARCHITECTURE.md`` §4 — organisation members
read and the working roles write; a project member reads their own
project's documents and inserts their own uploads, and both insert
paths admit only the newborn shape (``quarantined``, no scan
evidence, a storage key the quarantine layout generated); and no
project-member update or delete policy exists at all, which is what
keeps a client out of the status column.

The downgrade removes the policy layer first — the levelling revoke
— then drops the table's indexes and the table itself.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-17
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.core.rls import apply_rls, document_policies

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

# The partial condition of the retry identity's unique index,
# identical to the ORM model's (app/models/documents.py).
_HASHED_CONDITION = sa.text("content_sha256 IS NOT NULL")


def upgrade() -> None:
    """Create the documents table, and fail it closed."""
    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("uploaded_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("original_name", sa.String(length=255),
                  nullable=False),
        sa.Column("declared_type", sa.String(length=8), nullable=False),
        sa.Column("sniffed_type", sa.String(length=8), nullable=False),
        sa.Column("storage_key", sa.String(length=500), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=True),
        sa.Column("scan_verdict", sa.String(length=16), nullable=True),
        sa.Column("scan_engines", sa.JSON(none_as_null=True),
                  nullable=True),
        sa.Column("scan_signature_versions",
                  sa.JSON(none_as_null=True), nullable=True),
        sa.Column("scan_matched_rule", sa.String(length=255),
                  nullable=True),
        sa.Column("scanned_at", sa.DateTime(timezone=True),
                  nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "status IN ('quarantined', 'clean', 'rejected', 'failed')",
            name=op.f("ck_documents_status_values")),
        sa.ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
            name=op.f("fk_documents_organisation_id_project_id_projects")),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"],
            name=op.f("fk_documents_organisation_id_organisations")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
        sa.UniqueConstraint(
            "storage_key",
            name=op.f("uq_documents_storage_key")),
    )
    op.create_index(
        op.f("ix_documents_organisation_id"), "documents",
        ["organisation_id"], unique=False)
    op.create_index(
        op.f("ix_documents_project_id"), "documents",
        ["project_id"], unique=False)
    op.create_index(
        op.f("ix_documents_uploaded_by_user_id"), "documents",
        ["uploaded_by_user_id"], unique=False)
    op.create_index(
        "uq_documents_organisation_id_project_id_content_sha256",
        "documents",
        ["organisation_id", "project_id", "content_sha256"],
        unique=True,
        sqlite_where=_HASHED_CONDITION,
        postgresql_where=_HASHED_CONDITION,
    )
    apply_rls(op.get_bind())


def downgrade() -> None:
    """Remove the policy layer, then the table and its indexes."""
    document_policies.remove(op.get_bind())
    op.drop_index(
        "uq_documents_organisation_id_project_id_content_sha256",
        table_name="documents")
    op.drop_index(
        op.f("ix_documents_uploaded_by_user_id"), table_name="documents")
    op.drop_index(
        op.f("ix_documents_project_id"), table_name="documents")
    op.drop_index(
        op.f("ix_documents_organisation_id"), table_name="documents")
    op.drop_table("documents")
