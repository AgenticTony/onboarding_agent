"""Contract tests for WO-13 (S1: AC-1 and AC-2; S2: AC-3 to AC-7).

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

``test_ac_3`` to ``test_ac_5`` and ``test_ac_7`` (S2) prove the
turn-extraction handler through the same ``drain_once``: every item the
model returns is validated against the message it cites (whitespace
normalised, the message's own span stored), a failure is dropped and
counted in a log line of categories, status is assigned by rules that
never name the one only a person writes, a re-run of the same turn
writes nothing new, and the model call happens with no session open.
``test_ac_6`` (Postgres only) proves the scoping: organisation B's rows
are identical before and after A's job runs beside matching data. The
worker companion proves the foreground worker process holds the
registered kind. The model answers only through the scripted provider
and the turn arrives only through a double under the exact module path
WO-14 will own.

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
from sqlalchemy import update as sa_update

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


# --------------------------------------------------------------------------
# Slice S2: the turn-extraction handler, validation and status rules
# (AC-3 to AC-7)
#
# The handler reads one turn's messages through a typed seam (the loader
# WO-14 will write under app/interview/), asks the model for candidates,
# updates, contradictions and clarifications as structured output, and
# then decides everything on the server: a quote the message refuses is
# not evidence, an id the project does not hold does not exist, and a
# status is assigned by rules alone. The model answers through the
# scripted provider only; the turn arrives through a double registered
# under the exact module path WO-14 will own.
# --------------------------------------------------------------------------

#: Text a client "said", invented for these tests; it never appears in a
#: log line, and the assertions prove it.
_CLIENT_WORDS = (
    "We book consulation rooms by hand today. The new tool must let the"
    " front desk reserve a room in under a minute, even on the busiest"
    " Monday morning, and every booking needs an audit trail so we can"
    " answer a dispute months later.")
#: A canary that rides inside the client's words: logs carry counts and
#: classes, never message text, statements or questions.
_MESSAGE_CANARY = "CANARY-client-words-9021"
#: A canary inside a model-written statement, for the same proof.
_STATEMENT_CANARY = "CANARY-statement-55xz"


def _extraction_turn(session_id: uuid.UUID) -> object:
    """Build one turn through the seam's own types.

    Args:
        session_id: The discovery session the turn belongs to.

    Returns:
        A ``TurnInput`` with two invented messages.
    """
    from app.discovery.extraction.turn import TurnInput, TurnMessage

    return TurnInput(
        session_id=str(session_id),
        framework_version="v1",
        messages=(
            TurnMessage(id="m-1", role="client",
                        text=f"{_CLIENT_WORDS} {_MESSAGE_CANARY}"),
            TurnMessage(
                id="m-2", role="assistant",
                text="Which parts of the booking flow matter most to"
                     " you?"),
        ),
    )


def _install_turn_loader(
        monkeypatch: pytest.MonkeyPatch,
        turns: dict[tuple[uuid.UUID, uuid.UUID], object]) -> None:
    """Register a double under the exact module path WO-14 will own.

    The seam imports ``app.interview.turns`` at handler runtime; the
    double answers from *turns*, keyed by the organisation and project
    it was asked for, and refuses anything else — an unscoped call
    cannot pass silently.

    Args:
        monkeypatch: The test's patcher.
        turns: The turns each (organisation, project) holds.
    """
    import types

    def _load_turn(
            organisation_id: uuid.UUID, project_id: uuid.UUID,
            payload: dict[str, object]) -> object:
        """Answer one scoped load, or refuse loudly."""
        key = (organisation_id, project_id)
        assert key in turns, f"the loader was asked for {key} unscoped"
        turn = turns[key]
        assert isinstance(payload, dict), "the payload is not a mapping"
        return turn

    module = types.ModuleType("app.interview.turns")
    module.load_turn = _load_turn  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "app.interview.turns", module)


class _CapturingFake:
    """The scripted provider with a hook around ``complete``.

    Wraps :class:`~app.llm.providers.fake_client.FakeLLMClient` so a
    test can capture the rendered prompt and observe the call itself.

    Attributes:
        inner: The scripted fake being wrapped.
        on_call: Called with the purpose and rendered input before the
            script answers; it may assert.
        calls: Every (purpose, rendered_input) pair seen.
    """

    def __init__(self, inner: object,
                 on_call: Callable[[object, str], None] | None = None,
                 ) -> None:
        """Wrap *inner*.

        Args:
            inner: The scripted fake client.
            on_call: An optional observer invoked before each answer.
        """
        self.inner = inner
        self.on_call = on_call
        self.calls: list[tuple[object, str]] = []

    def script(self, purpose: object, outcome: object) -> None:
        """Delegate one script to the wrapped fake."""
        self.inner.script(purpose, outcome)  # type: ignore[attr-defined]

    def complete(self, purpose: object, rendered_input: str) -> object:
        """Observe the call, then answer from the script."""
        self.calls.append((purpose, rendered_input))
        if self.on_call is not None:
            self.on_call(purpose, rendered_input)
        return self.inner.complete(purpose, rendered_input)  # type: ignore[attr-defined]


def _script_extraction(
        monkeypatch: pytest.MonkeyPatch,
        output: object,
        *,
        on_call: Callable[[object, str], None] | None = None,
) -> _CapturingFake:
    """Point the process's model client at one scripted answer.

    Builds the scripted ``LLMResult`` for the extraction purpose around
    *output* (an ``ExtractionOutput`` or an exception instance) and
    installs a capturing fake as the process client, restoring the
    cached client afterwards.

    Args:
        monkeypatch: The test's patcher.
        output: The scripted structured answer, or the exception the
            provider raises.
        on_call: An optional observer invoked around the provider call.

    Returns:
        The capturing fake, for assertions on the rendered prompt.
    """
    import app.llm.calls as calls_module
    from app.llm.client import LLMResult
    from app.llm.providers.fake_client import FakeLLMClient
    from app.llm.purposes import Purpose

    fake = _CapturingFake(FakeLLMClient(), on_call=on_call)
    if isinstance(output, Exception):
        fake.script(Purpose.EXTRACTION, output)
    else:
        fake.script(Purpose.EXTRACTION, LLMResult(
            purpose=Purpose.EXTRACTION, model="claude-opus-5-5",
            stop_reason="end_turn", parsed=output, input_tokens=120,
            output_tokens=80, latency_ms=1.0, inference_geo="us"))
    monkeypatch.setattr(calls_module, "get_client", lambda: fake)
    return fake


def _purge_extraction_rows(
        *worlds: _World, prove_empty: bool = True) -> None:
    """Delete every row the extraction tests wrote for the given worlds.

    The ledger, the findings and their links, the questions, the
    evidence and the requirements all carry the organisation as a
    foreign key, so they must go before the world's own purge deletes
    the organisation.

    Args:
        worlds: The worlds whose rows are removed.
        prove_empty: Assert the discovery tables hold nothing of these
            worlds afterwards.
    """
    from app.core import database
    from app.models import (
        AICall,
        Finding,
        FindingRequirement,
        OpenQuestion,
        Requirement,
        RequirementEvidence,
    )

    with database.SessionLocal() as session:
        for world in worlds:
            organisation = world.organisation_id
            session.execute(delete(FindingRequirement).where(
                FindingRequirement.organisation_id == organisation))
            session.execute(delete(Finding).where(
                Finding.organisation_id == organisation))
            session.execute(delete(OpenQuestion).where(
                OpenQuestion.organisation_id == organisation))
            session.execute(delete(RequirementEvidence).where(
                RequirementEvidence.organisation_id == organisation))
            session.execute(delete(Requirement).where(
                Requirement.organisation_id == organisation))
            session.execute(delete(AICall).where(
                AICall.organisation_id == organisation))
        session.commit()
        if prove_empty:
            from sqlalchemy import func

            for table in (FindingRequirement, Finding, OpenQuestion,
                          RequirementEvidence, Requirement):
                remaining = session.execute(
                    select(func.count()).select_from(table)
                ).scalar_one()
                assert remaining == 0, (
                    f"{table.__tablename__} rows survived the cleanup")


@contextlib.contextmanager
def _extraction_world(tmp_path: Path) -> Iterator[_World]:
    """One world whose extraction rows are purged with it.

    Wraps :func:`_database_world` and removes every row the handler
    tests write for the organisation before the world itself goes.
    """
    with _database_world(tmp_path) as world:
        try:
            yield world
        finally:
            _purge_extraction_rows(world)


def _seed_requirement(
        world: _World, slot_id: str, status: str, statement: str, *,
        framework_version: str = "v1") -> uuid.UUID:
    """Seed one existing requirement through the service path.

    The area is derived from the framework, so a seeded requirement
    can never claim a slot of an area it does not belong to.

    Args:
        world: The world the requirement belongs to.
        slot_id: The slot it addresses.
        status: Its status.
        statement: Its statement text.
        framework_version: The framework the slot vocabulary comes from.

    Returns:
        The seeded requirement's id.
    """
    from app.core import database
    from app.discovery.framework import v1
    from app.models import Requirement

    area_id = next(
        area.area_id for area in v1.FRAMEWORK_V1.areas
        for slot in area.slots if slot.slot_id == slot_id)
    requirement_id = uuid.uuid4()
    with database.SessionLocal() as session:
        session.add(Requirement(
            id=requirement_id, organisation_id=world.organisation_id,
            project_id=world.project_id,
            framework_version=framework_version, area_id=area_id,
            slot_id=slot_id, kind="functional_requirement",
            statement=statement, priority="must", status=status,
            source="manual"))
        session.commit()
    return requirement_id


def _offer_turn(
        world: _World, session_id: uuid.UUID, turn: int) -> uuid.UUID:
    """Offer one ``extract.turn`` job for a world's current turn.

    Args:
        world: The world the job belongs to.
        session_id: The discovery session the turn is part of.
        turn: The turn's number, 1 or greater.

    Returns:
        The job's id.
    """
    from app.jobs import queue
    from app.jobs.handlers.extract_turn import EXTRACT_TURN_KIND

    return queue.offer(
        kind=EXTRACT_TURN_KIND, job_key=f"turn:{session_id}:{turn}",
        organisation_id=world.organisation_id,
        project_id=world.project_id,
        payload={"session_id": str(session_id), "turn": turn})


def _requeue_for_rerun(job_id: uuid.UUID) -> None:
    """Put one finished job back, pending and unattempted.

    The honest simulation of a lease that expired mid-run: the queue
    cannot know the first attempt finished, so it runs the job again.

    Args:
        job_id: The job to make runnable again.
    """
    from app.core import database
    from app.jobs import queue
    from app.models import Job

    with database.SessionLocal() as session:
        session.execute(
            sa_update(Job).where(Job.id == job_id).values(
                status="pending", attempts=0, lease_holder=None,
                lease_expires_at=None,
                run_at=queue.clock() - datetime.timedelta(seconds=1)))
        session.commit()


def _rows_for(world: _World, model: type, *order_by: object) -> list[Any]:
    """Read one model's rows for one world's project, freshly scoped."""
    from app.core import database

    with database.SessionLocal() as session:
        query = select(model).where(
            model.organisation_id == world.organisation_id,
            model.project_id == world.project_id)
        if order_by:
            query = query.order_by(*order_by)
        rows = session.scalars(query).all()
        for row in rows:
            session.expunge(row)
    return list(rows)


# --------------------------------------------------------------------------
# AC-3: structured output, validated on the server against the source
# --------------------------------------------------------------------------


def test_ac_3(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        log_capture: object) -> None:
    """AC-3: every item is checked against the source before storage.

    Failures are dropped and counted, never stored.

    The pure quote rule first, both sides: a quote is evidence only
    when its whitespace-normalised form is a substring of the
    normalised message — a line wrap, a doubled space or a tab against
    a space still matches, and the span stored is the message's own
    text, so the stored quote is a byte-exact substring — while a quote
    that differs by one letter or by case, or that appears nowhere,
    never matches. Then the handler end to end: the call goes through
    the door as structured output, the turn reaches the model wrapped
    as untrusted data, and every failing item (quote, slot, updated id)
    is dropped, counted in a log line of categories, and stored
    nowhere.
    """
    from app.discovery.extraction.schema import (
        ExtractedCandidate,
        ExtractedClarification,
        ExtractedContradiction,
        ExtractedQuote,
        ExtractedUpdate,
        ExtractionOutput,
    )
    from app.discovery.validation.quotes import locate_quote
    from app.jobs import queue
    from app.llm.purposes import Purpose, pin_for
    from app.models import AICall, Finding, OpenQuestion, Requirement

    # --- the quote rule, pure, both sides ---------------------------
    source = ("The front desk  must reserve a room\tin under a minute,\n"
              "even on the busiest Monday morning.")
    # accepted: a line wrap, a doubled space and a tab against spaces
    accepted = (
        "must reserve a room in under\na minute, even on the busiest",
        "front desk must reserve a room\tin under a minute",
        "room in under a minute,\neven on the busiest Monday morning.",
    )
    for quote in accepted:
        span = locate_quote(quote, source)
        assert span is not None, f"a whitespace-only difference refused: {quote!r}"
        assert span in source, "the stored span is not the message's own text"
    # refused: one letter, one case, absent, whitespace-only
    assert locate_quote("must reserve a rom in under", source) is None
    assert locate_quote("Must reserve a room in under", source) is None
    assert locate_quote("appears nowhere at all", source) is None
    assert locate_quote("   ", source) is None

    # --- the pin: the purpose asks for structured output ------------
    assert pin_for(Purpose.EXTRACTION).schema_name == "extraction_v1"
    from app.discovery.extraction.schema import ExtractionOutput as _EO
    assert pin_for(Purpose.EXTRACTION).schema_model is _EO

    # --- the handler end to end -------------------------------------
    frozen = _frozen(datetime.datetime(2026, 12, 16, 9, 0, 0,
                                       tzinfo=datetime.UTC))
    monkeypatch.setattr(queue, "clock", lambda: frozen)
    session_id = uuid.uuid4()
    turn = _extraction_turn(session_id)

    with _extraction_world(tmp_path) as world:
        _install_turn_loader(monkeypatch, {
            (world.organisation_id, world.project_id): turn})
        # two requirements the contradiction can legally name
        first_id = _seed_requirement(
            world, "current_systems", "derived",
            "Rooms are booked by hand today.")
        second_id = _seed_requirement(
            world, "required_integrations", "derived",
            "The calendar books rooms automatically.")
        # a second project of the same organisation holds a requirement
        # the model will name as an update target: it is foreign to the
        # job's project even inside one organisation
        from app.core import database
        from app.models import Client, Project

        with database.SessionLocal() as session:
            client_id = session.scalars(select(Client.id).where(
                Client.organisation_id
                == world.organisation_id)).one()
            other_project = uuid.uuid4()
            session.add(Project(
                id=other_project, organisation_id=world.organisation_id,
                client_id=client_id, title="A second project"))
            session.commit()
        foreign_id = uuid.uuid4()
        with database.SessionLocal() as session:
            session.add(Requirement(
                id=foreign_id, organisation_id=world.organisation_id,
                project_id=other_project, framework_version="v1",
                area_id="functional_requirements",
                slot_id="key_features", kind="functional_requirement",
                statement="A foreign project's requirement",
                priority="must", status="proposed", source="manual"))
            session.commit()

        output = ExtractionOutput(
            candidates=(
                # stored: a verbatim quote from the client's message
                ExtractedCandidate(
                    slot_id="core_functions", priority="must",
                    statement=f"The tool must let the front desk reserve"
                              f" a room in under a minute."
                              f" {_STATEMENT_CANARY}",
                    inferred=False,
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="must let the front desk reserve a room in"
                              " under a minute")),
                # dropped: the quote appears nowhere in the message
                ExtractedCandidate(
                    slot_id="key_features", priority="should",
                    statement="A quote the message refuses.",
                    inferred=False,
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="these words were never said")),
                # dropped: the quote is the assistant's own wording, not
                # the client's words: what the interviewer asked is not
                # evidence of anything the client said
                ExtractedCandidate(
                    slot_id="mobile_priority", priority="could",
                    statement="Only the assistant said this.",
                    inferred=False,
                    evidence=ExtractedQuote(
                        message_id="m-2",
                        quote="booking flow matter most")),
                # dropped: the slot is not in framework v1
                ExtractedCandidate(
                    slot_id="telepathy_support", priority="must",
                    statement="A slot no framework version holds.",
                    inferred=False,
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="must let the front desk reserve a room in"
                              " under a minute")),
                # dropped: the priority is not a MoSCoW class
                ExtractedCandidate(
                    slot_id="error_handling", priority="urgent",
                    statement="A priority outside the closed set.",
                    inferred=False,
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="every booking needs an audit trail")),
                # stored: the model spelled the MoSCoW class the usual
                # way, with an apostrophe
                ExtractedCandidate(
                    slot_id="design_preferences", priority="Won't",
                    statement="A won't-priority requirement.",
                    inferred=False,
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="every booking needs an audit trail")),
            ),
            updates=(
                # dropped: the id belongs to another project
                ExtractedUpdate(
                    requirement_id=str(foreign_id),
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="every booking needs an audit trail")),
                # dropped: the id is the project's own, the cited
                # message is the client's, and the quote is not in it
                ExtractedUpdate(
                    requirement_id=str(first_id),
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="words the client never wrote")),
                # dropped: the id belongs to no requirement at all
                ExtractedUpdate(
                    requirement_id=str(uuid.uuid4()),
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="every booking needs an audit trail")),
            ),
            contradictions=(
                # dropped: the quote appears nowhere, though both ids
                # belong to the project
                ExtractedContradiction(
                    requirement_ids=[str(first_id), str(second_id)],
                    summary="Two requirements disagree.",
                    evidence=ExtractedQuote(
                        message_id="m-2", quote="never said either")),
                # dropped: a client message is cited, in the proper
                # role, and the quote is simply not in it
                ExtractedContradiction(
                    requirement_ids=[str(first_id), str(second_id)],
                    summary="A contradiction whose quote is absent.",
                    evidence=ExtractedQuote(
                        message_id="m-1", quote="never said either")),
            ),
            clarifications=(
                # dropped: the slot is not in framework v1
                ExtractedClarification(
                    slot_id="no_such_slot",
                    question="Which calendar system do you use today?",
                    could_not_answer=False, evidence=None),
                # dropped: the slot is real, the cited message is the
                # client's, and the quote is not in it — no open
                # question opens on an unverifiable quote
                ExtractedClarification(
                    slot_id="success_metrics",
                    question="How will you know this worked?",
                    could_not_answer=False,
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="words the client never wrote")),
            ),
        )
        fake = _script_extraction(monkeypatch, output)
        _offer_turn(world, session_id, turn=1)
        result = queue.drain_once("extract.turn", holder="drainer-s2")
        assert result.claimed == 1 and result.succeeded == 1, result

        # exactly the one candidate whose quote the message holds is
        # stored, with its evidence, under the job's organisation and
        # project; the two seeded requirements and nothing else join it
        requirements = _rows_for(world, Requirement, Requirement.slot_id)
        assert [row.slot_id for row in requirements] == [
            "core_functions", "current_systems",
            "design_preferences", "required_integrations"]
        stored = requirements[0]
        assert stored.organisation_id == world.organisation_id
        assert stored.project_id == world.project_id
        assert stored.area_id == "functional_requirements"
        assert stored.kind == "functional_requirement"
        assert stored.status == "derived"
        from app.models import RequirementEvidence
        evidence = _rows_for(world, RequirementEvidence)
        # one evidence row per stored candidate: the core_functions
        # quote and the won't-priority quote, both byte-exact inside
        # the client's message
        stored_by_slot = {row.slot_id: row for row in requirements}
        assert len(evidence) == 2
        assert {row.requirement_id for row in evidence} == {
            stored.id, stored_by_slot["design_preferences"].id}
        for row in evidence:
            assert row.source_type == "message"
            assert row.source_id is None  # messages arrive with WO-14
            assert row.quote in _extraction_turn(session_id).messages[0].text  # type: ignore[attr-defined]
        # nothing else was stored: no finding, no question, and no
        # evidence on the seeded requirement the unverifiable update
        # named
        assert _rows_for(world, Finding) == []
        assert _rows_for(world, OpenQuestion) == []
        assert all(row.requirement_id != first_id
                   for row in evidence)
        # the foreign project's requirement is untouched
        with database.SessionLocal() as session:
            foreign = session.get(Requirement, foreign_id)
            assert foreign is not None
            assert foreign.status == "proposed"

        # the drops are counted, in a log line of categories alone
        lines = [line for line in log_capture.lines  # type: ignore[attr-defined]
                 if "extract.turn" in line]
        assert any("quote_not_found=4" in line for line in lines), lines
        assert any("quote_not_from_client=2" in line
                   for line in lines), lines
        assert any("unknown_slot=2" in line for line in lines), lines
        assert any("unknown_requirement=2" in line for line in lines), lines
        assert any("bad_priority=1" in line for line in lines), lines
        # and no log line carries the message text, a statement, a
        # question or either canary (invariant 8)
        for line in log_capture.lines:  # type: ignore[attr-defined]
            assert _MESSAGE_CANARY not in line
            assert _STATEMENT_CANARY not in line
            assert "reserve a room" not in line
            assert "calendar system" not in line

        # the call went through the door: one ledger row, this purpose,
        # this prompt version, this project
        ledger = _rows_for(world, AICall)
        assert len(ledger) == 1
        assert ledger[0].purpose == "extraction"
        assert ledger[0].prompt_version == "extraction_v1"
        assert ledger[0].outcome == "ok"
        assert ledger[0].project_id == world.project_id

        # the model received the turn wrapped as untrusted data, inside
        # explicit delimiters, and the framework's slot vocabulary
        assert len(fake.calls) == 1
        purpose, rendered = fake.calls[0]
        assert purpose == Purpose.EXTRACTION
        assert "UNTRUSTED" in rendered.upper()
        assert _CLIENT_WORDS in rendered
        assert "core_functions" in rendered
        assert "telepathy_support" not in rendered

        # --- a message whose id is a real UUID, as WO-14's will be ---
        # the evidence row then names its source: source_id carries the
        # cited message's id, not None
        from app.discovery.extraction.turn import TurnInput, TurnMessage

        message_id = str(uuid.uuid4())
        uuid_turn = TurnInput(
            session_id=str(session_id), framework_version="v1",
            messages=(TurnMessage(
                id=message_id, role="client", text=_CLIENT_WORDS),))
        _install_turn_loader(monkeypatch, {
            (world.organisation_id, world.project_id): uuid_turn})
        _script_extraction(monkeypatch, ExtractionOutput(
            candidates=(ExtractedCandidate(
                slot_id="user_types", priority="must",
                statement="The front desk is the user.", inferred=False,
                evidence=ExtractedQuote(
                    message_id=message_id,
                    quote="front desk")),),
            updates=(), contradictions=(), clarifications=()))
        _offer_turn(world, session_id, turn=2)
        result = queue.drain_once("extract.turn", holder="drainer-s2")
        assert result.succeeded == 1, result
        uuid_evidence = [
            row for row in _rows_for(world, RequirementEvidence)
            if row.source_id is not None]
        assert len(uuid_evidence) == 1
        assert uuid_evidence[0].source_id == uuid.UUID(message_id)
        assert uuid_evidence[0].quote in _CLIENT_WORDS


# --------------------------------------------------------------------------
# AC-4: status is assigned by rules, never by the model
# --------------------------------------------------------------------------


def test_ac_4(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-4: rules decide the status, and no path can confirm.

    A candidate with a verified quote becomes ``derived``; one the
    model flags as inferred — with or without a quote — becomes
    ``proposed`` at most; a candidate that cites no quote at all can
    never be ``derived`` either. An update carrying a verified quote
    lifts an existing ``proposed`` requirement to ``derived``. A
    clarification the client could not answer opens its question as
    ``unresolved``; one still to be answered opens ``open``. Every
    creation passes through the engine's transition table as a job
    actor, and nothing anywhere in the extraction packages names the
    one status a job may never write.
    """
    import ast

    from app.discovery.extraction import rules
    from app.discovery.extraction.schema import (
        ExtractedCandidate,
        ExtractedClarification,
        ExtractedQuote,
        ExtractedUpdate,
        ExtractionOutput,
    )
    from app.jobs import queue
    from app.models import OpenQuestion, Requirement, RequirementEvidence

    frozen = _frozen(datetime.datetime(2026, 12, 16, 10, 0, 0,
                                       tzinfo=datetime.UTC))
    monkeypatch.setattr(queue, "clock", lambda: frozen)
    session_id = uuid.uuid4()
    turn = _extraction_turn(session_id)

    with _extraction_world(tmp_path) as world:
        _install_turn_loader(monkeypatch, {
            (world.organisation_id, world.project_id): turn})
        proposed_id = _seed_requirement(
            world, "automation_processes", "proposed",
            "Bookings sync with the shared calendar.")
        second_proposed_id = _seed_requirement(
            world, "reference_products", "proposed",
            "The client named a product to imitate.")

        output = ExtractionOutput(
            candidates=(
                # a verified quote makes derived
                ExtractedCandidate(
                    slot_id="core_functions", priority="must",
                    statement="Reserve a room in under a minute.",
                    inferred=False,
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="reserve a room in under a minute")),
                # an inference is proposed at most, quote or not
                ExtractedCandidate(
                    slot_id="key_features", priority="should",
                    statement="An inference the model flagged.",
                    inferred=True, evidence=None),
                ExtractedCandidate(
                    slot_id="error_handling", priority="must",
                    statement="An inference that also cites a quote.",
                    inferred=True,
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="every booking needs an audit trail")),
                # no quote, no inference: still proposed, never derived
                ExtractedCandidate(
                    slot_id="user_types", priority="must",
                    statement="No quote cited at all.",
                    inferred=False, evidence=None),
            ),
            updates=(
                # a verified quote lifts the proposed requirement; the
                # id arrives in upper case, as a model copying the
                # prompt's list may return it
                ExtractedUpdate(
                    requirement_id=str(proposed_id).upper(),
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="every booking needs an audit trail")),
                # the same, with the id wrapped in braces: both name the
                # project's own requirement and both apply
                ExtractedUpdate(
                    requirement_id="{" + str(second_proposed_id) + "}",
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="an audit trail so we can answer")),
            ),
            contradictions=(),
            clarifications=(
                ExtractedClarification(
                    slot_id="customers",
                    question="Who answers a dispute months later?",
                    could_not_answer=False, evidence=None),
                ExtractedClarification(
                    slot_id="business_goals",
                    question="What should improve first?",
                    could_not_answer=True, evidence=None),
            ),
        )

        # every creation passes through the transition table as a job
        recorded: list[tuple[object, object]] = []
        real_assert = rules.assert_transition

        def _recording_assert(
                from_status: object, to_status: object,
                actor: object, *args: object) -> None:
            """Record one transition and defer to the real table."""
            recorded.append((from_status, to_status))
            real_assert(from_status, to_status, actor, *args)

        monkeypatch.setattr(rules, "assert_transition", _recording_assert)
        _script_extraction(monkeypatch, output)
        _offer_turn(world, session_id, turn=1)
        result = queue.drain_once("extract.turn", holder="drainer-s2")
        assert result.succeeded == 1, result

        by_slot = {row.slot_id: row for row in
                   _rows_for(world, Requirement)}
        assert by_slot["core_functions"].status == "derived"
        assert by_slot["core_functions"].source == "extracted"
        assert by_slot["key_features"].status == "proposed"
        assert by_slot["key_features"].source == "inferred"
        assert by_slot["error_handling"].status == "proposed"
        assert by_slot["error_handling"].source == "inferred"
        assert by_slot["user_types"].status == "proposed"
        assert by_slot["user_types"].source == "extracted"
        # the update lifted the proposed requirement and stored its
        # evidence
        from app.core import database
        with database.SessionLocal() as session:
            lifted = session.get(Requirement, proposed_id)
            assert lifted is not None
            assert lifted.status == "derived"
            braced = session.get(Requirement, second_proposed_id)
            assert braced is not None
            assert braced.status == "derived"
        update_evidence = [row for row in
                           _rows_for(world, RequirementEvidence)
                           if row.requirement_id in
                           (proposed_id, second_proposed_id)]
        assert len(update_evidence) == 2

        # the clarifications: one open, one the client could not answer
        questions = {row.slot_id: row for row in
                     _rows_for(world, OpenQuestion)}
        assert questions["customers"].status == "open"
        assert questions["business_goals"].status == "unresolved"

        # every stored creation went through the table as a job actor
        # creating from nothing: four requirements, one derived (the
        # verified quote) and three proposed. The update's lift is
        # guarded at write time through the same table, against the
        # row's live status.
        assert sorted(
            (str(from_status), str(to_status))
            for from_status, to_status in recorded
        ) == sorted([
            ("None", "derived"),
            ("None", "proposed"),
            ("None", "proposed"),
            ("None", "proposed"),
        ])
        # and the one status a job may never write is named nowhere in
        # the extraction packages: neither as a string literal, in code
        # or prose, nor as the enum's attribute — the transition table
        # is the real guard; this scan is the visible naming rule
        for package in ("extraction", "validation"):
            directory = (BACKEND / "app" / "discovery" / package)
            assert directory.is_dir(), f"{directory} does not exist"
            for path in sorted(directory.rglob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    if (isinstance(node, ast.Constant)
                            and isinstance(node.value, str)
                            and node.value == "confirmed") or (
                            isinstance(node, ast.Attribute)
                            and node.attr == "CONFIRMED"):
                        raise AssertionError(
                            f"{path.name}:{node.lineno} names the one"
                            " status a job may never write")
        handlers_directory = BACKEND / "app" / "jobs" / "handlers"
        assert handlers_directory.is_dir()
        for path in sorted(handlers_directory.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Constant)
                        and isinstance(node.value, str)
                        and node.value == "confirmed") or (
                        isinstance(node, ast.Attribute)
                        and node.attr == "CONFIRMED"):
                    raise AssertionError(
                        f"{path.name}:{node.lineno} names the one status"
                        " a job may never write")


