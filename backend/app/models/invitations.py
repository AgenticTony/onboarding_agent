"""The invitations table (WO-06 S2).

An invitation is the moment a stranger is let towards a client's
project: it opens exactly one door, for exactly one email address,
exactly once. The token is 32 random bytes that exist in one route
call's local variables and in the creation response's URL, and only
its SHA-256 hexdigest is stored (``token_hash``); the raw value never
reaches the database, the logs or the audit rows, and nothing can
recover it after the response is gone.

Tenancy travels with the project reference as everywhere else: the
composite same-organisation foreign key keeps an invitation inside its
own organisation's project, because foreign-key checks run as the
table owner and bypass row-level security. User identifiers stay
plain UUID columns, never foreign keys into Supabase's ``auth``
schema (``ARCHITECTURE.md`` §10).

"Exactly one pending invitation per project and email pair" is a
database rule, not a route's memory: the partial unique index
``uq_invitations_pending_pair`` refuses a second row whose
``accepted_at`` and ``revoked_at`` are both null, on Postgres and on
SQLite alike (both dialects render the same partial index), so two
racing creations cannot both leave a pending row. The route's
revocation of the pair's earlier pending invitations is for a clean
history; the index is the guarantee. The pair is keyed on the
case-folded address (``email_key``): a mailbox is one mailbox however
it was typed, acceptance will match it case-insensitively, and the
display column keeps the address exactly as entered.

Acceptance is WO-07's and writes nothing here but ``accepted_at`` and
``accepted_by_user_id`` when it lands. The role column is closed to
``client`` today — the one role an invitation may carry in this order.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import TenantBase, TimestampMixin

#: The partial-index condition: an invitation is pending exactly while
#: it is neither accepted nor revoked. A literal, not an expression
#: object, so both dialects render the same predicate.
_PENDING_PAIR_CONDITION = (
    "accepted_at IS NULL AND revoked_at IS NULL")


class Invitation(TimestampMixin, TenantBase):
    """One invitation for one email into one project.

    Attributes:
        id: The invitation's id.
        organisation_id: The owning organisation (from ``TenantBase``).
        project_id: The project the invitation opens, inside the same
            organisation by the composite foreign key.
        email: The one email address the invitation is bound to
            (ADR-004); a bare link in someone else's hands opens
            nothing. The display form, as the validator normalised
            it: domain lower-cased, local part as entered.
        email_key: The case-folded form of *email* — the pair identity
            the partial unique index and the superseding update key
            on, because one mailbox is one mailbox however it was
            typed and acceptance will match it case-insensitively.
        role: The role the invitee will hold; ``client``, the only
            value the CHECK admits.
        token_hash: The SHA-256 hexdigest of the raw token, unique;
            the raw token itself exists only in the creation
            response's URL.
        expires_at: When the invitation stops opening anything.
        accepted_at: When the named email accepted, if ever (WO-07).
        accepted_by_user_id: Who accepted it, when that happens; a
            plain column, never a foreign key into Supabase's
            ``auth`` schema.
        revoked_at: When an organisation member revoked it, if ever.
        created_at: Row creation time (from ``TimestampMixin``).
        updated_at: Row update time (from ``TimestampMixin``).
    """

    __tablename__ = "invitations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
        ),
        UniqueConstraint("token_hash"),
        CheckConstraint("role IN ('client')", name="role_values"),
        Index(
            "uq_invitations_pending_pair",
            "project_id", "email_key",
            unique=True,
            postgresql_where=text(_PENDING_PAIR_CONDITION),
            sqlite_where=text(_PENDING_PAIR_CONDITION),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    email_key: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(
        String(16), nullable=False, default="client")
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime.datetime] = mapped_column(nullable=False)
    accepted_at: Mapped[datetime.datetime | None] = mapped_column()
    accepted_by_user_id: Mapped[uuid.UUID | None] = mapped_column()
    revoked_at: Mapped[datetime.datetime | None] = mapped_column()
