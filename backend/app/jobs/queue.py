"""The queue: idempotent offers, one-statement claims, leases, retries.

One Postgres-backed queue with leases (ADR-020; ARCHITECTURE.md §8).
Every claim is one statement — an ``UPDATE`` over a sub-``SELECT`` that
carries ``FOR UPDATE SKIP LOCKED`` on PostgreSQL, so two drainers can
never hold one job: the row lock the inner select takes is held to the
outer update's commit, and a second claimant's select skips the locked
row (PostgreSQL ``SELECT`` reference: ``SKIP LOCKED`` skips rows that
cannot be locked immediately, the documented pattern for "multiple
consumers accessing a queue-like table"; in a sub-``SELECT`` only the
rows returned to the outer query are locked). SQLite has no row locks;
its one writer at a time makes the same single statement atomic there —
the "equivalent single-writer claim" of AC-1 — because SQLAlchemy's
SQLite dialect omits the locking clause (verified against the installed
2.1.10: the identical statement object renders with
``FOR UPDATE SKIP LOCKED`` on the PostgreSQL dialect and without it on
SQLite's).

Transactions stay short and in one order (the WO-07 deadlock lesson):
a claim is one statement in one transaction; the outcome — success,
retry or the dead park — is one more. The handler runs between them,
outside any transaction, on the service path, scoped by the
organisation and project on the job.

An outcome is only recorded by the lease's holder: ``complete`` and
``fail`` match the holder stamped on the claim, so a drainer whose
lease expired and was taken over cannot stamp its outcome over the
successor's run — the row its write would touch is no longer its row.

Time has one source here: :func:`clock`. Every stamp — the offer's
``run_at``, the lease's expiry, the back-off's gate — reads it, and
only it, so a test freezes the queue by freezing this one function. A
drainer never sleeps to wait out a back-off: the delay lives in
``run_at`` and the claim simply does not see the job until the clock
passes it.
"""

from __future__ import annotations

import dataclasses
import datetime
import logging
import os
import threading
import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.jobs import registry
from app.models import Job
from app.models.base import utcnow

logger = logging.getLogger(__name__)

#: How long one claim's lease holds, seconds. Fixed at claim time and
#: never renewed: a handler that outlives its lease can be run again by
#: another drainer, which is why handlers are idempotent by job key —
#: renewing would instead let a wedged handler pin a job forever.
LEASE_SECONDS = 300.0

#: The back-off curve's base and cap, seconds: the delay before the
#: Nth retry is ``min(BASE * 2**(N-1), CAP)``.
BACKOFF_BASE_SECONDS = 5.0
BACKOFF_CAP_SECONDS = 300.0

#: How many jobs one ``drain_once`` pass claims, one at a time.
DRAIN_PASS_LIMIT = 20

#: The attempt-budget ceiling, mirrored from the registry so a bad
#: explicit budget stops the offer, not the database.
_MAX_ATTEMPTS_CEILING = 20

#: The class recorded for a job whose final attempt died with its
#: holder — a crashed or killed process. It names the outcome, never
#: anything a client said.
_LEASE_EXPIRED_CLASS = "LeaseExpired"


def clock() -> datetime.datetime:
    """Return the queue's now: aware UTC.

    The queue's only source of time — offers, claims, leases, retries
    and the dead park all stamp from here and from nowhere else, so a
    test that freezes this function freezes the whole queue.

    Returns:
        The current moment as an aware UTC datetime.
    """
    return utcnow()


def backoff_seconds(attempt: int) -> float:
    """Return the delay before the next try of a job that has failed.

    Pure and pinned by test: ``min(BASE * 2**(attempt-1), CAP)`` —
    5, 10, 20, 40, 80, 160, then 300 from the seventh attempt on. A
    drainer never sleeps this delay; it lands in ``run_at`` and the
    claim does not see the job until the clock passes it.

    Args:
        attempt: The attempt number that just failed, 1 or greater.

    Returns:
        The delay in seconds, capped.

    Raises:
        ValueError: When *attempt* is below 1 — there is no retry
            delay for an attempt that never happened.
    """
    if attempt < 1:
        raise ValueError(
            f"the back-off needs a failed attempt number, got {attempt}")
    return min(
        BACKOFF_BASE_SECONDS * 2 ** (attempt - 1), BACKOFF_CAP_SECONDS)