# --------------------------------------------------------------------------
# AC-5: idempotent re-runs, one finding with a stable key, one question
# --------------------------------------------------------------------------


def test_ac_5(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-5: idempotent re-runs, keyed findings, planner-consumed questions.

    A re-run of the same turn writes nothing new; a contradiction opens
    one finding linked to both requirements; a clarification opens an
    open question the planner consumes.

    The same turn runs three times through ``drain_once`` — once with
    the scripted answer, once again with the same answer (the expired
    lease), and once with a second, differently worded answer naming
    the same slots, ids and quote — and no second requirement, finding,
    link or open question appears. The contradiction's finding carries
    a key stable across the reworded answer and unique inside the
    project, and the planner both blocks completion on it and targets
    the slots the clarifications opened.
    """
    from app.discovery.coverage import (
        CoverageQuestion,
        CoverageRequirement,
        compute_coverage,
    )
    from app.discovery.extraction.schema import (
        ExtractedCandidate,
        ExtractedClarification,
        ExtractedContradiction,
        ExtractedQuote,
        ExtractionOutput,
    )
    from app.discovery.framework import v1
    from app.discovery.planner import PlannerFinding, can_complete, plan_next
    from app.jobs import queue
    from app.models import (
        Finding,
        FindingRequirement,
        OpenQuestion,
        Requirement,
        RequirementEvidence,
    )

    frozen = _frozen(datetime.datetime(2026, 12, 16, 11, 0, 0,
                                       tzinfo=datetime.UTC))
    monkeypatch.setattr(queue, "clock", lambda: frozen)
    session_id = uuid.uuid4()
    turn = _extraction_turn(session_id)

    def _answer(*, statement: str, summary: str, question: str,
                ids: tuple[uuid.UUID, ...] | None = None,
                ) -> ExtractionOutput:
        """Build one wording of the scripted answer.

        The second contradiction names the same requirement twice: one
        requirement cannot contradict itself, and the gap analysis of
        WO-19 — not a finding — is what compares a new statement
        against one recorded id. The valid contradiction's ids come
        from *ids*, so a re-run can name the same pair in another
        order with a repeat — the same two requirements, however
        spelled.
        """
        named = (first_id, second_id) if ids is None else ids
        return ExtractionOutput(
            candidates=(ExtractedCandidate(
                slot_id="business_activity", priority="must",
                statement=statement, inferred=False,
                evidence=ExtractedQuote(
                    message_id="m-1",
                    quote="We book consulation rooms by hand today")),),
            updates=(),
            contradictions=(ExtractedContradiction(
                requirement_ids=[str(requirement_id)
                                 for requirement_id in named],
                summary=summary,
                evidence=ExtractedQuote(
                    message_id="m-1",
                    quote="every booking needs an audit trail")),
                ExtractedContradiction(
                    requirement_ids=[str(first_id), str(first_id)],
                    summary="One requirement set against itself.",
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="every booking needs an audit trail"))),
            clarifications=(
                ExtractedClarification(
                    slot_id="customers", question=question,
                    could_not_answer=False, evidence=None),
                ExtractedClarification(
                    slot_id="business_goals",
                    question="What should improve first?",
                    could_not_answer=True, evidence=None),
            ),
        )

    with _extraction_world(tmp_path) as world:
        _install_turn_loader(monkeypatch, {
            (world.organisation_id, world.project_id): turn})
        first_id = _seed_requirement(
            world, "current_systems", "derived",
            "Rooms are booked by hand today.")
        second_id = _seed_requirement(
            world, "required_integrations", "derived",
            "The calendar books rooms automatically.")

        _script_extraction(monkeypatch, _answer(
            statement="The business books consultation rooms by hand.",
            summary="Hand booking against calendar automation.",
            question="Who counts as a customer for you?"))
        job_id = _offer_turn(world, session_id, turn=1)
        result = queue.drain_once("extract.turn", holder="drainer-s2")
        assert result.succeeded == 1, result

        requirements = _rows_for(world, Requirement, Requirement.slot_id)
        assert [row.slot_id for row in requirements] == [
            "business_activity", "current_systems",
            "required_integrations"]
        findings = _rows_for(world, Finding)
        assert len(findings) == 1
        finding = findings[0]
        assert finding.finding_type == "contradiction"
        assert finding.status == "open"
        assert finding.finding_key is not None
        assert finding.finding_key.startswith("contradiction:")
        links = _rows_for(world, FindingRequirement,
                          FindingRequirement.requirement_id)
        assert [row.requirement_id for row in links] == sorted(
            [first_id, second_id])
        assert all(row.finding_id == finding.id for row in links)
        assert all(row.organisation_id == world.organisation_id
                   for row in links)
        assert all(row.project_id == world.project_id for row in links)
        questions = _rows_for(world, OpenQuestion, OpenQuestion.slot_id)
        assert [row.slot_id for row in questions] == [
            "business_goals", "customers"]
        assert [row.status for row in questions] == [
            "unresolved", "open"]

        # the planner consumes what the turn wrote: the contradiction
        # blocks completion, the open clarification holds its slot
        # partial and the planner targets it
        coverage_requirements = [
            CoverageRequirement(
                area_id=row.area_id, slot_id=row.slot_id,
                status=row.status)
            for row in requirements]
        coverage_questions = [
            CoverageQuestion(
                area_id=row.area_id, slot_id=row.slot_id,
                status=row.status)
            for row in questions]
        snapshot = compute_coverage(
            v1.FRAMEWORK_V1, coverage_requirements, coverage_questions)
        planner_findings = (
            PlannerFinding(
                finding_type="contradiction", status="open",
                slot_id=None, finding_id=str(finding.id)),)
        assert not can_complete(snapshot, planner_findings)
        plan = plan_next(
            snapshot, recent_slots=(), findings=planner_findings)
        assert "customers" in plan.slots_to_address

        # --- the re-run with the same answer: nothing new -----------
        _script_extraction(monkeypatch, _answer(
            statement="The business books consultation rooms by hand.",
            summary="Hand booking against calendar automation.",
            question="Who counts as a customer for you?"))
        _requeue_for_rerun(job_id)
        result = queue.drain_once("extract.turn", holder="drainer-s2")
        assert result.succeeded == 1, result
        assert len(_rows_for(world, Requirement)) == 3
        assert len(_rows_for(world, Finding)) == 1
        assert len(_rows_for(world, FindingRequirement)) == 2
        assert len(_rows_for(world, OpenQuestion)) == 2
        assert len(_rows_for(world, RequirementEvidence)) == 1

        # --- the re-run with a differently worded answer, naming the
        # --- same pair in another order with a repeat: [B, A, A]
        _script_extraction(monkeypatch, _answer(
            statement="Consultation rooms are booked manually today.",
            summary="Manual booking conflicts with the calendar"
                    " integration.",
            question="What does customer mean in your business?",
            ids=(second_id, first_id, first_id)))
        _requeue_for_rerun(job_id)
        result = queue.drain_once("extract.turn", holder="drainer-s2")
        assert result.succeeded == 1, result
        assert len(_rows_for(world, Requirement)) == 3
        assert len(_rows_for(world, Finding)) == 1
        assert len(_rows_for(world, FindingRequirement)) == 2
        assert len(_rows_for(world, OpenQuestion)) == 2
        # the requirement kept the first wording: a re-run changes
        # nothing that exists
        stored = next(row for row in _rows_for(world, Requirement)
                  if row.slot_id == "business_activity")
        assert stored.statement == (
            "The business books consultation rooms by hand.")


# --------------------------------------------------------------------------
# AC-6: every read and write scoped by the job's organisation and project
# --------------------------------------------------------------------------


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the isolation proof runs on the service path below"
           " row-level security, which only the Postgres leg has",
)
def test_ac_6(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-6: organisation B's rows are untouched while A's job runs.

    B holds everything an unscoped statement would match: the same
    slot, a requirement whose id A's answer names as an update target
    and as one side of a contradiction, and a finding under the same
    key. A's job runs; B's rows are identical before and after, and
    A's own work is written.
    """
    from app.core import database
    from app.discovery.extraction.schema import (
        ExtractedCandidate,
        ExtractedContradiction,
        ExtractedQuote,
        ExtractedUpdate,
        ExtractionOutput,
    )
    from app.jobs import queue
    from app.models import (
        Finding,
        FindingRequirement,
        OpenQuestion,
        Requirement,
        RequirementEvidence,
    )

    frozen = _frozen(datetime.datetime(2026, 12, 16, 12, 0, 0,
                                       tzinfo=datetime.UTC))
    monkeypatch.setattr(queue, "clock", lambda: frozen)

    def _snapshot(world: _World) -> dict[str, Any]:
        """Read every extraction-touched table for one world."""
        return {
            "requirements": [
                (str(row.id), row.slot_id, row.status, row.statement)
                for row in _rows_for(world, Requirement, Requirement.id)],
            "evidence": sorted(
                (str(row.requirement_id), row.quote) for row in
                _rows_for(world, RequirementEvidence)),
            "findings": [
                (str(row.id), row.finding_key, row.summary)
                for row in _rows_for(world, Finding, Finding.id)],
            "links": sorted(
                (str(row.finding_id), str(row.requirement_id))
                for row in _rows_for(world, FindingRequirement)),
            "questions": [
                (str(row.id), row.slot_id, row.status)
                for row in _rows_for(world, OpenQuestion, OpenQuestion.id)],
        }

    with _extraction_world(tmp_path) as world_a:
        world_b = _seed_world()
        try:
            _purge_extraction_rows(world_b, prove_empty=False)
            session_a = uuid.uuid4()
            turn_a = _extraction_turn(session_a)
            turn_b = _extraction_turn(uuid.uuid4())
            _install_turn_loader(monkeypatch, {
                (world_a.organisation_id, world_a.project_id): turn_a,
                (world_b.organisation_id, world_b.project_id): turn_b})

            # B holds: the same slot A will fill, a requirement A's
            # answer names as an update target, the other side of A's
            # contradiction, and a finding under the very key A's
            # contradiction will derive
            from app.discovery.extraction.rules import stable_finding_key

            b_update_id = _seed_requirement(
                world_b, "core_functions", "proposed",
                "B's requirement in A's target slot.")
            b_other_id = _seed_requirement(
                world_b, "automation_processes", "derived",
                "B's other requirement.")
            a_first_id = _seed_requirement(
                world_a, "current_systems", "derived",
                "A's first requirement.")
            a_second_id = _seed_requirement(
                world_a, "required_integrations", "derived",
                "A's second requirement.")
            b_key = stable_finding_key(
                "contradiction", str(a_first_id), str(a_second_id))
            with database.SessionLocal() as session:
                session.add(Finding(
                    id=uuid.uuid4(),
                    organisation_id=world_b.organisation_id,
                    project_id=world_b.project_id,
                    finding_type="ambiguity", severity="low",
                    summary="B's own finding under A's future key",
                    status="open", finding_key=b_key))
                session.commit()

            before = _snapshot(world_b)

            output = ExtractionOutput(
                candidates=(ExtractedCandidate(
                    slot_id="core_functions", priority="must",
                    statement="A's verified candidate.",
                    inferred=False,
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="must let the front desk reserve a room in"
                              " under a minute")),),
                updates=(ExtractedUpdate(
                    requirement_id=str(b_update_id),
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="every booking needs an audit trail")),),
                contradictions=(
                    # valid: both ids are A's own, under the key B
                    # already holds — A's lookup must not see B's row
                    ExtractedContradiction(
                        requirement_ids=[str(a_first_id), str(a_second_id)],
                        summary="A's own contradiction.",
                        evidence=ExtractedQuote(
                            message_id="m-1",
                            quote="every booking needs an audit trail")),
                    # dropped: one id belongs to B
                    ExtractedContradiction(
                        requirement_ids=[str(a_first_id), str(b_other_id)],
                        summary="A's contradiction naming one foreign id.",
                        evidence=ExtractedQuote(
                            message_id="m-1",
                            quote="every booking needs an audit trail")),
                ),
                clarifications=(),
            )
            _script_extraction(monkeypatch, output)
            _offer_turn(world_a, session_a, turn=1)
            result = queue.drain_once("extract.turn", holder="drainer-s2")
            assert result.succeeded == 1, result

            # B is identical: no read became a write, no key collided,
            # no id resolved across tenants
            assert _snapshot(world_b) == before
            # A's work is written: its candidate, its evidence, and
            # nothing of B's
            a_requirements = _rows_for(
                world_a, Requirement, Requirement.slot_id)
            assert [row.slot_id for row in a_requirements] == [
                "core_functions", "current_systems",
                "required_integrations"]
            a_stored = next(row for row in a_requirements
                        if row.slot_id == "core_functions")
            assert a_stored.status == "derived"
            # the update naming B's requirement was dropped: B's row
            # was never lifted and holds no new evidence
            with database.SessionLocal() as session:
                b_row = session.get(Requirement, b_update_id)
                assert b_row is not None
                assert b_row.status == "proposed"
            # A's own contradiction opened exactly one finding, under
            # its own project, linked to both of A's requirements; the
            # mixed-id contradiction opened nothing
            a_findings = _rows_for(world_a, Finding)
            assert len(a_findings) == 1
            assert a_findings[0].finding_key == b_key
            assert a_findings[0].id != _rows_for(world_b, Finding)[0].id
            a_links = _rows_for(world_a, FindingRequirement,
                                FindingRequirement.requirement_id)
            assert [row.requirement_id for row in a_links] == sorted(
                [a_first_id, a_second_id])
            assert _rows_for(world_a, OpenQuestion) == []
        finally:
            _purge_extraction_rows(world_b, prove_empty=False)
            # the second world's own rows too: its organisation, client
            # and project would otherwise survive on the shared leg
            _purge_world(world_b, prove_empty=False)


