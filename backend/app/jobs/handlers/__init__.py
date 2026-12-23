"""The production job kinds, registered at import (WO-13 S2).

Importing this package registers every production kind with the
handler registry, so a process that drains — the API, whose lifespan
starts the drainer thread, and ``python -m app.worker`` — holds the
kind before any job is claimed. Nothing unregisters: production kinds
are wiring, not configuration.

Each handler module owns its kind's name, attempt budget and loader
seams, and registers itself through :mod:`app.jobs.registry` at
import. A test that needs a throwaway kind registers its own under
its own name.
"""

from __future__ import annotations

from app.jobs.handlers import extract_turn, scan_document

__all__ = ["extract_turn", "scan_document"]
