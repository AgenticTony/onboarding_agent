"""Contract tests for WO-13, the job queue (Slice S1: AC-1 and AC-2).

``test_ac_1`` proves the queue itself: a lease recorded on claim, one
statement that two drainers cannot double-claim with, an expired lease
recoverable by another drainer, a failure retried with a pinned
back-off curve up to ``max_attempts`` and then parked ``dead`` with the
error's class and status alone, and a job key that makes offering
idempotent — one key per project, never one key per world. The Postgres
companions prove the claim and the offer races under real concurrency
(threads), which SQLite's single writer cannot show, and that the
``jobs`` table fails closed for every client role.

``test_ac_2`` proves the drainer: ``drain_once(kind)`` is the one entry
point tests and the drainer both call, the handler runs outside any
transaction, each lease starts when its own handler starts, one setting
chooses between no drainer, an in-process thread started and stopped by
the application's lifespan, and the ``python -m app.worker`` foreground
process — awaited by its own announcement, never by a fixed sleep. No
test depends on thread timing: everything drives ``drain_once`` with
the queue's frozen clock.

The application imports sit inside the test functions on purpose: the
red run must show each criterion failing for its own reason, not the
suite dying at collection.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import selectors
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import conftest as the_bootstrap
import pytest

if TYPE_CHECKING:
    from app.jobs.queue import DrainResult
    from app.models import Job
from sqlalchemy import create_engine, delete, select, text

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"

#: The lease length the queue ships with, seconds. Pinned here so a
#: change to it is a decision, not an accident.
LEASE_SECONDS = 300.0
#: The back-off curve, pinned value by value: base 5 s, doubling,
#: capped at 300 s.
BACKOFF_CURVE = dict(zip(
    range(1, 9),
    (5.0, 10.0, 20.0, 40.0, 80.0, 160.0, 300.0, 300.0),
    strict=True))


# --------------------------------------------------------------------------
# The world: one organisation, one client, one project the jobs hang off
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _World:
    """Every id the queue tests seed."""

    organisation_id: uuid.UUID
    project_id: uuid.UUID


def _alembic_config(url: str) -> object:
    """Return an Alembic configuration pinned to one database URL."""
    from alembic.config import Config

    config = Config(str(BACKEND / "alembic.ini"))
    config.attributes["sqlalchemy_url"] = url
    return config


def _migrate(url: str) -> None:
    """Prepare the schema at *url*: migrations on Postgres, DDL on SQLite."""
    from alembic import command
    from app.core import database
    from app.models import Base

    database.configure_database(url)
    if the_bootstrap.IS_POSTGRES:
        command.upgrade(_alembic_config(url), "head")
    else:
        Base.metadata.create_all(database.get_engine())


def _seed_world() -> _World:
    """Seed one organisation, client and project through the service path."""
    from app.core import database
    from app.models import Client, Organisation, Project

    organisation_id = uuid.uuid4()
    project_id = uuid.uuid4()
    with database.SessionLocal() as session:
        session.add(Organisation(
            id=organisation_id, name="Queue Co",
            slug=f"queue-{uuid.uuid4().hex}"))
        session.flush()
        session.add(Client(
            id=uuid.uuid4(), organisation_id=organisation_id,
            name="Queue client"))
        session.flush()
        session.add(Project(
            id=project_id, organisation_id=organisation_id,
            client_id=session.scalars(select(
                Client.id).where(
                Client.organisation_id == organisation_id)).one(),
            title="Queue project"))
        session.commit()
    return _World(
        organisation_id=organisation_id, project_id=project_id)


def _purge_world(world: _World, *, prove_empty: bool = True) -> None:
    """Delete everything the world seeded, and prove nothing remains.

    Args:
        world: The world to remove.
        prove_empty: Assert the whole jobs table is empty afterwards —
            the proof for a test that is the table's only owner. A test
            running a second world beside this one passes ``False`` and
            proves the emptiness with the last world's purge instead.
    """
    from app.core import database
    from app.models import Client, Organisation, Project

    jobs = _maybe_model("Job")
    with database.SessionLocal() as session:
        if jobs is not None:
            session.execute(delete(jobs).where(
                jobs.organisation_id == world.organisation_id))
        session.execute(delete(Project).where(
            Project.organisation_id == world.organisation_id))
        session.execute(delete(Client).where(
            Client.organisation_id == world.organisation_id))
        session.execute(delete(Organisation).where(
            Organisation.id == world.organisation_id))
        session.commit()
        if jobs is not None and prove_empty:
            remaining = session.execute(select(
                text("count(*)")).select_from(jobs)).scalar_one()
            assert remaining == 0, "job rows survived the cleanup"


def _maybe_model(name: str) -> object | None:
    """Return one model class that may not exist yet, or ``None``."""
    try:
        module = __import__("app.models", fromlist=[name])
    except ImportError:
        return None
    return getattr(module, name, None)


@contextlib.contextmanager
def _database_world(tmp_path: Path) -> Iterator[_World]:
    """Prepare the database, seed the world, and leave nothing behind."""
    from app.core import database

    url = (
        the_bootstrap.TEST_DATABASE_URL
        if the_bootstrap.IS_POSTGRES
        else f"sqlite:///{tmp_path / 'wo13_world.db'}"
    )
    _migrate(url)
    world = _seed_world()
    try:
        yield world
    finally:
        _purge_world(world)
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)


@contextlib.contextmanager
def _registered_kind(
        name: str, handler: Callable[[object], None], *, max_attempts: int = 2,
) -> Iterator[str]:
    """Register one test kind, and leave the registry as it was."""
    from app.jobs import registry

    registry.register(name, handler, max_attempts=max_attempts)
    try:
        yield name
    finally:
        registry.unregister(name)


def _row_by_id(job_id: uuid.UUID) -> Job:
    """Return the raw job row, freshly read, with every column loaded."""
    from app.core import database
    from app.models import Job as JobModel

    with database.SessionLocal() as session:
        row = session.get(JobModel, job_id)
        assert row is not None, f"job {job_id} vanished"
        session.expunge(row)
    return row


def _frozen(moment: datetime.datetime) -> datetime.datetime:
    """Return *moment* made canonical: aware, UTC, microsecond-free."""
    assert moment.tzinfo is not None
    return moment.astimezone(datetime.UTC).replace(microsecond=0)


# --------------------------------------------------------------------------
# AC-1: the queue with leases, retries and idempotent keys
# --------------------------------------------------------------------------


def test_ac_1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-1: leases, retries, the dead park, and idempotent job keys.

    Every time-driven rule is proven against the queue's own clock,
    frozen here: the lease stamps, the back-off gate, the expired-lease
    recovery and the dead park. The one statement claims and returns on
    both dialects; the concurrency proof is the Postgres companion.
    """
    from app.jobs import queue
    from app.jobs.registry import UnknownJobKind

    # the pure parts first: the back-off curve, pinned value by value
    for attempt, seconds in BACKOFF_CURVE.items():
        assert queue.backoff_seconds(attempt) == seconds, (
            f"backoff({attempt}) must be {seconds}s"
        )
    with pytest.raises(ValueError):
        queue.backoff_seconds(0)

    # the clock is the queue's only source of time: freezing it freezes
    # everything that stamps
    frozen = _frozen(datetime.datetime(2026, 12, 15, 12, 0, 0,
                                       tzinfo=datetime.UTC))
    monkeypatch.setattr(queue, "clock", lambda: frozen)

    def _noop(job: object) -> None:
        """A handler that does nothing: S1 has no production handler."""

    with _database_world(tmp_path) as world, _registered_kind(
            "test.wo13.noop", _noop, max_attempts=2) as kind:
        # an unknown kind is refused when the job is offered, never at
        # claim time
        with pytest.raises(UnknownJobKind):
            queue.offer(
                kind="test.wo13.never-registered", job_key="k",
                organisation_id=world.organisation_id,
                project_id=world.project_id)

        # a job key makes offering idempotent: two offers, one row
        first = queue.offer(
            kind=kind, job_key="turn-1",
            organisation_id=world.organisation_id,
            project_id=world.project_id)
        second = queue.offer(
            kind=kind, job_key="turn-1",
            organisation_id=world.organisation_id,
            project_id=world.project_id)
        assert first == second, "two offers of one key returned two ids"
        assert first is not None

        # the frozen clock stamped the row the offer wrote
        row = _row_by_id(first)
        assert row.status == "pending"
        assert row.attempts == 0
        assert row.max_attempts == 2
        assert row.run_at == frozen
        assert row.created_at == frozen
        assert row.lease_holder is None
        assert row.lease_expires_at is None

        # the claim: one statement, and the lease is recorded on it
        claimed = queue.claim(kind=kind, holder="drainer-a")
        assert len(claimed) == 1
        job = claimed[0]
        assert job.id == first
        assert job.kind == kind
        assert job.job_key == "turn-1"
        assert job.organisation_id == world.organisation_id
        assert job.project_id == world.project_id
        assert job.attempts == 1
        assert job.max_attempts == 2
        row = _row_by_id(first)
        assert row.status == "running"
        assert row.lease_holder == "drainer-a"
        assert row.lease_expires_at == frozen + datetime.timedelta(
            seconds=queue.LEASE_SECONDS)

        # a live lease is nobody else's to take — not even the same
        # holder's second claim
        assert queue.claim(kind=kind, holder="drainer-a") == []
        assert queue.claim(kind=kind, holder="drainer-b") == []

        # an expired lease is recoverable by another drainer
        later = frozen + datetime.timedelta(
            seconds=queue.LEASE_SECONDS + 1)
        monkeypatch.setattr(queue, "clock", lambda: later)
        reclaimed = queue.claim(kind=kind, holder="drainer-b")
        assert len(reclaimed) == 1
        assert reclaimed[0].id == first
        assert reclaimed[0].attempts == 2
        row = _row_by_id(first)
        assert row.lease_holder == "drainer-b"

        # an outcome lands only on the lease's holder: A's late
        # completion and A's late failure cannot stamp the run B took
        # over, and B's own completion still lands
        monkeypatch.setattr(queue, "clock", lambda: frozen)
        takeover = queue.offer(
            kind=kind, job_key="turn-1b",
            organisation_id=world.organisation_id,
            project_id=world.project_id)
        claimed = queue.claim(kind=kind, holder="drainer-a")
        assert [job.id for job in claimed] == [takeover]
        monkeypatch.setattr(queue, "clock", lambda: later)
        takeover_b = queue.claim(kind=kind, holder="drainer-b")
        assert [job.id for job in takeover_b] == [takeover]
        queue.complete(takeover, holder="drainer-a", now=later)
        row = _row_by_id(takeover)
        assert row.status == "running", "a superseded holder stamped a success"
        assert row.lease_holder == "drainer-b"
        assert queue.fail(
            takeover, RuntimeError("late: boom"),
            holder="drainer-a", now=later) == "superseded"
        row = _row_by_id(takeover)
        assert row.status == "running", "a superseded holder stamped a retry"
        assert row.lease_holder == "drainer-b"
        queue.complete(takeover, holder="drainer-b", now=later)
        row = _row_by_id(takeover)
        assert row.status == "succeeded"

        # a failure is retried with back-off: the row goes back to
        # pending, runnable only after the curve's delay, carrying the
        # error's class and status and nothing else. The job that
        # recovered from the expired lease has spent attempt 2 of 2,
        # so the retry path runs on a fresh key
        monkeypatch.setattr(queue, "clock", lambda: frozen)
        retry_id = queue.offer(
            kind=kind, job_key="turn-2",
            organisation_id=world.organisation_id,
            project_id=world.project_id)
        claimed = queue.claim(kind=kind, holder="drainer-a")
        assert [job.id for job in claimed] == [retry_id]
        outcome = queue.fail(retry_id, RuntimeError("secrecy: boom"))
        assert outcome == "retry"
        row = _row_by_id(retry_id)
        assert row.status == "pending"
        assert row.attempts == 1
        assert row.run_at == frozen + datetime.timedelta(
            seconds=queue.backoff_seconds(1))
        assert row.lease_holder is None
        assert row.lease_expires_at is None
        assert row.last_error_class == "RuntimeError"
        assert row.last_error_status is None
        # no message text, anywhere on the row: not the class, not the
        # status, not any other column
        for column, value in vars(row).items():
            if column.startswith("_"):
                continue
            assert "secrecy" not in str(value), (
                f"column {column} carries the error's message text"
            )

        # the back-off gates the retry: too early, nothing is claimable
        assert queue.claim(kind=kind, holder="drainer-a") == []
        after_delay = frozen + datetime.timedelta(
            seconds=queue.backoff_seconds(1) + 1)
        monkeypatch.setattr(queue, "clock", lambda: after_delay)
        again = queue.claim(kind=kind, holder="drainer-a")
        assert [job.id for job in again] == [retry_id]
        assert again[0].attempts == 2

        # the attempts are used up: the failure parks the job dead
        outcome = queue.fail(retry_id, RuntimeError("final: boom"))
        assert outcome == "dead"
        row = _row_by_id(retry_id)
        assert row.status == "dead"
        assert row.attempts == 2
        assert row.max_attempts == 2
        assert row.last_error_class == "RuntimeError"
        assert row.kind == kind
        assert row.job_key == "turn-2"

        # a dead job is visible and harmless: no drainer picks it up
        assert queue.claim(kind=kind, holder="drainer-a") == []
        assert queue.claim(kind=kind, holder="drainer-b") == []

        # and the dead park holds no lease to expire back from
        assert row.lease_holder is None
        assert row.lease_expires_at is None

        # the lease-recovery job, whose attempt budget its second
        # claim spent, parks dead on its next failure too
        monkeypatch.setattr(queue, "clock", lambda: frozen)
        outcome = queue.fail(first, RuntimeError("secrecy: boom"))
        assert outcome == "dead"
        row = _row_by_id(first)
        assert row.status == "dead"
        assert row.last_error_class == "RuntimeError"

        # a crashed final attempt is swept by the drain itself: the
        # claim's holder dies with the job still running at its last
        # attempt — no claim may take it (its budget is spent) and
        # only the sweep parks it
        def _crash_handler(job: object) -> None:
            """A handler that never gets to run: its holder died."""

        with _registered_kind(
                "test.wo13.crash", _crash_handler,
                max_attempts=1) as crash_kind:
            crashed = queue.offer(
                kind=crash_kind, job_key="crash-1",
                organisation_id=world.organisation_id,
                project_id=world.project_id)
            claimed = queue.claim(kind=crash_kind, holder="drainer-x")
            assert [job.id for job in claimed] == [crashed]
            beyond = frozen + datetime.timedelta(
                seconds=queue.LEASE_SECONDS + 1)
            monkeypatch.setattr(queue, "clock", lambda: beyond)
            assert queue.claim(kind=crash_kind, holder="drainer-y") == []
            parked = queue.park_expired_leases(crash_kind)
            assert parked == 1
            row = _row_by_id(crashed)
            assert row.status == "dead"
            assert row.attempts == 1
            assert row.last_error_class == "LeaseExpired"

        # a fresh key still runs: the dead park of one job parks only it
        monkeypatch.setattr(queue, "clock", lambda: frozen)
        other = queue.offer(
            kind=kind, job_key="turn-3",
            organisation_id=world.organisation_id,
            project_id=world.project_id)
        claimed = queue.claim(kind=kind, holder="drainer-a")
        assert [job.id for job in claimed] == [other]

        # claim stays inside its kind: another kind's job is untouched
        def _other_kind(job: object) -> None:
            """A second registered kind's handler."""

        with _registered_kind(
                "test.wo13.other", _other_kind, max_attempts=1) as other_kind:
            queue.offer(
                kind=other_kind, job_key="turn-4",
                organisation_id=world.organisation_id,
                project_id=world.project_id)
            mine = queue.claim(kind=kind, holder="drainer-a")
            theirs = queue.claim(kind=other_kind, holder="drainer-a")
            assert [job.job_key for job in mine] == []
            assert [job.job_key for job in theirs] == ["turn-4"]


