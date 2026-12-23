"""The scan handler: the only writer of ``clean`` (WO-16 AC-4, AC-6).

One job per document, offered by the upload route with the job key
``scan:{document_id}`` and therefore exactly-once per document (the
queue's key idempotency). The handler reads the row on the service
path scoped by the job's organisation and project, reads the
quarantined bytes through the storage seam, and asks the scanner
port for a verdict.

Only a ``clean`` verdict promotes: the object moves from the
``quarantine/`` prefix to ``clean/`` and the row's status and key
change with it. The promotion is written to converge across
interruptions — the verdict commits first, the move second, the
status and key third — so a retry that finds a recorded clean
verdict on a quarantined row finishes the promotion without
scanning again, and a retry that finds the destination object
already moved skips the move. An ``infected`` verdict rejects (the
object stays quarantined, the matched rule recorded); an ``error``
verdict fails the document for an operator; ``unknown`` changes
nothing but the verdict columns, and a second run of it changes
nothing more — nothing but a clean verdict has ever promoted a
document, and nothing here ever will.

A storage outage propagates: the job fails, the queue retries with
back-off inside the attempt budget, and the row is consistent at
every moment it can be observed (quarantined with its quarantine
key, or clean with its clean key — never one status on the other
key).
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.documents import scanning
from app.integrations import storage as storage_seam
from app.integrations.storage import StorageError
from app.jobs import registry
from app.models import Document
from app.models.documents import VERDICTS

logger = logging.getLogger(__name__)

#: The registered kind (``ARCHITECTURE.md`` §8).
SCAN_KIND = "scan.document"

#: The attempt budget: enough to ride out a storage outage across
#: the queue's back-off curve.
SCAN_MAX_ATTEMPTS = 5

#: The quarantine and clean prefixes of the storage layout.
_QUARANTINE_PREFIX = "quarantine/"
_CLEAN_PREFIX = "clean/"


def _clean_key(quarantine_key: str) -> str:
    """Return the key a promotion moves a quarantine key to.

    Args:
        quarantine_key: The row's storage key, under the quarantine
            prefix.

    Returns:
        The same path under the clean prefix.
    """
    return _CLEAN_PREFIX + quarantine_key[len(_QUARANTINE_PREFIX):]


def handle_scan_document(job: object) -> None:
    """Scan one document and apply its verdict (the registered kind).

    Args:
        job: The claimed job; its key carries the document id.

    Raises:
        StorageError: When Storage cannot be read or moved — the
            queue's retry, not a verdict.
        ValueError: When the job's key names no document id.
    """
    job_key = getattr(job, "job_key", "")
    if not isinstance(job_key, str) or not job_key.startswith("scan:"):
        raise ValueError("the scan job key names no document id")
    document_id = uuid.UUID(job_key[len("scan:"):])
    organisation_id = job.organisation_id
    project_id = job.project_id

    with SessionLocal() as session:
        row = session.scalars(
            select(Document).where(
                Document.organisation_id == organisation_id,
                Document.project_id == project_id,
                Document.id == document_id,
            )
        ).first()
        if row is None:
            # the document is gone; the job's work is done
            return
        if row.status == "clean" or (
                row.status in ("rejected", "failed")
                and row.scan_verdict is not None):
            # terminal, fully written: nothing to do
            return
        if row.scan_verdict == "clean" and row.status == "quarantined":
            # a promotion interrupted between its steps: finish it,
            # without scanning again
            _promote(session, row)
            return
        if row.status != "quarantined":
            return

        settings = get_settings()
        client = storage_seam.get_storage()
        data = client.read(
            settings.storage_bucket, row.storage_key)
        outcome = scanning.get_scanner().scan(data)
        if outcome.verdict not in VERDICTS:
            raise ValueError("the scanner returned an unknown verdict")
        row.scan_verdict = outcome.verdict
        row.scan_engines = list(outcome.engines)
        row.scan_signature_versions = list(outcome.signature_versions)
        row.scan_matched_rule = outcome.matched_rule
        row.scanned_at = scanning.scanned_now()
        # the verdict commits before the promotion is attempted, so
        # an outage during the move leaves a recorded clean verdict
        # the retry converges on instead of rescanning
        session.commit()
        if outcome.verdict == "clean":
            _promote(session, row)
        elif outcome.verdict == "infected":
            row.status = "rejected"
            session.commit()
        elif outcome.verdict == "error":
            row.status = "failed"
            session.commit()
        # "unknown": the verdict columns alone; the document stays
        # quarantined, and a re-run that says unknown again changes
        # nothing further
        logger.info(
            "document scanned: verdict=%s engines=%d",
            outcome.verdict, len(outcome.engines))


def _promote(session: Session, row: Document) -> None:
    """Move the object to clean and write the row's new state.

    The convergence order: the destination is checked (a retry whose
    move already landed skips it), the move happens, then the status
    and key commit — so every interruption leaves a state the retry
    completes.

    Args:
        session: The service session, one transaction.
        row: The quarantined row with a clean verdict recorded.

    Raises:
        StorageError: When Storage cannot be checked or moved — the
            queue's retry, never a half-written row.
    """
    settings = get_settings()
    client = storage_seam.get_storage()
    destination = _clean_key(row.storage_key)
    try:
        client.read(settings.storage_bucket, destination)
    except StorageError:
        # the destination is not there (or cannot be checked): move
        client.move(
            settings.storage_bucket, row.storage_key, destination)
    row.status = "clean"
    row.storage_key = destination
    session.commit()


# The kind is registered at import: a process that drains — the API's
# drainer thread, the foreground worker, a test's drain_once — holds
# it before any job is claimed, and `offer` refuses typos at the call
# site instead of queueing a job no handler can run.
registry.register(
    SCAN_KIND, handle_scan_document, max_attempts=SCAN_MAX_ATTEMPTS)
