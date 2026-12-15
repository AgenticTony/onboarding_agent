"""The job queue package (WO-13).

One Postgres-backed queue with leases (ADR-020). The registry is where
a job kind exists; the queue offers, claims and records; the drainer
runs the loop as a thread inside the API or in the foreground worker
(``python -m app.worker``). Slice S1 ships the machinery alone: every
production kind arrives with the order that owns it.
"""

from __future__ import annotations

from app.jobs.drainer import Drainer, DrainerThread
from app.jobs.queue import (
    BACKOFF_BASE_SECONDS,
    BACKOFF_CAP_SECONDS,
    DRAIN_PASS_LIMIT,
    LEASE_SECONDS,
    ClaimedJob,
    DrainResult,
    backoff_seconds,
    claim,
    clock,
    complete,
    default_holder,
    drain_all_registered,
    drain_once,
    fail,
    offer,
    park_expired_leases,
)
from app.jobs.registry import (
    JobHandler,
    JobSpec,
    UnknownJobKind,
    kinds,
    register,
    spec,
    unregister,
)

__all__ = [
    "BACKOFF_BASE_SECONDS",
    "BACKOFF_CAP_SECONDS",
    "DRAIN_PASS_LIMIT",
    "LEASE_SECONDS",
    "ClaimedJob",
    "DrainResult",
    "Drainer",
    "DrainerThread",
    "JobHandler",
    "JobSpec",
    "UnknownJobKind",
    "backoff_seconds",
    "claim",
    "clock",
    "complete",
    "default_holder",
    "drain_all_registered",
    "drain_once",
    "fail",
    "kinds",
    "offer",
    "park_expired_leases",
    "register",
    "spec",
    "unregister",
]