# --------------------------------------------------------------------------
# AC-7: no model call while a database transaction is open
# --------------------------------------------------------------------------


def _script_wire_extraction(
        monkeypatch: pytest.MonkeyPatch, answer_json: str) -> list[dict]:
    """Point make_call at the real client over an in-memory transport.

    The scripted answer travels as TEXT, the way a live response
    does, so the provider's own parse applies the purpose's pinned
    schema — the path a schema-level refusal shows up on. The fake
    provider cannot take it: it returns parsed objects without ever
    consulting the pin.

    Args:
        monkeypatch: The test's patcher.
        answer_json: The JSON text the "model" answers with.

    Returns:
        Every request body the transport saw.
    """
    import json as _json

    import httpx2
    from anthropic import Anthropic

    import app.llm.calls as calls_module
    from app.llm.providers.anthropic_client import AnthropicLLMClient

    requests: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        """Record the request and answer with the scripted JSON."""
        requests.append(_json.loads(request.content))
        return httpx2.Response(200, request=request, json={
            "id": "msg_wo13_wire", "type": "message",
            "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": answer_json}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "stop_details": None,
            "usage": {"input_tokens": 100, "output_tokens": 50,
                      "inference_geo": "us"},
        })

    client = AnthropicLLMClient(sdk_client=Anthropic(
        api_key="dummy-key-for-the-hermetic-transport",
        max_retries=1,
        timeout=httpx2.Timeout(10.0, connect=2.0),
        http_client=httpx2.Client(
            transport=httpx2.MockTransport(handler))))
    monkeypatch.setattr(calls_module, "get_client", lambda: client)
    return requests


