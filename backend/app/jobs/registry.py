"""The handler registry: one place where a job kind exists (WO-13 S1).

A job kind is registered here, by name, with its handler and its
maximum attempts — the one place a kind exists. Nothing is registered
by S1 beyond the test kinds its tests add: each production kind
(``extract.turn`` and its siblings) arrives with the order that owns
it, registering itself through this module.

``offer`` refuses an unknown kind when the job is offered, not when it
is claimed — a typo in a kind name fails at the enqueueing call site,
where the caller can see it, never as a job that sits on the queue
forever.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from app.jobs.queue import ClaimedJob


class JobHandler(Protocol):
    """The contract every registered handler satisfies.

    A handler receives the claimed job and runs outside any open
    database transaction; it opens its own sessions as it needs them,
    scoped by the organisation and project on the job. It must be
    idempotent by job key: the lease can expire while a handler runs,
    and another drainer may then run the same job again.
    """

    def __call__(self, job: ClaimedJob) -> None:
        """Run one claimed job.

        Args:
            job: The claimed job, with no transaction open.
        """


#: What a kind's name may carry: letters, digits, dots, underscores and
#: hyphens, 1 to 100 characters — the shapes ``ARCHITECTURE.md`` §8
#: names (``extract.turn``) and nothing that could smugge a delimiter.
_KIND_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,100}$")

#: The ceiling on a kind's attempt budget: a job that has not succeeded
#: in twenty-one attempts (one try plus twenty retries) is a job whose
#: failure is not transient, and a budget above that is a mistake.
_MAX_MAX_ATTEMPTS = 20


class UnknownJobKind(KeyError):
    """Raised when a kind name matches no registered handler."""


@dataclass(frozen=True)
class JobSpec:
    """One registered kind: its name, its handler, its attempt budget.

    Attributes:
        kind: The kind's registered name.
        handler: The callable that runs one claimed job of this kind.
        max_attempts: The attempt budget, including the first try.
    """

    kind: str
    handler: JobHandler
    max_attempts: int


_REGISTRY: dict[str, JobSpec] = {}
# Registration can happen at import time from any thread (a worker, the
# API process, a test): the dictionary is guarded so two registrations
# of one name never interleave.
_REGISTRY_LOCK = threading.Lock()


def register(
        kind: str, handler: JobHandler, *, max_attempts: int) -> JobSpec:
    """Register one job kind, refusing a duplicate or a bad name.

    Args:
        kind: The kind's name; letters, digits, dots, underscores and
            hyphens only.
        handler: The callable that runs one claimed job of this kind.
        max_attempts: The attempt budget including the first try; at
            least 1 and at most 20.

    Returns:
        The registered spec.

    Raises:
        ValueError: When the name is not a kind name, when the budget
            is out of range, or when the kind is already registered —
            a duplicate is a wiring mistake, not a redefinition.
    """
    if not _KIND_PATTERN.fullmatch(kind):
        raise ValueError(
            f"job kind {kind!r} is not a kind name: letters, digits,"
            " dots, underscores and hyphens, 1-100 characters")
    if not 1 <= max_attempts <= _MAX_MAX_ATTEMPTS:
        raise ValueError(
            f"job kind {kind!r}: max_attempts must be 1 to"
            f" {_MAX_MAX_ATTEMPTS}, got {max_attempts}")
    spec = JobSpec(kind=kind, handler=handler, max_attempts=max_attempts)
    with _REGISTRY_LOCK:
        if kind in _REGISTRY:
            raise ValueError(
                f"job kind {kind!r} is already registered: one kind,"
                " one handler — replace it deliberately, in the owning"
                " order")
        _REGISTRY[kind] = spec
    return spec


def unregister(kind: str) -> None:
    """Remove one job kind from the registry.

    For tests, which register throwaway kinds and must leave the
    registry as they found it, and for an owning order that replaces
    its handler wholesale. Production code registers at import time and
    never unregisters.

    Args:
        kind: The registered name.

    Raises:
        UnknownJobKind: When the kind is not registered.
    """
    with _REGISTRY_LOCK:
        if kind not in _REGISTRY:
            raise UnknownJobKind(kind)
        del _REGISTRY[kind]


def spec(kind: str) -> JobSpec:
    """Return one registered kind's spec.

    Args:
        kind: The registered name.

    Returns:
        The spec: handler and attempt budget.

    Raises:
        UnknownJobKind: When no handler is registered under the name.
    """
    with _REGISTRY_LOCK:
        try:
            return _REGISTRY[kind]
        except KeyError:
            raise UnknownJobKind(
                f"no handler is registered for job kind {kind!r}"
            ) from None


def kinds() -> tuple[str, ...]:
    """Return every registered kind's name, in registration order.

    Returns:
        The names, oldest registration first.
    """
    with _REGISTRY_LOCK:
        return tuple(_REGISTRY)


def drain_targets() -> tuple[JobSpec, ...]:
    """Return every registered spec for one drainer pass.

    Returns:
        The specs in registration order.
    """
    with _REGISTRY_LOCK:
        return tuple(_REGISTRY.values())
