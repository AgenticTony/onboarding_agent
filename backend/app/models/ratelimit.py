"""The rate limiter's buckets (WO-07 AC-5).

The sliding window's whole state lives here: one row per key, holding
the epochs of the attempts the key's window still counts. This is not
tenant data — there is no ``organisation_id`` — because the limiter
speaks before a principal exists: preview runs without a session at
all, and acceptance's own rule puts the limiter ahead of the token
lookup. The table sits beside ``alembic_version`` on the published
allowlist of tables that carry no tenancy column, and its policy
module fails it closed with no grant and no policy at all: only the
service path, which runs as the ``BYPASSRLS`` login role, may touch
it (WO-04's live catalog walk pins both facts).

The timestamps are epoch integers, not ``UTCDateTime``, on purpose:
the limiter's one atomic statement is hand-written SQL on both
dialects, and binding plain integers keeps the statement portable —
a raw ``text()`` parameter does not pass through a column type's bind
processor, and SQLite's driver accepts no datetime parameters. The
events are a JSON array of epoch floats; ``events`` and the epoch
columns are written by that statement alone.
"""

from __future__ import annotations

from sqlalchemy import JSON, BigInteger, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class RateLimitBucket(Base):
    """One key's sliding window: the attempt epochs it still counts.

    Attributes:
        bucket_key: The key: ``{action}:addr:{address}`` or
            ``{action}:tok:{sha-256 digest}`` — the per-token key is
            the digest of the presented text, never the text, because
            a rate-limit row must not become a second place the token
            is stored.
        events: The epochs of the attempts inside the window, newest
            first, capped at a bound set by the limiter so one row
            cannot grow without limit under a flood.
        created_at: When the key was first seen, epoch seconds.
        updated_at: When the key was last touched, epoch seconds —
            the pruning column: a key no request has touched for
            longer than every configured window is deleted by the
            next limiter call.
    """

    __tablename__ = "rate_limit_buckets"

    bucket_key: Mapped[str] = mapped_column(
        String(255), primary_key=True)
    events: Mapped[list[float]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[int] = mapped_column(
        BigInteger, nullable=False)
    updated_at: Mapped[int] = mapped_column(
        BigInteger, nullable=False, index=True)