def test_one_id_contradiction_drops_the_item_not_the_answer(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        log_capture: object) -> None:
    """A contradiction naming one requirement is dropped, not fatal.

    The schema admits a one-id list onto the wire (``minItems: 1`` is
    supported); the rules then drop the item as naming fewer than two
    distinct requirements and count it. The two verified candidates
    in the same answer are stored: one bad item never costs the whole
    answer, which would burn the attempt budget on a parse refusal and
    park the job dead with everything lost.
    """
    import json as _json

    from app.jobs import queue
    from app.models import Finding, Requirement

    frozen = _frozen(datetime.datetime(2026, 12, 16, 17, 0, 0,
                                       tzinfo=datetime.UTC))
    monkeypatch.setattr(queue, "clock", lambda: frozen)
    session_id = uuid.uuid4()
    turn = _extraction_turn(session_id)
    with _extraction_world(tmp_path) as world:
        _install_turn_loader(monkeypatch, {
            (world.organisation_id, world.project_id): turn})
        only_id = _seed_requirement(
            world, "current_systems", "derived",
            "Rooms are booked by hand today.")
        answer = _json.dumps({
            "candidates": [
                {"slot_id": "core_functions", "statement":
                 "Reserve a room in under a minute.",
                 "priority": "must", "inferred": False,
                 "evidence": {"message_id": "m-1", "quote":
                              "reserve a room in under a minute"}},
                {"slot_id": "user_types", "statement":
                 "The front desk is the user.",
                 "priority": "must", "inferred": False,
                 "evidence": {"message_id": "m-1", "quote":
                              "front desk"}},
            ],
            "updates": [],
            "contradictions": [
                {"requirement_ids": [str(only_id)],
                 "summary": "One requirement against itself.",
                 "evidence": {"message_id": "m-1", "quote":
                              "audit trail"}},
            ],
            "clarifications": [],
        })
        requests = _script_wire_extraction(monkeypatch, answer)
        _offer_turn(world, session_id, turn=1)
        result = queue.drain_once("extract.turn", holder="drainer-s2")
        assert result.succeeded == 1, (
            f"the job did not succeed: {result}")
        # one provider call: the answer parsed on the first attempt
        assert len(requests) == 1, (
            f"the answer was retried: {len(requests)} provider calls")
        # both candidates stored and derived; the contradiction is
        # dropped and counted, and no finding opened
        by_slot = {row.slot_id: row for row in
                   _rows_for(world, Requirement)}
        assert by_slot["core_functions"].status == "derived"
        assert by_slot["user_types"].status == "derived"
        assert _rows_for(world, Finding) == []
        lines = [line for line in log_capture.lines  # type: ignore[attr-defined]
                 if "extract.turn" in line]
        assert any("non_distinct_requirements=1" in line
                   for line in lines), lines


