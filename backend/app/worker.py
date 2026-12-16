"""The foreground drainer: ``python -m app.worker`` (WO-13 S1).

The third way the drainer runs (AC-2): as its own process, in the
foreground, beside the API — useful when the deployment wants the
queue off the request process, and the shape Render's worker or a
systemd unit would run. It shares the application's settings guard
(``get_settings`` refuses an unknown ``PORTAL_*`` variable before
anything starts) and the application's logging, runs the same
:class:`~app.jobs.drainer.Drainer` loop the in-process thread runs,
and ignores the drainer setting: this process *is* the drainer.

Shutdown is the signals: SIGINT and SIGTERM set the loop's stop event,
the job in flight finishes and its outcome is recorded, no new claim
is taken, and the process exits 0. There is no grace mechanism: a
handler that never returns keeps the worker in the foreground until
the platform ends the process, and the lease recovers the job — it
stays leased until it expires and another drainer, or this one
restarted, claims it, which is safe because handlers are idempotent
by job key.

Usage::

    cd backend && python -m app.worker
"""

from __future__ import annotations

import logging
import signal
import sys
import threading

logger = logging.getLogger(__name__)


def main(argv: list[str] | None = None) -> int:
    """Run the drainer in the foreground until SIGINT or SIGTERM.

    Args:
        argv: The command line; unused, accepted for convention.

    Returns:
        0 on a clean shutdown, 1 when a signal arrives before the loop
        could even start.
    """
    del argv  # no arguments: the worker's configuration is the settings
    from app.core.config import get_settings
    from app.core.logging import configure_logging
    from app.jobs import handlers as job_handlers  # noqa: F401  registers the production job kinds (WO-13)
    from app.jobs.drainer import Drainer

    # Every process that loads settings is guarded — application,
    # workers, CLIs — and the worker is no exception (ADR-026).
    get_settings()
    configure_logging()

    drainer = Drainer()
    stop = threading.Event()

    def _stop(signum: int, frame: object) -> None:
        """Set the loop's stop event; the signal's work is done."""
        del signum, frame
        stop.set()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    if stop.is_set():
        logger.warning("worker: stop signalled before the loop started")
        return 1

    logger.info(
        "worker: drainer starting in the foreground (holder=%s)",
        drainer.holder)
    try:
        drainer.run(stop)
    finally:
        logger.info("worker: drainer stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