@dataclasses.dataclass(frozen=True)
class ClaimedJob:
    """One job in a drainer's hand, with no transaction open.

    Attributes:
        id: The job's id.
        organisation_id: The organisation the job belongs to.
        project_id: The project the job works on.
        kind: The registered kind.
        job_key: The idempotency key.
        payload: The handler's input, or ``None``.
        attempts: Claims made so far, this one included.
        max_attempts: The attempt budget stamped at offer time.
        lease_holder: The drainer holding this claim's lease — the
            only identity whose outcome write the queue will accept.
    """

    id: uuid.UUID
    organisation_id: uuid.UUID
    project_id: uuid.UUID
    kind: str
    job_key: str
    payload: dict[str, Any] | None
    attempts: int
    max_attempts: int
    lease_holder: str


@dataclasses.dataclass(frozen=True)
class DrainResult:
    """What one ``drain_once`` did.

    Attributes:
        claimed: Jobs claimed.
        succeeded: Handlers that returned.
        retried: Handlers that raised and will be retried.
        dead: Handlers whose failure used up the attempt budget.
    """

    claimed: int
    succeeded: int
    retried: int
    dead: int


def default_holder() -> str:
    """Return a drainer identity: process and one fresh token.

    No personal data (invariant 8): the host name named a machine a
    human owns, so it is not here — the process id and a random token
    name nobody. Two drainers on one host stay distinguishable by
    their token.

    Returns:
        The holder string stamped on a claim's lease.
    """
    return f"{os.getpid()}:{uuid.uuid4().hex[:12]}"


def offer(
        *,
        kind: str,
        job_key: str,
        organisation_id: uuid.UUID,
        project_id: uuid.UUID,
        payload: dict[str, Any] | None = None,
        max_attempts: int | None = None,
        now: datetime.datetime | None = None,
        session: Session | None = None,
) -> uuid.UUID:
    """Offer one job, idempotently by the project's ``(kind, job_key)``.

    Two requests offering the same key for one project produce one
    job: the second offer returns the first's id, and only the first's
    ``payload`` and attempt budget are kept — a repeat offer changes
    nothing. A key belongs to the project it was first offered under:
    the same key for another project, or another organisation, is
    another job, so one tenant's key can never resolve to another
    tenant's row. The kind must be registered: an unknown kind is
    refused here, when the job is offered, never at claim time.

    The offer runs in a session of its own and is committed before it
    returns, unless *session* hands it a caller's transaction to join.

    Args:
        kind: The registered job kind.
        job_key: The idempotency key, unique within the project and
            kind.
        organisation_id: The organisation the job belongs to.
        project_id: The project the job works on.
        payload: The handler's input, or ``None``.
        max_attempts: The attempt budget; the registry's when omitted.
        now: The moment to stamp; the queue's clock when omitted.
        session: A caller's session whose transaction this offer joins;
            omitted, the offer opens and commits one of its own. A
            joined offer writes its row into the caller's transaction
            and commits and rolls back nothing itself: no other session
            sees the job until the caller commits, and the caller's
            rollback takes the job with whatever else it wrote. The
            turn engine uses this to store a reply and its extraction
            job as one write. The row is flushed before the offer
            returns, so a refused insert raises from here.

    Returns:
        The job's id — the existing row's when the key was already
        offered for this project.

    Raises:
        UnknownJobKind: When no handler is registered under *kind*.
        ValueError: When *max_attempts* is given and out of range.
        sqlalchemy.exc.IntegrityError: Only in a joined session: the
            row's insert was refused, and the refusal is the caller's
            to handle. Inside one transaction there is no re-reading
            the winner of a race — on PostgreSQL the refused statement
            has aborted the whole transaction — so a joined offer never
            recovers on its own, and an offer of its own always does.
    """
    spec = registry.spec(kind)
    budget = spec.max_attempts if max_attempts is None else max_attempts
    if not 1 <= budget <= _MAX_ATTEMPTS_CEILING:
        raise ValueError(
            f"max_attempts must be 1 to {_MAX_ATTEMPTS_CEILING},"
            f" got {budget}")
    moment = _utc(clock() if now is None else now)
    offered = Job(
        id=uuid.uuid4(),
        organisation_id=organisation_id,
        project_id=project_id,
        kind=kind,
        job_key=job_key,
        status="pending",
        attempts=0,
        max_attempts=budget,
        run_at=moment,
        created_at=moment,
        updated_at=moment,
        payload=payload,
    )
    if session is not None:
        # the caller's transaction: written here, committed by the caller
        return _offer_in(session, offered, joined=True)
    with SessionLocal() as own:
        return _offer_in(own, offered, joined=False)


