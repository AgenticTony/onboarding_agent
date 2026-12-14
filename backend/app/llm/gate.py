"""The process-wide concurrency gate for model calls (WO-12 AC-5).

A bounded number of calls run at once, and a fixed number of the gate's
seats are reserved for the interactive purposes — the ones a client
sits waiting on (``interview_reply`` and ``followup_generation``, per
the order) — so a wall of batch work can never push a live interview
to the back of a queue. A batch purpose may occupy at most
``max_in_flight - reserved_interactive`` seats, and never a seat that
would push the total past the cap: an interactive caller may lawfully
hold every seat, and the cap is what the gate exists to hold. An
interactive purpose may occupy any seat. The reservation is structural
rather than a priority queue: a reserved seat cannot be taken by batch
work in the first place, so an interactive call finds it free without
preempting anyone and without the starvation a priority scheme can
cause.

A caller that cannot take a seat within the configured wait budget
fails with the typed :class:`LLMGateTimeoutError` instead of blocking
forever: a request thread that waits without bound is a denial of
service the caller can cause itself.

Thread safety: a single lock guards the counters and the condition the
waiters block on. The seat is released on every path — success,
refusal, malformed output, timeout, budget exhaustion, and an exception
in the caller's own code — because acquisition happens through a
context manager whose ``finally`` does the release.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from app.llm.client import LLMGateTimeoutError
from app.llm.purposes import Purpose

#: The purposes a client waits on: they hold the reserved seats.
INTERACTIVE_PURPOSES: frozenset[Purpose] = frozenset({
    Purpose.INTERVIEW_REPLY,
    Purpose.FOLLOWUP_GENERATION,
})


class CallGate:
    """A thread-safe cap on concurrent model calls, with reserved seats.

    Attributes:
        max_in_flight: The total number of seats.
        reserved_interactive: How many of them batch work may not take.
        wait_seconds: How long a caller waits for a seat before the
            typed timeout.
    """

    def __init__(
        self, *, max_in_flight: int, reserved_interactive: int,
        wait_seconds: float,
    ) -> None:
        """Build one gate.

        Args:
            max_in_flight: The total seat count; at least one.
            reserved_interactive: Seats batch work may never take;
                strictly below ``max_in_flight``, so batch work keeps
                capacity.
            wait_seconds: The wait budget for one acquisition.

        Raises:
            ValueError: When the reservation leaves no batch capacity,
                or the totals are not positive — the same refusal the
                settings validator makes, held here so a hand-built
                gate cannot bypass it.
        """
        if max_in_flight < 1:
            raise ValueError("max_in_flight must be at least one")
        if not 0 <= reserved_interactive < max_in_flight:
            raise ValueError(
                "reserved_interactive must be at least zero and below"
                " max_in_flight: reserving every seat would starve every"
                " batch call"
            )
        if wait_seconds < 0:
            raise ValueError("wait_seconds must not be negative")
        self.max_in_flight = max_in_flight
        self.reserved_interactive = reserved_interactive
        self.wait_seconds = wait_seconds
        self._lock = threading.Lock()
        self._seat_free = threading.Condition(self._lock)
        self._total = 0
        self._batch = 0

    def in_flight(self) -> int:
        """Return how many calls hold seats right now.

        Returns:
            The total across interactive and batch purposes.
        """
        with self._lock:
            return self._total

    @contextmanager
    def slot(self, purpose: Purpose) -> Iterator[None]:
        """Hold one seat for a call for *purpose*, on every path.

        Args:
            purpose: The purpose the call is made for; the interactive
                purposes may take a reserved seat, batch purposes may
                not.

        Yields:
            Nothing: the block runs while the seat is held.

        Raises:
            LLMGateTimeoutError: When no seat becomes free within the
                gate's wait budget.
        """
        interactive = self._acquire(purpose)
        try:
            yield
        finally:
            self._release(interactive)

    def _acquire(self, purpose: Purpose) -> bool:
        """Take one seat, waiting until one wait-budget deadline for it.

        The wait budget is a deadline, not a per-wait timeout: it is
        computed once when the caller starts waiting, and every wake —
        a release, or a notify that changed nothing for this caller —
        waits only for the time left. A seat churning every few
        milliseconds therefore cannot stretch a 0.2 s budget into
        seconds of waiting.

        Args:
            purpose: The purpose the seat is for.

        Returns:
            Whether the seat was taken for an interactive purpose — the
            kind the release must return.

        Raises:
            LLMGateTimeoutError: When the wait deadline passes without a
                seat for this caller.
        """
        interactive = purpose in INTERACTIVE_PURPOSES
        batch_limit = self.max_in_flight - self.reserved_interactive
        deadline = time.monotonic() + self.wait_seconds
        with self._seat_free:
            while True:
                # a batch caller is blocked by its own limit OR by the
                # cap: interactive callers may lawfully hold every
                # seat, and admitting batch work past the cap would
                # break the cap the gate exists to hold
                blocked = self._total >= self.max_in_flight or (
                    not interactive and self._batch >= batch_limit)
                if not blocked:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._seat_free.wait(
                        timeout=remaining):
                    raise LLMGateTimeoutError(
                        "the model call gate could not offer a seat in"
                        f" time: {self.max_in_flight} calls in flight,"
                        f" waited {self.wait_seconds}s"
                    )
            self._total += 1
            if not interactive:
                self._batch += 1
            return interactive

    def _release(self, interactive: bool) -> None:
        """Return one seat and wake every waiter.

        Args:
            interactive: Whether the seat was taken for an interactive
                purpose, as :meth:`_acquire` reported it.
        """
        with self._seat_free:
            self._total -= 1
            if not interactive:
                self._batch -= 1
            self._seat_free.notify_all()
