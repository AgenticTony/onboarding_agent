"""The scanning port: verdicts in, engines later (WO-16 AC-4/AC-6).

This package is the one WO-17 owns and fills in (its scope is
``backend/app/documents/scanning/**``). WO-17's engines — the two
always-on scanner services of ADR-014 — plug into the port defined
here: the verdict vocabulary, the outcome a scan returns, and the
seam the scan job reads the scanner through. The default
implementation answers ``unknown`` with no engines, because the one
behaviour this order must guarantee is that an unscanned — or
unscannable — document stays in quarantine: the default never guesses
``clean``, so a deployment without engines cannot accidentally
promote a document.

A verdict of ``unknown`` is not a failure: the job completes and the
document stays quarantined, visible for a re-run once engines exist.
``error`` is an engine failure, and the document is marked
``failed`` for an operator. Only ``clean`` promotes (the scan job
alone writes it), and ``infected`` rejects.
"""

from __future__ import annotations

import dataclasses
import datetime
from typing import Protocol

from app.models.base import utcnow

#: The closed verdict vocabulary (``app.models.documents.VERDICTS``).
CLEAN = "clean"
INFECTED = "infected"
UNKNOWN = "unknown"
ERROR = "error"


@dataclasses.dataclass(frozen=True)
class ScanOutcome:
    """What one scan concluded about one document's bytes.

    Attributes:
        verdict: One of ``clean``, ``infected``, ``unknown`` or
            ``error``.
        engines: The engines that produced the verdict, by name —
            recorded on the row as the verdict's evidence.
        signature_versions: Those engines' signature database
            versions, in the same order.
        matched_rule: The rule an ``infected`` verdict matched, or
            ``None``. Free-text from the engine, but engine output,
            never client input.
    """

    verdict: str
    engines: tuple[str, ...] = ()
    signature_versions: tuple[str, ...] = ()
    matched_rule: str | None = None


class Scanner(Protocol):
    """The port WO-17's engines implement."""

    def scan(self, data: bytes) -> ScanOutcome:
        """Return one verdict about *data*.

        Args:
            data: The document's whole content, quarantined bytes
                read on the service path.
        """
        ...


class NoEngineScanner:
    """The default: no engines, so no verdict but ``unknown``.

    Keeps a deployment without scanner engines honest: every
    document stays in quarantine until engines are configured, and
    nothing here can ever say ``clean``.
    """

    def scan(self, data: bytes) -> ScanOutcome:
        """Return the ``unknown`` verdict, having examined nothing.

        Args:
            data: The document's bytes; deliberately unread — with
                no engine there is nothing to read them.
        """
        del data
        return ScanOutcome(verdict=UNKNOWN)


def get_scanner() -> Scanner:
    """Return the process's scanner.

    The seam the scan job calls and the tests stub. WO-17 replaces
    the body with the real engine client; until then the no-engine
    default holds every document in quarantine.

    Returns:
        The scanner to scan with.
    """
    return NoEngineScanner()


def scanned_now() -> datetime.datetime:
    """Return the moment a scan completed.

    Returns:
        The current aware UTC time, the same clock the models use.
    """
    return utcnow()
