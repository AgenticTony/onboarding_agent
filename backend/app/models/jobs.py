"""The job queue's table (WO-13 S1).

One Postgres-backed queue (ADR-020): a row is one background job with
its lease, its retry state and its idempotency key. The table is tenant
data — a job carries its organisation and project — so it inherits
``TenantBase`` and its policy module fails it closed with no grant and
no policy for any client role (the policy matrix of ARCHITECTURE.md §4
gives ``jobs`` no client read at all): only the service path, which
runs as the ``BYPASSRLS`` login role and scopes every statement by the
organisation and project on the job, may touch it.

Statuses: ``pending`` (runnable at ``run_at``), ``running`` (a lease is
held), ``succeeded`` (terminal) and ``dead`` (terminal: attempts used
up, parked for the admin with the last error's class and status alone —
never its message text, which may carry anything a client said).

``max_attempts`` is stamped from the handler registry when the job is
offered, so a row is self-contained: the claim's one statement can
compare ``attempts`` against it without a join to Python. ``payload``
is the handler's input (S2's turn ids and the like); ``job_key`` makes
offering idempotent — two requests offering the same key for one
project produce one job. The key belongs to its project: the same key
under another project or organisation is another job, so one tenant's
key can never resolve to another tenant's row.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    ForeignKeyConstraint,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import TenantBase, TimestampMixin


class Job(TimestampMixin, TenantBase):
    """One background job: its lease, its retries, its idempotency key.

    Attributes:
        id: The job's id.
        project_id: The project the job works on; the composite foreign
            key keeps it a project of the job's own organisation.
        kind: The registered job kind this row runs (``extract.turn``
            and its siblings arrive with the orders that own them).
        job_key: The idempotency key: two offers of one
            ``(organisation, project, kind, job_key)`` produce one job.
        status: ``pending``, ``running``, ``succeeded`` or ``dead``.
        attempts: Claims made so far; incremented by the claim itself.
        max_attempts: The attempt budget, stamped from the registry at
            offer time.
        lease_holder: Which drainer holds the running lease, or
            ``None`` when no lease is held.
        lease_expires_at: When the lease may be taken over, or
            ``None``.
        run_at: The earliest moment this job may be claimed again —
            the back-off's gate.
        last_error_class: The class name of the last failure, alone.
        last_error_status: An HTTP-like status code the last failure
            carried, or ``None``; never any message text.
        payload: The handler's input.
    """

    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("organisation_id", "project_id", "kind",
                         "job_key"),
        ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
        ),
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'dead')",
            name="status_values"),
        CheckConstraint(
            "attempts >= 0 AND max_attempts >= 1"
            " AND attempts <= max_attempts",
            name="attempts_within_budget"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    job_key: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    lease_holder: Mapped[str | None] = mapped_column(String(255))
    lease_expires_at: Mapped[datetime.datetime | None] = mapped_column()
    run_at: Mapped[datetime.datetime] = mapped_column(nullable=False)
    last_error_class: Mapped[str | None] = mapped_column(String(255))
    last_error_status: Mapped[int | None] = mapped_column(Integer)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON)