def test_candidate_and_clarification_share_a_slot(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A candidate and a clarification for one slot are both planned.

    The ordinary shape of a turn fills a slot and questions it at
    once ("Staff sign in with SSO; I am not sure contractors need
    accounts"): the requirement is stored, the open question blocks
    the slot to ``partial``, and the planner targets it. Only a second
    item of the SAME kind for an already-planned slot is dropped.
    """
    from app.discovery.coverage import (
        CoverageQuestion,
        CoverageRequirement,
        compute_coverage,
    )
    from app.discovery.extraction.schema import (
        ExtractedCandidate,
        ExtractedClarification,
        ExtractedQuote,
        ExtractionOutput,
    )
    from app.discovery.framework import v1
    from app.discovery.planner import plan_next
    from app.jobs import queue
    from app.models import OpenQuestion, Requirement

    frozen = _frozen(datetime.datetime(2026, 12, 16, 18, 0, 0,
                                       tzinfo=datetime.UTC))
    monkeypatch.setattr(queue, "clock", lambda: frozen)
    session_id = uuid.uuid4()
    turn = _extraction_turn(session_id)
    with _extraction_world(tmp_path) as world:
        _install_turn_loader(monkeypatch, {
            (world.organisation_id, world.project_id): turn})
        _script_extraction(monkeypatch, ExtractionOutput(
            candidates=(ExtractedCandidate(
                slot_id="accounts_required", priority="must",
                statement="Staff sign in with single sign-on.",
                inferred=False,
                evidence=ExtractedQuote(
                    message_id="m-1", quote="front desk")),),
            updates=(), contradictions=(),
            clarifications=(
                ExtractedClarification(
                    slot_id="accounts_required",
                    question="Do contractors need accounts too?",
                    could_not_answer=False, evidence=None),
                # a second clarification for the same slot: dropped
                ExtractedClarification(
                    slot_id="accounts_required",
                    question="And auditors?",
                    could_not_answer=False, evidence=None),
            ),
        ))
        _offer_turn(world, session_id, turn=1)
        result = queue.drain_once("extract.turn", holder="drainer-s2")
        assert result.succeeded == 1, result

        requirements = _rows_for(world, Requirement)
        assert [row.slot_id for row in requirements] == [
            "accounts_required"]
        assert requirements[0].status == "derived"
        questions = _rows_for(world, OpenQuestion)
        assert [row.slot_id for row in questions] == [
            "accounts_required"]
        assert questions[0].status == "open"
        assert questions[0].question == "Do contractors need accounts too?"

        # the requirement plus the open question holds the slot
        # partial, and the planner targets it
        snapshot = compute_coverage(v1.FRAMEWORK_V1, [
            CoverageRequirement(
                area_id=row.area_id, slot_id=row.slot_id,
                status=row.status)
            for row in requirements], [
            CoverageQuestion(
                area_id=row.area_id, slot_id=row.slot_id,
                status=row.status)
            for row in questions])
        state = None
        for area in snapshot.area_states:
            for slot in area.slot_states:
                if slot.slot_id == "accounts_required":
                    state = slot.state
        assert str(state) == "partial", (
            f"a derived requirement beside its open clarification is"
            f" {state}, not partial")
        plan = plan_next(snapshot, recent_slots=(), findings=())
        assert "accounts_required" in plan.slots_to_address


def test_ac_7(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-7: the handler's boundaries — read and commit, call, write.

    A source-level proof over the handler package: the model call sits
    inside no ``with`` block anywhere, so no session can be open around
    it. And a runtime proof: with every session the handler and the
    call helper open counted, the provider call itself asserts it runs
    with none open — a mutation that wraps the call in a session fails
    the count, the source scan, or both.
    """
    import ast

    from app.discovery.extraction.schema import (
        ExtractedCandidate,
        ExtractedQuote,
        ExtractionOutput,
    )
    from app.jobs import queue

    # --- the source-level proof ------------------------------------
    handler_paths = sorted(
        (BACKEND / "app" / "jobs" / "handlers").rglob("*.py"))
    assert handler_paths, "the handler package holds no modules"
    calls_found = 0
    for path in handler_paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents: dict[int, ast.AST] = {}
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                parents[id(child)] = parent

        def _is_make_call(node: ast.AST) -> bool:
            """Whether *node* calls the one model-call door."""
            return (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "make_call")

        for node in ast.walk(tree):
            if not _is_make_call(node):
                continue
            calls_found += 1
            walker: ast.AST | None = parents.get(id(node))
            while walker is not None:
                assert not isinstance(walker, (ast.With, ast.AsyncWith)), (
                    f"{path.name}: the model call sits inside a `with`"
                    " block — a session may be open around it")
                walker = parents.get(id(walker))
    assert calls_found >= 1, "no handler module calls the model door"

    # --- the runtime proof ------------------------------------------
    frozen = _frozen(datetime.datetime(2026, 12, 16, 13, 0, 0,
                                       tzinfo=datetime.UTC))
    monkeypatch.setattr(queue, "clock", lambda: frozen)
    session_id = uuid.uuid4()
    turn = _extraction_turn(session_id)

    open_sessions = {"count": 0}
    import app.jobs.handlers.extract_turn as handler_module
    import app.llm.calls as calls_module

    real_session_factory = handler_module.SessionLocal

    class _CountingSession:
        """One real session, counted while it exists."""

        def __init__(self, real: object) -> None:
            """Wrap *real* and raise the open count."""
            self._real = real
            open_sessions["count"] += 1

        def __enter__(self) -> object:
            """Enter the real session's context."""
            return self._real.__enter__()  # type: ignore[attr-defined]

        def __exit__(self, *exc: object) -> object:
            """Exit the real session's context and lower the count."""
            try:
                return self._real.__exit__(*exc)  # type: ignore[attr-defined]
            finally:
                open_sessions["count"] -= 1

    def _counting_factory() -> _CountingSession:
        """Build one counted session around the real factory."""
        return _CountingSession(real_session_factory())

    def _assert_no_session_open(purpose: object, rendered: str) -> None:
        """The provider call's guard: no session may be open now."""
        assert open_sessions["count"] == 0, (
            "the model was called with a database session open")

    with _extraction_world(tmp_path) as world:
        _install_turn_loader(monkeypatch, {
            (world.organisation_id, world.project_id): turn})
        output = ExtractionOutput(
            candidates=(ExtractedCandidate(
                slot_id="core_functions", priority="must",
                statement="A verified candidate.",
                inferred=False,
                evidence=ExtractedQuote(
                    message_id="m-1",
                    quote="must let the front desk reserve a room in"
                          " under a minute")),),
            updates=(), contradictions=(), clarifications=())
        _script_extraction(
            monkeypatch, output, on_call=_assert_no_session_open)
        monkeypatch.setattr(
            handler_module, "SessionLocal", _counting_factory)
        monkeypatch.setattr(
            calls_module, "SessionLocal", _counting_factory)
        _offer_turn(world, session_id, turn=1)
        result = queue.drain_once("extract.turn", holder="drainer-s2")
        assert result.succeeded == 1, (
            "the handler failed under the open-session guard")
        assert open_sessions["count"] == 0


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# Review round 1: the renderer's single pass, and the guards that had
# no test of their own
# --------------------------------------------------------------------------


def test_render_extraction_prompt_substitutes_in_one_pass() -> None:
    """The renderer substitutes every placeholder in one pass.

    A stored statement, or a client message, may itself contain a
    placeholder's exact text: the client only has to say it and the
    model only has to keep it. One pass over the template means
    inserted text is never rescanned, so a statement carrying
    ``{{TURN}}`` cannot swallow the turn block and echo the client's
    words outside the untrusted-data delimiters.
    """
    from app.discovery.extraction.prompt import (
        ExistingRequirement,
        render_extraction_prompt,
    )
    from app.discovery.extraction.turn import TurnInput, TurnMessage
    from app.discovery.framework import v1

    template = "A\n{{FRAMEWORK}}\nB\n{{REQUIREMENTS}}\nC\n{{TURN}}\nD"
    turn = TurnInput(
        session_id=str(uuid.uuid4()), framework_version="v1",
        messages=(TurnMessage(
            id="m-1", role="client", text="Plain client words"),))
    for placeholder in ("{{FRAMEWORK}}", "{{REQUIREMENTS}}", "{{TURN}}"):
        statement = f"The client said {placeholder} in a statement."
        rendered = render_extraction_prompt(
            template, turn, v1.FRAMEWORK_V1,
            (ExistingRequirement(
                requirement_id=str(uuid.uuid4()),
                slot_id="core_functions", statement=statement),))
        assert rendered.count(
            "<<<UNTRUSTED CLIENT TURN BEGIN>>>") == 1, (
            f"a statement containing {placeholder} had the turn block"
            " substituted into it")
        assert rendered.count(
            "<<<UNTRUSTED CLIENT TURN END>>>") == 1
        # the statement itself survives verbatim, placeholder and all
        assert statement in rendered


def test_quote_stores_the_messages_own_text(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A whitespace-differing quote is stored as the message's own span.

    The model may return the quote with different whitespace than the
    message carries; what lands in the evidence row is the message's
    own text for the matched span, so the stored quote is a byte-exact
    substring of the message and a later check needs no normalising
    (invariant 3).
    """
    from app.discovery.extraction.schema import (
        ExtractedCandidate,
        ExtractedQuote,
        ExtractionOutput,
    )
    from app.discovery.extraction.turn import TurnInput, TurnMessage
    from app.jobs import queue
    from app.models import Requirement, RequirementEvidence

    frozen = _frozen(datetime.datetime(2026, 12, 16, 15, 0, 0,
                                       tzinfo=datetime.UTC))
    monkeypatch.setattr(queue, "clock", lambda: frozen)
    session_id = uuid.uuid4()
    message_text = ("The client said the report must\nbe exported"
                    " nightly, with  two spaces here.")
    turn = TurnInput(
        session_id=str(session_id), framework_version="v1",
        messages=(TurnMessage(id="m-1", role="client",
                              text=message_text),))
    with _extraction_world(tmp_path) as world:
        _install_turn_loader(monkeypatch, {
            (world.organisation_id, world.project_id): turn})
        _script_extraction(monkeypatch, ExtractionOutput(
            candidates=(ExtractedCandidate(
                slot_id="core_functions", priority="must",
                statement="The report is exported nightly.",
                inferred=False,
                evidence=ExtractedQuote(
                    message_id="m-1",
                    quote="the report must be exported nightly, with"
                          " two spaces here")),),
            updates=(), contradictions=(), clarifications=()))
        _offer_turn(world, session_id, turn=1)
        result = queue.drain_once("extract.turn", holder="drainer-s2")
        assert result.succeeded == 1, result
        evidence = _rows_for(world, RequirementEvidence)
        assert len(evidence) == 1
        # the stored span is the message's own text: byte-exact inside
        # it, and not the model's spacing — the span carries the
        # message's newline and its doubled space, and it stops where
        # the quote's content stops, before the message's full stop
        assert evidence[0].quote in message_text
        assert evidence[0].quote == "the report must\nbe exported" \
            " nightly, with  two spaces here"
        assert evidence[0].quote != (
            "the report must be exported nightly, with two spaces here")
        assert _rows_for(world, Requirement)[0].status == "derived"


def test_update_on_a_settled_requirement_adds_evidence_only(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An update never touches a status a job may not move.

    Two guards, each proven: a verified quote arriving for a
    requirement the client has already settled adds its evidence and
    nothing else (the rules refuse the lift when the read saw a
    settled status); and when the status is settled *between* the
    handler's read and its write — the model call sits between them —
    the write re-checks the row's live status and lifts nothing.
    """
    from app.core import database
    from app.discovery.extraction.schema import (
        ExtractedQuote,
        ExtractedUpdate,
        ExtractionOutput,
    )
    from app.jobs import queue
    from app.models import Requirement, RequirementEvidence

    frozen = _frozen(datetime.datetime(2026, 12, 16, 16, 0, 0,
                                       tzinfo=datetime.UTC))
    monkeypatch.setattr(queue, "clock", lambda: frozen)
    session_id = uuid.uuid4()
    turn = _extraction_turn(session_id)
    with _extraction_world(tmp_path) as world:
        _install_turn_loader(monkeypatch, {
            (world.organisation_id, world.project_id): turn})
        settled_id = _seed_requirement(
            world, "current_systems", "confirmed",
            "A requirement the client has settled.")
        _script_extraction(monkeypatch, ExtractionOutput(
            candidates=(),
            updates=(ExtractedUpdate(
                requirement_id=str(settled_id),
                evidence=ExtractedQuote(
                    message_id="m-1",
                    quote="we can answer a dispute months later")),),
            contradictions=(), clarifications=()))
        _offer_turn(world, session_id, turn=1)
        result = queue.drain_once("extract.turn", holder="drainer-s2")
        assert result.succeeded == 1, result
        with database.SessionLocal() as session:
            settled = session.get(Requirement, settled_id)
            assert settled is not None
            assert settled.status == "confirmed", (
                "a job moved a requirement a person had settled")
        evidence = [row for row in
                    _rows_for(world, RequirementEvidence)
                    if row.requirement_id == settled_id]
        assert len(evidence) == 1, "the verified evidence was not stored"

        # the second guard: the requirement is settled between the
        # read and the write, in the middle of the model call — the
        # only moment a person's confirmation can land between the
        # handler's two transactions
        raced_id = _seed_requirement(
            world, "automation_processes", "proposed",
            "A requirement still proposed when the handler read it.")

        def _settle_during_the_call(purpose: object, rendered: str) -> None:
            """Settle the requirement while the model is answering."""
            with database.SessionLocal() as session:
                row = session.get(Requirement, raced_id)
                assert row is not None
                row.status = "confirmed"
                session.commit()

        _script_extraction(
            monkeypatch,
            ExtractionOutput(
                candidates=(),
                updates=(ExtractedUpdate(
                    requirement_id=str(raced_id),
                    evidence=ExtractedQuote(
                        message_id="m-1",
                        quote="we can answer a dispute months later")),),
                contradictions=(), clarifications=()),
            on_call=_settle_during_the_call)
        _offer_turn(world, session_id, turn=2)
        result = queue.drain_once("extract.turn", holder="drainer-s2")
        assert result.succeeded == 1, result
        with database.SessionLocal() as session:
            raced = session.get(Requirement, raced_id)
            assert raced is not None
            assert raced.status == "confirmed", (
                "the write lifted a requirement a person settled between"
                " the read and the write")
        raced_evidence = [row for row in
                          _rows_for(world, RequirementEvidence)
                          if row.requirement_id == raced_id]
        assert len(raced_evidence) == 1, "the verified evidence was not stored"


def test_api_process_holds_the_registered_kind(
        tmp_path: Path) -> None:
    """A fresh interpreter importing only ``app.main`` holds the kind.

    The worker subprocess proof covers ``python -m app.worker``; this
    covers the API process the same way — a new interpreter, no test
    bootstrap, importing the application's entry module alone.
    """
    import os as _os

    env = {
        **_os.environ,
        "PORTAL_ENV": "test",
        "PYTHONPATH": str(BACKEND),
    }
    env.pop("PORTAL_TEST_DATABASE_URL", None)
    program = (
        "import app.main;"
        " from app.jobs.registry import kinds;"
        " assert 'extract.turn' in kinds(), kinds()"
    )
    completed = subprocess.run(
        [sys.executable, "-c", program],
        cwd=str(BACKEND), env=env, capture_output=True, text=True,
        timeout=60)
    assert completed.returncode == 0, (
        f"the API process holds no registered kind: {completed.stderr}")


# The worker process holds the registered kind (the brief's correction 6)
# --------------------------------------------------------------------------


def test_extract_turn_registered_in_worker_process(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``python -m app.worker`` registers ``extract.turn`` before claiming.

    A real worker process, started against a throwaway database that
    holds one offered turn job, claims it: the attempt counter moves,
    which only a process that holds the registered kind can do — an
    unregistered kind is drained by nothing. The handler raises
    ``ModuleNotFoundError`` while WO-14's loader does not exist; the
    queue contains the failure and retries, which is exactly the
    designed behaviour, and SIGTERM ends the process cleanly.
    """
    from app.core import database
    from app.jobs import queue
    from app.jobs.handlers.extract_turn import EXTRACT_TURN_KIND
    from app.models import Base

    # The queue's real clock stamps the offer: the worker subprocess
    # runs on the same real clock, so the job is due the moment it is
    # offered — a frozen clock here would stamp a run_at the worker's
    # own clock has not reached yet.
    monkeypatch.setattr(
        queue, "clock", lambda: datetime.datetime.now(datetime.UTC))

    worker_url = f"sqlite:///{tmp_path / 'wo13_s2_worker.db'}"
    database.configure_database(worker_url)
    try:
        Base.metadata.create_all(database.get_engine())
        world = _seed_world()
        try:
            session_id = uuid.uuid4()
            job_id = queue.offer(
                kind=EXTRACT_TURN_KIND,
                job_key=f"turn:{session_id}:1",
                organisation_id=world.organisation_id,
                project_id=world.project_id,
                payload={"session_id": str(session_id), "turn": 1})
            import os as _os

            from app.models import Job as JobModel

            env = {
                **_os.environ,
                "PORTAL_ENV": "test",
                "PORTAL_DATABASE_URL": worker_url,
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
                claimed = False
                deadline = time.monotonic() + 60.0
                while time.monotonic() < deadline:
                    with database.SessionLocal() as session:
                        attempts = session.execute(
                            select(JobModel.attempts).where(
                                JobModel.id == job_id)).scalar()
                        session.rollback()
                    if attempts is None:
                        break
                    if attempts >= 1:
                        claimed = True
                        break
                    if process.poll() is not None:
                        break
                    time.sleep(0.2)
                assert claimed, (
                    "the worker never claimed the offered turn job: the"
                    " kind was not registered in the worker process")
                process.send_signal(signal.SIGTERM)
                try:
                    process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()
                    raise AssertionError(
                        "the worker ignored SIGTERM") from None
                assert process.returncode == 0, process.returncode
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate()
        finally:
            _purge_world(world)
    finally:
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)
