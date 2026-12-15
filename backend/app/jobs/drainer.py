"""The drainer: one loop, three ways to run it (WO-13 S1).

``Drainer.run`` is the loop: one :func:`drain_all_registered` pass,
then — when the pass claimed nothing — a wait on the stop event for
the poll interval, so an idle drainer costs one wake-up per interval
and a shutdown is answered immediately, not after a sleep. The same
loop runs three ways (AC-2):

- **Thread** (``PORTAL_JOBS_DRAINER=thread``): the application's
  lifespan starts one daemon thread inside the API process and stops
  it at shutdown — the stop event is set, the thread finishes the job
  it is in (the handler call runs to completion and its outcome is
  recorded), and the lifespan joins it with a timeout.
- **Off** (the default): no thread at all, which is what tests and CI
  run; tests drive :func:`drain_once` directly and never depend on
  thread timing.
- **Foreground** (``python -m app.worker``): the loop runs on the
  worker's main thread, and SIGINT/SIGTERM set the stop event — see
  ``app/worker.py``.

What happens to a job in flight at shutdown: nothing is cancelled. The
current handler call is allowed to finish and its outcome is recorded;
no new claim is taken after the stop event is set. If the join times
out anyway — a handler wedged past every timeout — the daemon thread
is left to die with the process, and recovery is the lease's: the job
stays ``running`` until its lease expires, then another drainer claims
it, which is safe because handlers are idempotent by job key. A final
attempt that died with its holder is parked dead by the next pass's
expired-lease sweep.
"""

from __future__ import annotations

import logging
import threading

from app.jobs import queue
from app.jobs.queue import default_holder

logger = logging.getLogger(__name__)

#: How long an idle pass waits on the stop event before looking again.
POLL_SECONDS = 1.0

#: How long shutdown waits for the drainer thread to finish the job it
#: is in before giving up on the join.
JOIN_TIMEOUT_SECONDS = 30.0


class Drainer:
    """The drainer's loop, runnable on any thread (or the main one).

    Attributes:
        poll_seconds: The idle wait between passes.
        holder: This drainer's identity, stamped on every claim.
    """

    def __init__(self, *, poll_seconds: float = POLL_SECONDS) -> None:
        """Prepare one drainer; nothing runs until :meth:`run`.

        Args:
            poll_seconds: The idle wait between passes, seconds.
        """
        self.poll_seconds = poll_seconds
        self.holder = default_holder()

    def run_once(
            self, *, stop: threading.Event | None = None) -> int:
        """Run one pass over every registered kind.

        Args:
            stop: The loop's stop event, handed to the pass: a set
                event ends it before the next claim.

        Returns:
            How many jobs the pass claimed.
        """
        return queue.drain_all_registered(
            holder=self.holder, stop=stop)

    def run(self, stop: threading.Event) -> None:
        """Drain until *stop* is set; the loop the three ways share.

        Args:
            stop: The stop event; a set event finishes the pass's
                current job and exits without claiming another.
        """
        while not stop.is_set():
            try:
                claimed = self.run_once(stop=stop)
            except Exception as error:
                # run_once already contains database errors per kind;
                # anything else here must not kill the loop silently.
                logger.warning(
                    "drain pass raised: class=%s",
                    type(error).__name__)
                claimed = 0
            if claimed == 0:
                stop.wait(self.poll_seconds)


class DrainerThread:
    """The drainer loop on one daemon thread, started and stopped.

    Attributes:
        stop_event: The event the loop waits on and shutdown sets.
        poll_seconds: The idle wait between passes.
    """

    def __init__(self, *, poll_seconds: float = POLL_SECONDS) -> None:
        """Prepare one drainer thread; nothing runs until :meth:`start`.

        Args:
            poll_seconds: The idle wait between passes, seconds.
        """
        self._drainer = Drainer(poll_seconds=poll_seconds)
        self.stop_event = threading.Event()
        self.poll_seconds = poll_seconds
        self._thread: threading.Thread | None = None

    @property
    def alive(self) -> bool:
        """Return whether the drainer thread is running.

        A drainer that never started is not alive; a stopped one is
        not alive either.
        """
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """Start the drainer thread; refuse a second start.

        Raises:
            RuntimeError: When this drainer thread already runs.
        """
        if self._thread is not None:
            raise RuntimeError("this drainer thread already started")
        self._thread = threading.Thread(
            target=self._drainer.run, args=(self.stop_event,),
            name="portal-jobs-drainer", daemon=True)
        self._thread.start()

    def stop(
            self, *, timeout: float = JOIN_TIMEOUT_SECONDS) -> bool:
        """Stop the drainer thread and join it.

        The stop event is set first: the loop finishes the job it is
        in and exits without claiming another. The join waits *timeout*
        seconds; a wedged handler is left to the lease's recovery, not
        to a cancelled thread.

        Args:
            timeout: How long to wait for the join.

        Returns:
            True when the thread joined within the timeout; False
            when it is still in flight.
        """
        self.stop_event.set()
        if self._thread is None:
            return True
        self._thread.join(timeout=timeout)
        return not self._thread.is_alive()