def _offer_in(session: Session, offered: Job, *, joined: bool) -> uuid.UUID:
    """Write one offered job through *session*, idempotent by its key.

    The key is read first and the row inserted on a miss. On the one
    race two offers of one key can run, the unique constraint makes the
    loser's insert an ``IntegrityError``: an offer of its own rolls back
    and re-reads the winner, and a joined one cannot — the refused
    statement has failed the caller's whole transaction.

    Args:
        session: The session the row is written through.
        offered: The row to insert when the key was never offered.
        joined: Whether *session* is a caller's transaction, in which
            nothing here commits or rolls back; else the offer commits
            in a session of its own.

    Returns:
        The job's id: the existing row's when the key was already
        offered, the new row's otherwise.

    Raises:
        sqlalchemy.exc.IntegrityError: In a joined session only, when the
            insert was refused (see :func:`offer`).
    """
    def existing_id() -> uuid.UUID | None:
        """Return the id of the row already holding this key, if any."""
        return session.scalars(
            select(Job.id).where(
                Job.organisation_id == offered.organisation_id,
                Job.project_id == offered.project_id,
                Job.kind == offered.kind,
                Job.job_key == offered.job_key)
        ).first()

    # idempotent by key, within one project — the service path scopes
    # this statement by the tenant like every other
    found = existing_id()
    if found is not None:
        # a repeat offer changes nothing: the first offer's row is the job
        return found
    session.add(offered)
    if joined:
        # attempted here, so the refusal raises here; the caller owns the
        # commit and the rollback
        session.flush()
        return offered.id
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        existing = existing_id()
        assert existing is not None, (
            "the unique constraint fired for a key no row holds")
        return existing
    return offered.id


