"""The consents table (WO-07 AC-6).

A consent is a fact a person asserted about a document version: one
row per user, project and notice version, written by the one route
that records it and never edited — the policies grant ``SELECT`` and
``INSERT`` to ``authenticated`` and nothing else, so a consent cannot
be rewritten, only superseded by a new version's new row.

Tenancy travels with the project reference as everywhere else: the
composite same-organisation foreign key keeps a consent inside its
own organisation's project. User identifiers stay a plain UUID
column, never a foreign key into Supabase's ``auth`` schema
(``ARCHITECTURE.md`` §10). The notice's version is an integer because
the code pins it as one constant; its text lives under ``legal/``,
and the row records which version the person saw, not the text.
"""

from __future__ import annotations

import uuid

from sqlalchemy import (
    ForeignKeyConstraint,
    Integer,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import TenantBase, TimestampMixin


class Consent(TimestampMixin, TenantBase):
    """One person's consent to one privacy-notice version, for one project.

    Attributes:
        id: The consent's id.
        organisation_id: The owning organisation (from ``TenantBase``).
        project_id: The project the consent was recorded for, inside
            the same organisation by the composite foreign key.
        user_id: Who consented — the verified principal's subject,
            never a body field.
        notice_version: The version of the privacy notice consented
            to; the code pins the current one and the body may not
            name another.
        created_at: Row creation time (from ``TimestampMixin``).
        updated_at: Row update time (from ``TimestampMixin``); the
            row is append-only in practice — no policy grants an
            update — and the mixin stays because every tenant table
            shares it.
    """

    __tablename__ = "consents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
        ),
        UniqueConstraint("project_id", "user_id", "notice_version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        nullable=False, index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    notice_version: Mapped[int] = mapped_column(
        Integer, nullable=False)