def test_ac_1_job_key_scopes_to_the_project(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-1's key scope: one key per project, not one key per world.

    A job key is one project's idempotency key: the same key offered
    for two organisations — or for two projects of one organisation —
    makes distinct jobs, each carrying its own organisation, project
    and payload, while the same key offered twice for one project
    still makes one job. The table is tenant data and the offer's
    lookup is a service-path statement, so it scopes by the tenant
    like every other (invariant 1).
    """
    from app.core import database
    from app.jobs import queue
    from app.models import Client, Job, Project

    frozen = _frozen(datetime.datetime(2026, 12, 15, 12, 0, 0,
                                       tzinfo=datetime.UTC))
    monkeypatch.setattr(queue, "clock", lambda: frozen)

    def _noop(job: object) -> None:
        """A handler that does nothing: S1 has no production handler."""

    with _database_world(tmp_path) as org_a:
        org_b = _seed_world()
        try:
            # a second project of organisation A: the same organisation,
            # a different project
            with database.SessionLocal() as session:
                client_id = session.scalars(select(Client.id).where(
                    Client.organisation_id
                    == org_a.organisation_id)).one()
                project_a2 = uuid.uuid4()
                session.add(Project(
                    id=project_a2, organisation_id=org_a.organisation_id,
                    client_id=client_id, title="A second project"))
                session.commit()

            with _registered_kind(
                    "test.wo13.scope", _noop, max_attempts=2) as kind:
                a1 = queue.offer(
                    kind=kind, job_key="turn-1",
                    organisation_id=org_a.organisation_id,
                    project_id=org_a.project_id,
                    payload={"who": "org A, project 1"})
                b1 = queue.offer(
                    kind=kind, job_key="turn-1",
                    organisation_id=org_b.organisation_id,
                    project_id=org_b.project_id,
                    payload={"who": "org B"})
                a2 = queue.offer(
                    kind=kind, job_key="turn-1",
                    organisation_id=org_a.organisation_id,
                    project_id=project_a2,
                    payload={"who": "org A, project 2"})

                # three offers of one key for three projects: three ids
                assert len({a1, b1, a2}) == 3, (
                    "one key made one job for three different projects"
                )
                with database.SessionLocal() as session:
                    rows = {
                        row.id: row
                        for row in session.scalars(select(Job)).all()
                    }
                assert len(rows) == 3, (
                    f"three projects' keys made {len(rows)} job row(s)"
                )
                # every job carries its own tenant and its own payload:
                # organisation B was not handed organisation A's job
                assert rows[b1].organisation_id == org_b.organisation_id
                assert rows[b1].project_id == org_b.project_id
                assert rows[b1].payload == {"who": "org B"}
                assert rows[a2].organisation_id == org_a.organisation_id
                assert rows[a2].project_id == project_a2
                assert rows[a2].payload == {"who": "org A, project 2"}
                assert rows[a1].payload == {"who": "org A, project 1"}

                # the same key twice for one project is still one job,
                # and the repeat offer changes nothing about it
                repeat = queue.offer(
                    kind=kind, job_key="turn-1",
                    organisation_id=org_a.organisation_id,
                    project_id=org_a.project_id,
                    payload={"who": "a late repeat"})
                assert repeat == a1, (
                    "two offers of one key for one project returned two"
                    " ids"
                )
                assert _row_by_id(a1).payload == {
                    "who": "org A, project 1"}
        finally:
            # B's purge proves nothing about the table while A's jobs
            # still stand; the outer world's purge proves it instead
            _purge_world(org_b, prove_empty=False)


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the claim race needs concurrent writers, which Postgres"
           " proves and SQLite's single writer cannot",
)
def test_ac_1_claim_race_postgres(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-1's race: twenty threads against one job, exactly one claim.

    ``FOR UPDATE SKIP LOCKED`` on the claim's inner select is what keeps
    two drainers from holding one job: nineteen threads come back empty
    and one holds it, with no error and no double increment.
    """
    from app.jobs import queue

    def _noop(job: object) -> None:
        """A handler that does nothing."""

    with _database_world(tmp_path) as world, _registered_kind(
            "test.wo13.race", _noop, max_attempts=5) as kind:
        job_id = queue.offer(
            kind=kind, job_key="race-1",
            organisation_id=world.organisation_id,
            project_id=world.project_id)
        barrier = threading.Barrier(20)
        claims: list[list[Any]] = []
        failures: list[BaseException] = []

        def _attempt() -> None:
            """One claim, released with the others."""
            try:
                barrier.wait(timeout=60)
                claims.append(queue.claim(kind=kind, holder="racer"))
            except BaseException as error:
                failures.append(error)

        threads = [threading.Thread(target=_attempt) for _ in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=120)
        assert not failures, failures
        assert not any(thread.is_alive() for thread in threads)

        winners = [batch for batch in claims if batch]
        assert len(winners) == 1, (
            f"exactly one thread must claim, {len(winners)} did"
        )
        assert winners[0][0].id == job_id
        assert winners[0][0].attempts == 1

        row = _row_by_id(job_id)
        assert row.attempts == 1, "the one job was claimed more than once"


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the offer race needs concurrent writers, which Postgres"
           " proves and SQLite's single writer cannot",
)
def test_ac_1_offer_race_postgres(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-1's offer race: twenty concurrent offers of one key, one row.

    The offer is a read, an insert, and — on the one race two offers
    of one key can run — a re-read after the unique constraint refuses
    the loser. Twenty threads offering the same key for one project at
    one barrier must all return the same id and leave exactly one row
    carrying that project's payload: the constraint itself is what the
    race proves, and no sequential test can.
    """
    from app.core import database
    from app.jobs import queue
    from app.models import Job

    frozen = _frozen(datetime.datetime(2026, 12, 15, 12, 0, 0,
                                       tzinfo=datetime.UTC))
    monkeypatch.setattr(queue, "clock", lambda: frozen)

    def _noop(job: object) -> None:
        """A handler that does nothing."""

    with _database_world(tmp_path) as world, _registered_kind(
            "test.wo13.offer-race", _noop, max_attempts=2) as kind:
        barrier = threading.Barrier(20)
        offered: list[uuid.UUID] = []
        failures: list[BaseException] = []

        def _attempt() -> None:
            """One offer, released with the others."""
            try:
                barrier.wait(timeout=60)
                offered.append(queue.offer(
                    kind=kind, job_key="offer-race-1",
                    organisation_id=world.organisation_id,
                    project_id=world.project_id,
                    payload={"turn": 1}))
            except BaseException as error:
                failures.append(error)

        threads = [threading.Thread(target=_attempt) for _ in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=120)
        assert not failures, failures
        assert not any(thread.is_alive() for thread in threads)

        assert len(offered) == 20
        assert len(set(offered)) == 1, (
            "two offers of one key returned two ids"
        )
        with database.SessionLocal() as session:
            rows = session.scalars(select(Job)).all()
        assert len(rows) == 1, (
            f"twenty offers of one key made {len(rows)} rows"
        )
        assert rows[0].id == offered[0]
        assert rows[0].organisation_id == world.organisation_id
        assert rows[0].project_id == world.project_id
        assert rows[0].payload == {"turn": 1}


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="two concurrent drainers need concurrent writers, which"
           " Postgres proves and SQLite's single writer cannot",
)
def test_ac_1_two_drainers_postgres(tmp_path: Path) -> None:
    """AC-1's drainer race: two drainers, a hundred jobs, each run once.

    Two threads each loop ``drain_once`` until it claims nothing; every
    job ends ``succeeded`` with exactly one attempt, and the recording
    handler saw every job exactly once.
    """
    from app.jobs import queue

    seen: list[uuid.UUID] = []
    seen_lock = threading.Lock()

    def _recorder(job: object) -> None:
        """Record one claimed job, thread-safely."""
        with seen_lock:
            seen.append(job.id)

    with _database_world(tmp_path) as world, _registered_kind(
            "test.wo13.duo", _recorder, max_attempts=3) as kind:
        for index in range(100):
            queue.offer(
                kind=kind, job_key=f"duo-{index}",
                organisation_id=world.organisation_id,
                project_id=world.project_id)
        stop = threading.Event()
        failures: list[BaseException] = []

        def _drain(holder: str) -> None:
            """Drain until nothing is claimable."""
            try:
                while not stop.is_set():
                    result = queue.drain_once(kind, holder=holder)
                    if result.claimed == 0:
                        return
            except BaseException as error:
                failures.append(error)

        threads = [
            threading.Thread(target=_drain, args=(f"duo-{index}",))
            for index in range(2)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=180)
        try:
            assert not failures, [type(f).__name__ for f in failures]
            assert not any(thread.is_alive() for thread in threads)
            assert len(seen) == 100, (
                f"the handler ran {len(seen)} times, not 100"
            )
            assert len(set(seen)) == 100, "a job was run more than once"

            from app.core import database
            from app.models import Job

            with database.SessionLocal() as session:
                rows = session.execute(select(Job)).scalars().all()
            assert len(rows) == 100
            assert {row.status for row in rows} == {"succeeded"}
            assert {row.attempts for row in rows} == {1}
        finally:
            stop.set()


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the row-level-security proof needs the Postgres leg",
)
def test_ac_1_policy_postgres(tmp_path: Path) -> None:
    """AC-1's policy: the jobs table fails closed for every client role.

    The policy matrix gives no client role any read on ``jobs``: the
    table is enabled and forced under row-level security and holds no
    privilege at all for ``anon`` or ``authenticated`` — the service
    path alone, which runs as the ``BYPASSRLS`` login role, may touch
    it. The registry declares the table, so every table in the metadata
    keeps its fail-closed owner.
    """
    from app.core import rls

    with _database_world(tmp_path):
        assert "jobs" in rls.declared_tables(), (
            "no registered policy module declares the jobs table"
        )
        assert rls.fail_closed_statements("jobs") == (
            'REVOKE ALL ON TABLE public."jobs"'
            " FROM anon, authenticated, PUBLIC",
            'ALTER TABLE public."jobs" ENABLE ROW LEVEL SECURITY',
            'ALTER TABLE public."jobs" FORCE ROW LEVEL SECURITY',
        )
        url = the_bootstrap.TEST_DATABASE_URL
        engine = create_engine(url)
        try:
            with engine.connect() as connection:
                secured, forced = connection.execute(text(
                    "SELECT c.relrowsecurity, c.relforcerowsecurity"
                    " FROM pg_class c"
                    " JOIN pg_namespace n ON n.oid = c.relnamespace"
                    " WHERE n.nspname = 'public' AND c.relname = 'jobs'"
                )).one()
                assert (secured, forced) == (True, True), (
                    "the jobs table is not enabled and forced under"
                    " row-level security"
                )
                for role in ("anon", "authenticated"):
                    for privilege in (
                        "SELECT", "INSERT", "UPDATE", "DELETE",
                        "TRUNCATE", "REFERENCES", "TRIGGER", "MAINTAIN",
                    ):
                        holds = connection.execute(text(
                            "SELECT has_table_privilege("
                            ":role, :table, :privilege)"),
                            {"role": role, "table": "public.jobs",
                             "privilege": privilege}).scalar_one()
                        assert holds is False, (
                            f"{role} holds {privilege} on jobs"
                        )
        finally:
            engine.dispose()


# --------------------------------------------------------------------------
# AC-2: drain_once and the three ways to run the drainer
# --------------------------------------------------------------------------


def _await_output_line(
        process: subprocess.Popen[str], needle: str, *,
        deadline_seconds: float,
) -> tuple[bool, list[str]]:
    """Read a process's piped output until *needle* appears.

    Bounded by the deadline, not by hope: a slowed child is waited
    for, and a child that dies is noticed by its end of file. The
    worker's log lines are written whole — one flush per record, well
    under a pipe's atomic write size — so a woken read always has a
    full line waiting.

    Args:
        process: The running process, its stdout piped and merged with
            its stderr.
        needle: The text that marks the awaited line.
        deadline_seconds: How long to wait in total.

    Returns:
        Whether the line appeared, and every line read so far — the
        evidence for the failure message when it did not.
    """
    assert process.stdout is not None, "the process pipes no output"
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    output: list[str] = []
    deadline = time.monotonic() + deadline_seconds
    try:
        while time.monotonic() < deadline:
            events = selector.select(
                timeout=max(0.0, deadline - time.monotonic()))
            if not events:
                return False, output
            line = process.stdout.readline()
            if not line:
                return False, output
            output.append(line)
            if needle in line:
                return True, output
    finally:
        selector.close()
    return False, output


def test_ac_2(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        log_capture: object) -> None:
    """AC-2: ``drain_once`` drives everything; one setting picks the mode.

    ``drain_once`` claims what it can, runs each handler outside any
    open transaction (the handler's own session sees the claim
    committed), and records the outcome. The default starts no drainer;
    ``PORTAL_JOBS_DRAINER=thread`` starts one thread the application's
    lifespan stops at shutdown; ``python -m app.worker`` runs the same
    drainer in the foreground as its own process. No test waits on a
    thread's timing.
    """
    from fastapi.testclient import TestClient

    from app.core.config import Settings
    from app.jobs import drainer as drainer_module
    from app.jobs import queue
    from app.jobs.registry import UnknownJobKind
    from app.main import create_app

    frozen = _frozen(datetime.datetime(2026, 12, 15, 13, 0, 0,
                                       tzinfo=datetime.UTC))
    monkeypatch.setattr(queue, "clock", lambda: frozen)

    # the setting: two honest values (a blank one is the default),
    # refused otherwise
    assert Settings(_env_file=None, env="test").jobs_drainer == "off"
    assert Settings(
        _env_file=None, env="test", jobs_drainer="").jobs_drainer == "off"
    assert Settings(
        _env_file=None, env="test", jobs_drainer="thread"
    ).jobs_drainer == "thread"
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Settings(_env_file=None, env="test", jobs_drainer="sometimes")

    # drain_once refuses an unregistered kind as loudly as offer does
    with pytest.raises(UnknownJobKind):
        queue.drain_once("test.wo13.never-registered")

    ran: list[dict[str, Any]] = []
    ran_lock = threading.Lock()

    def _recording(job: object) -> None:
        """Record the claimed job, proving the claim is already committed.

        The handler opens its own service session and reads the job
        back: it must already read ``running`` with its lease recorded,
        which is only possible once the claim's transaction has
        committed — the handler runs outside any open transaction.
        """
        from app.core import database
        from app.models import Job as JobModel

        with database.SessionLocal() as session:
            fresh = session.get(JobModel, job.id)
            assert fresh is not None
            assert fresh.status == "running", (
                "the handler saw an uncommitted claim"
            )
            assert fresh.lease_holder == job_holder
            session.rollback()
        with ran_lock:
            ran.append({
                "id": job.id, "kind": job.kind, "job_key": job.job_key,
                "attempts": job.attempts,
                "payload": dict(job.payload or {}),
            })

    job_holder = "drainer-test"

    def _failing(job: object) -> None:
        """Fail with a message carrying a canary, to prove it is dropped."""
        raise RuntimeError("canary-token-do-not-store")

    with _database_world(tmp_path) as world:
        # nothing to drain: no handler runs, and drain_once returns
        # without sleeping on the clock
        with _registered_kind(
                "test.wo13.record", _recording, max_attempts=3) as kind:
            started = time.monotonic()
            result = queue.drain_once(kind, holder=job_holder)
            assert result.claimed == 0
            assert result.succeeded == 0
            assert result.retried == 0
            assert result.dead == 0
            assert not ran, "a handler ran with no job claimed"
            assert time.monotonic() - started < 2.0, (
                "drain_once slept on an empty queue"
            )

            # a payload travels with the job to the handler
            job_id = queue.offer(
                kind=kind, job_key="ac2-1",
                organisation_id=world.organisation_id,
                project_id=world.project_id,
                payload={"turn": 7, "session": "s-1"})
            result = queue.drain_once(kind, holder=job_holder)
            assert result.claimed == 1
            assert result.succeeded == 1
            assert result.retried == 0
            assert result.dead == 0
            assert len(ran) == 1
            assert ran[0]["id"] == job_id
            assert ran[0]["kind"] == kind
            assert ran[0]["job_key"] == "ac2-1"
            assert ran[0]["attempts"] == 1
            assert ran[0]["payload"] == {"turn": 7, "session": "s-1"}

            # the outcome is recorded: succeeded, lease released
            row = _row_by_id(job_id)
            assert row.status == "succeeded"
            assert row.lease_holder is None
            assert row.lease_expires_at is None

            # a succeeded job is never claimable again
            assert queue.claim(kind=kind, holder=job_holder) == []

        # a failing handler: retried with back-off, then dead, and the
        # canary never reaches the row or a log line
        with _registered_kind(
                "test.wo13.fail", _failing, max_attempts=2) as fail_kind:
            failing_id = queue.offer(
                kind=fail_kind, job_key="ac2-fail",
                organisation_id=world.organisation_id,
                project_id=world.project_id)
            result = queue.drain_once(fail_kind, holder=job_holder)
            assert (result.claimed, result.succeeded, result.retried,
                    result.dead) == (1, 0, 1, 0)
            row = _row_by_id(failing_id)
            assert row.status == "pending"
            assert row.run_at == frozen + datetime.timedelta(
                seconds=queue.backoff_seconds(1))

            # past the delay, the second attempt parks it dead
            monkeypatch.setattr(queue, "clock", lambda: frozen + datetime.timedelta(
                seconds=queue.backoff_seconds(1) + 1))
            result = queue.drain_once(fail_kind, holder=job_holder)
            assert (result.claimed, result.succeeded, result.retried,
                    result.dead) == (1, 0, 0, 1)
            row = _row_by_id(failing_id)
            assert row.status == "dead"
            assert row.last_error_class == "RuntimeError"
            monkeypatch.setattr(queue, "clock", lambda: frozen)
            for column, value in vars(row).items():
                if column.startswith("_"):
                    continue
                assert "canary" not in str(value), (
                    f"column {column} carries the error's message text"
                )
            assert not any(
                "canary" in line for line in log_capture.lines), (
                "the error's message text reached a log line"
            )
            # dead is terminal for the drainer too
            assert queue.drain_once(
                fail_kind, holder=job_holder).claimed == 0

    # the application: the default starts no drainer at all
    import os as _os

    saved = _os.environ.get("PORTAL_JOBS_DRAINER")
    _os.environ["PORTAL_JOBS_DRAINER"] = ""
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        application = create_app()
        with TestClient(application) as client:
            assert getattr(
                application.state, "jobs_drainer", None) is None, (
                "the default setting started a drainer"
            )
            assert client.get("/health").status_code == 200

        # PORTAL_JOBS_DRAINER=thread: the lifespan starts one drainer
        # thread and stops it at shutdown — the join, not the clock
        _os.environ["PORTAL_JOBS_DRAINER"] = "thread"
        get_settings.cache_clear()
        threaded = create_app()
        with TestClient(threaded) as client:
            running = getattr(threaded.state, "jobs_drainer", None)
            assert running is not None, "the thread setting started nothing"
            assert running.alive, "the drainer thread is not running"
            assert client.get("/health").status_code == 200
        assert not running.alive, (
            "the drainer thread survived the application's shutdown"
        )
        assert running.stop_event.is_set()
    finally:
        if saved is None:
            _os.environ.pop("PORTAL_JOBS_DRAINER", None)
        else:
            _os.environ["PORTAL_JOBS_DRAINER"] = saved
        get_settings.cache_clear()

    # the drainer loop itself: run_once drains every registered kind,
    # the loop stops on its event, and no timing is asserted
    drains: list[str] = []

    def _fake_drain(kind: str, **kwargs: object) -> DrainResult:
        """Record the kind the queue's pass was asked to drain."""
        drains.append(kind)
        return queue.DrainResult(claimed=0, retried=0, dead=0, succeeded=0)

    monkeypatch.setattr(queue, "drain_once", _fake_drain)
    from app.jobs.registry import register, unregister

    register("test.wo13.loop", _recording, max_attempts=1)
    try:
        loop = drainer_module.Drainer(poll_seconds=0.01)
        stop = threading.Event()
        thread = threading.Thread(
            target=loop.run, args=(stop,), daemon=True)
        thread.start()
        for _ in range(200):
            if "test.wo13.loop" in drains:
                break
            time.sleep(0.01)
        stop.set()
        thread.join(timeout=5)
        assert not thread.is_alive(), "the drainer loop ignored its stop"
        assert "test.wo13.loop" in drains
    finally:
        unregister("test.wo13.loop")

    # python -m app.worker: the module exists, wires the signals, and
    # the process runs in the foreground until it is told to stop
    worker_source = (BACKEND / "app" / "worker.py").read_text(
        encoding="utf-8")
    assert "signal.SIGINT" in worker_source and "signal.SIGTERM" in (
        worker_source), "the worker wires no signal handlers"
    assert "Drainer" in worker_source

    # a database URL whose port refuses connections. This subprocess
    # registers no kind, so the dead database is never dialled: each
    # pass claims nothing and the loop keeps polling — the worker stays
    # in the foreground through the outage and exits cleanly on
    # SIGTERM, the foreground drainer's job
    env = {
        **_os.environ,
        "PORTAL_ENV": "test",
        "PORTAL_DATABASE_URL": (
            "postgresql://postgres@127.0.0.1:1/nowhere_test"),
        "PYTHONPATH": str(BACKEND),
    }
    env.pop("PORTAL_TEST_DATABASE_URL", None)
    process = subprocess.Popen(
        [sys.executable, "-m", "app.worker"],
        cwd=str(BACKEND), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        # the worker announces itself only after its signal handlers
        # are installed, so waiting for that line closes the race a
        # fixed sleep ran: a slowed child — tracemalloc, a busy CI
        # runner — is waited for, not killed mid-start-up
        announced, output = _await_output_line(
            process, "drainer starting in the foreground",
            deadline_seconds=60.0)
        assert announced, (
            f"the worker never announced its drainer: {output!r}"
        )
        assert process.poll() is None, (
            "the worker exited instead of staying in the foreground"
        )
        process.send_signal(signal.SIGTERM)
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            raise AssertionError(
                "the worker ignored SIGTERM"
            ) from None
        assert process.returncode == 0, process.returncode
    finally:
        if process.poll() is None:
            process.kill()
        # communicate drains what is left and closes the pipe: an
        # unclosed subprocess pipe is a ResourceWarning, and warnings
        # fail this suite
        process.communicate()


def test_ac_2_each_lease_starts_with_its_handler(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-2's lease clock: every lease starts with its own handler.

    ``drain_once`` claims one job at a time — claim, run, record — so
    an earlier handler's runtime never starts a later job's lease
    already expired and hands it to a second drainer while the first
    is still running it. Three jobs, a handler that advances the
    frozen clock by 200 s and asks whether a second drainer can take
    work: every lease must be live when its handler starts, the second
    drainer must never get a job the first is running, and all three
    jobs must end succeeded by the holder that ran them.
    """
    from app.core import database
    from app.jobs import queue
    from app.models import Job as JobModel

    moment = {"at": _frozen(datetime.datetime(
        2026, 12, 15, 14, 0, 0, tzinfo=datetime.UTC))}
    monkeypatch.setattr(queue, "clock", lambda: moment["at"])
    seen: list[tuple[str, bool, bool]] = []

    def _slow(job: object) -> None:
        """Run 200 queue-seconds; report the lease and drainer B's reach."""
        row = _row_by_id(job.id)
        lease_live = row.lease_expires_at > moment["at"]
        taken_by_b = [other.id for other in queue.claim(
            kind=job.kind, holder="drainer-b")]
        seen.append((job.job_key, lease_live, job.id in taken_by_b))
        moment["at"] = moment["at"] + datetime.timedelta(seconds=200)

    with _database_world(tmp_path) as world, _registered_kind(
            "test.wo13.slow", _slow, max_attempts=3) as kind:
        for index in (1, 2, 3):
            queue.offer(
                kind=kind, job_key=f"slow-{index}",
                organisation_id=world.organisation_id,
                project_id=world.project_id)
        result = queue.drain_once(kind, holder="drainer-a", limit=3)

        with database.SessionLocal() as session:
            rows = {
                row.job_key: (row.status, row.attempts, row.lease_holder)
                for row in session.scalars(select(JobModel)).all()
            }

    assert result.claimed == 3
    assert result.succeeded == 3, (
        "a handler the first drainer ran was not counted as its own"
        " success"
    )
    assert len(seen) == 3
    assert all(lease_live for _, lease_live, _ in seen), (
        "a job's lease had already expired when its handler started"
    )
    assert not any(taken for _, _, taken in seen), (
        "a second drainer took a job the first was still running"
    )
    assert {status for status, _, _ in rows.values()} == {"succeeded"}, (
        "a job the first drainer ran did not end succeeded"
    )
    assert all(holder is None for _, _, holder in rows.values())
    assert all(attempts <= 3 for _, attempts, _ in rows.values())


def test_ac_2_stop_event_ends_the_pass(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-2's shutdown: a set stop event ends the pass mid-queue.

    The drainer promises that no new claim is taken after the stop
    event is set: the job in flight finishes, its outcome is recorded,
    and the pass returns without claiming another. Six pending jobs and
    a handler that sets the stop event while it runs — the way a
    shutdown arrives mid-pass — may run exactly one handler; the other
    five stay ``pending``, never claimed.
    """
    from app.core import database
    from app.jobs import drainer as drainer_module
    from app.jobs import queue
    from app.models import Job as JobModel

    frozen = _frozen(datetime.datetime(2026, 12, 15, 15, 0, 0,
                                       tzinfo=datetime.UTC))
    monkeypatch.setattr(queue, "clock", lambda: frozen)
    stop = threading.Event()
    ran: list[uuid.UUID] = []

    def _stopping(job: object) -> None:
        """Record this job and signal the shutdown while it runs."""
        ran.append(job.id)
        stop.set()

    with _database_world(tmp_path) as world, _registered_kind(
            "test.wo13.stop", _stopping, max_attempts=3) as kind:
        offered = [queue.offer(
            kind=kind, job_key=f"stop-{index}",
            organisation_id=world.organisation_id,
            project_id=world.project_id) for index in range(1, 7)]
        drainer_module.Drainer(poll_seconds=0.01).run(stop)

        with database.SessionLocal() as session:
            rows = {
                row.id: (row.status, row.attempts, row.lease_holder)
                for row in session.scalars(select(JobModel)).all()
            }

    # the frozen clock ties all six rows, so which one the claim picks
    # is the uuid tie-break — exactly one may run, whichever it is
    assert len(ran) == 1 and ran[0] in offered, (
        f"{len(ran)} handlers ran; the pass took {len(ran) - 1} new"
        " job(s) after the stop event was set"
    )
    assert rows[ran[0]] == ("succeeded", 1, None), (
        "the job in flight did not finish with its outcome recorded"
    )
    assert all(
        rows[job_id] == ("pending", 0, None)
        for job_id in offered if job_id != ran[0]
    ), "a job was claimed after the stop event was set"