def claim(
        *,
        kind: str,
        limit: int = 1,
        holder: str | None = None,
        lease_seconds: float = LEASE_SECONDS,
        now: datetime.datetime | None = None,
) -> list[ClaimedJob]:
    """Claim up to *limit* runnable jobs of one kind, each once.

    One statement claims and returns: the inner ``SELECT`` picks the
    runnable rows and locks them (``FOR UPDATE SKIP LOCKED`` on
    PostgreSQL — a locked row is skipped, not waited on; nothing on
    SQLite, whose single writer makes the statement atomic), and the
    outer ``UPDATE`` takes the lease, increments ``attempts`` and
    returns the claimed rows. A job is runnable when its kind matches,
    it is ``pending`` and due, or its ``running`` lease has expired,
    and its attempts are not used up.

    Args:
        kind: The registered kind to claim.
        limit: The most jobs to claim in this one statement.
        holder: The claiming drainer's identity; a generated one when
            omitted.
        lease_seconds: How long the lease holds.
        now: The moment to judge runnability against; the queue's
            clock when omitted.

    Returns:
        The claimed jobs; empty when nothing is claimable.
    """
    moment = _utc(clock() if now is None else now)
    lease_holder = default_holder() if holder is None else holder
    lease_until = moment + datetime.timedelta(seconds=lease_seconds)
    runnable = (
        select(Job.id)
        .where(
            Job.kind == kind,
            Job.status.in_(("pending", "running")),
            Job.run_at <= moment,
            Job.attempts < Job.max_attempts,
        )
        .where(
            (Job.status == "pending")
            | (Job.lease_expires_at.is_not(None)
               & (Job.lease_expires_at <= moment)),
        )
        .order_by(Job.run_at, Job.created_at, Job.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    statement = (
        update(Job)
        .where(Job.id.in_(runnable))
        .values(
            status="running",
            attempts=Job.attempts + 1,
            lease_holder=lease_holder,
            lease_expires_at=lease_until,
            updated_at=moment,
        )
        .returning(
            Job.id, Job.organisation_id, Job.project_id, Job.kind,
            Job.job_key, Job.payload, Job.attempts, Job.max_attempts,
        )
    )
    with SessionLocal() as session:
        rows = session.execute(statement).all()
        session.commit()
    return [
        ClaimedJob(
            id=row[0], organisation_id=row[1], project_id=row[2],
            kind=row[3], job_key=row[4], payload=row[5],
            attempts=row[6], max_attempts=row[7],
            lease_holder=lease_holder,
        )
        for row in rows
    ]


def complete(
        job_id: uuid.UUID,
        *,
        holder: str | None = None,
        now: datetime.datetime | None = None,
) -> None:
    """Record one claimed job's success: terminal, lease released.

    Args:
        job_id: The claimed job.
        holder: The lease holder whose claim this outcome belongs to;
            when given, the write only lands on that holder's row — a
            drainer whose lease was taken over stamps nothing.
        now: The moment to stamp; the queue's clock when omitted.
    """
    moment = _utc(clock() if now is None else now)
    guards = [Job.id == job_id, Job.status == "running"]
    if holder is not None:
        guards.append(Job.lease_holder == holder)
    with SessionLocal() as session:
        landed = session.execute(
            update(Job)
            .where(*guards)
            .values(
                status="succeeded",
                lease_holder=None,
                lease_expires_at=None,
                updated_at=moment,
            )
        ).rowcount
        session.commit()
    if not landed:
        logger.info(
            "a success arrived for a lease its holder no longer owns:"
            " job=%s", job_id)


def fail(
        job_id: uuid.UUID,
        error: BaseException,
        *,
        holder: str | None = None,
        now: datetime.datetime | None = None,
) -> str:
    """Record one claimed job's failure: retry with back-off, or dead.

    The attempt was already counted by the claim. When attempts remain
    the job returns to ``pending`` with ``run_at`` pushed out by the
    back-off curve; when the budget is used up it is parked ``dead`` —
    visible, keeping its kind, key, attempts and the error's class and
    status, and never claimable again. The error's message text is
    never stored: it may carry anything a client said, a token, an
    address (invariant 8).

    Args:
        job_id: The claimed job.
        error: The exception the handler raised.
        holder: The lease holder whose claim this outcome belongs to;
            when given, the write only lands on that holder's row.
        now: The moment to stamp; the queue's clock when omitted.

    Returns:
        ``"retry"``, ``"dead"``, or ``"superseded"`` — the last when
        the row's lease was taken over and this holder's write landed
        on nothing: the successor's run owns the outcome now.
    """
    moment = _utc(clock() if now is None else now)
    error_class = type(error).__name__
    error_status = _error_status(error)
    with SessionLocal() as session:
        row = session.execute(
            select(Job.attempts, Job.max_attempts).where(Job.id == job_id)
        ).first()
        if row is None:
            logger.error(
                "an outcome arrived for a job that no longer exists:"
                " class=%s", error_class)
            return "dead"
        attempts, max_attempts = row
        guards = [Job.id == job_id, Job.status == "running"]
        if holder is not None:
            guards.append(Job.lease_holder == holder)
        if attempts < max_attempts:
            landed = session.execute(
                update(Job)
                .where(*guards)
                .values(
                    status="pending",
                    lease_holder=None,
                    lease_expires_at=None,
                    run_at=moment + datetime.timedelta(
                        seconds=backoff_seconds(attempts)),
                    last_error_class=error_class,
                    last_error_status=error_status,
                    updated_at=moment,
                )
            ).rowcount
            session.commit()
            if not landed:
                logger.info(
                    "a retry arrived for a lease its holder no longer"
                    " owns: job=%s", job_id)
                return "superseded"
            return "retry"
        landed = session.execute(
            update(Job)
            .where(*guards)
            .values(
                status="dead",
                lease_holder=None,
                lease_expires_at=None,
                last_error_class=error_class,
                last_error_status=error_status,
                updated_at=moment,
            )
        ).rowcount
        session.commit()
        if not landed:
            logger.info(
                "a dead park arrived for a lease its holder no longer"
                " owns: job=%s", job_id)
            return "superseded"
        return "dead"


def _error_status(error: BaseException) -> int | None:
    """Return an HTTP-like status the error carries, or ``None``.

    The message text is read never; only an integer attribute a
    transport error might carry (``status_code``, ``status``) is read,
    and anything that is not an integer is dropped.

    Args:
        error: The exception the handler raised.

    Returns:
        The status code, or ``None``.
    """
    for attribute in ("status_code", "status"):
        value = getattr(error, attribute, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def park_expired_leases(
        kind: str, *, now: datetime.datetime | None = None) -> int:
    """Park one kind's crashed final attempts as dead.

    A job whose final attempt was claimed and then died with its
    holder — a killed process, a hard exit — is left ``running`` with
    an expired lease and no attempts left, which no claim may take.
    This one statement parks those rows dead, recording the outcome's
    class alone, so the dead park is reachable even across a crash.

    Args:
        kind: The registered kind to sweep.
        now: The moment to judge expiry against; the queue's clock
            when omitted.

    Returns:
        How many rows were parked.
    """
    moment = _utc(clock() if now is None else now)
    with SessionLocal() as session:
        parked = session.execute(
            update(Job)
            .where(
                Job.kind == kind,
                Job.status == "running",
                Job.lease_expires_at.is_not(None),
                Job.lease_expires_at <= moment,
                Job.attempts >= Job.max_attempts,
            )
            .values(
                status="dead",
                lease_holder=None,
                lease_expires_at=None,
                last_error_class=_LEASE_EXPIRED_CLASS,
                updated_at=moment,
            )
        ).rowcount
        session.commit()
    return parked


def drain_once(
        kind: str,
        *,
        limit: int = DRAIN_PASS_LIMIT,
        holder: str | None = None,
        now: datetime.datetime | None = None,
        stop: threading.Event | None = None,
) -> DrainResult:
    """Claim and run a kind's jobs one at a time: the drainer's step.

    The one entry point tests and the drainer both call. It parks the
    kind's crashed final attempts, then claims and runs one job at a
    time — claim, handler, outcome, claim again — up to *limit*. Each
    claim reads the clock when that job's handler is about to run, so
    the lease starts with its own handler: an earlier handler's
    runtime can never start a later job's lease already expired and
    hand it to another drainer. The handler runs outside any
    transaction — the claim's transaction has committed and closed
    before the handler call — and the outcome is recorded in a
    transaction of its own, guarded by the lease's holder. It never
    sleeps: a job whose back-off has not elapsed is simply not
    claimable.

    A set *stop* event ends the pass between jobs, the drainer's
    shutdown rule: the job in flight finishes, its outcome is
    recorded, and no new claim is taken. A drain without one — the
    way tests call it — runs to its limit or the queue's end.

    A handler's exception is contained: it is logged by class and the
    job is retried or parked dead. A ``BaseException`` (a shutdown, a
    KeyboardInterrupt) is not contained: it propagates, the job keeps
    its lease, and recovery is the lease's expiry — exactly the
    semantics shutdown documents.

    Args:
        kind: The registered kind to drain.
        limit: The most jobs this pass claims, one at a time.
        holder: The drainer's identity; a generated one when omitted.
        now: The moment to judge runnability against; the queue's
            clock when omitted — a pinned *now* also pins every claim
            to that one moment.
        stop: The drainer's stop event; a set event ends the pass
            before the next claim.

    Returns:
        What this pass did.

    Raises:
        UnknownJobKind: When no handler is registered under *kind*.
    """
    spec = registry.spec(kind)
    park_expired_leases(kind, now=now)
    succeeded = retried = dead = 0
    claimed = 0
    while claimed < limit:
        # the shutdown rule: no new claim is taken after the stop
        # event is set — the job in flight finishes, and the pass ends
        if stop is not None and stop.is_set():
            break
        # one job at a time: each lease starts when its own handler is
        # about to run, so a slow handler in this pass cannot hand a
        # later job to another drainer with its lease already expired
        batch = claim(kind=kind, limit=1, holder=holder, now=now)
        if not batch:
            break
        claimed += 1
        job = batch[0]
        try:
            spec.handler(job)
        except Exception as error:
            outcome = fail(
                job.id, error, holder=job.lease_holder, now=now)
            if outcome == "dead":
                dead += 1
            elif outcome == "retry":
                retried += 1
            # "superseded": another drainer owns the outcome now, and
            # its own pass counts it
            logger.warning(
                "job handler failed: kind=%s job_key=%s class=%s"
                " status=%s outcome=%s",
                job.kind, job.job_key, type(error).__name__,
                _error_status(error), outcome)
        else:
            complete(job.id, holder=job.lease_holder, now=now)
            succeeded += 1
    return DrainResult(
        claimed=claimed, succeeded=succeeded, retried=retried,
        dead=dead)


def drain_all_registered(
        *, holder: str | None = None,
        stop: threading.Event | None = None,
) -> int:
    """Run one ``drain_once`` for every registered kind.

    The drainer's pass, factored out so the thread and the worker
    command share it. A kind whose drain raises a database error — its
    table missing, a dead connection — logs the class and does not
    stop the others: a queue that cannot drain one kind must still
    drain the rest.

    Args:
        holder: The drainer's identity; a generated one when omitted.
        stop: The drainer's stop event, handed to each kind's drain: a
            set event ends the current kind's pass and every one after
            it takes no new claim either.

    Returns:
        How many jobs were claimed across the pass.
    """
    claimed_total = 0
    for spec in registry.drain_targets():
        try:
            claimed_total += drain_once(
                spec.kind, holder=holder, stop=stop).claimed
        except DBAPIError as error:
            logger.warning(
                "drain pass failed for kind %s: %s",
                spec.kind, type(error).__name__)
    return claimed_total


def _utc(moment: datetime.datetime) -> datetime.datetime:
    """Return *moment* normalised to aware UTC.

    Args:
        moment: A datetime, aware or already UTC.

    Returns:
        The same moment in UTC.
    """
    return moment.astimezone(datetime.UTC)
