"""The turn-extraction engine: what survives a model's answer (WO-13 S2).

The package holds the pure half of turn extraction: the typed seam a
turn arrives through (:mod:`.turn`), the structured output schema the
model answers with (:mod:`.schema`), the prompt renderer that wraps
what the client said as untrusted data (:mod:`.prompt`), and the rules
that validate every item against the source and assign its status
(:mod:`.rules`). The impure half — sessions, the model call, the
writes — lives in the job handler under ``app/jobs/handlers/``, which
calls into this package and decides nothing itself.

Nothing here imports a database, a provider or the web layer: the
handler passes the turn and the project's records in, and receives a
plan of writes and a count of drops out.
"""

from __future__ import annotations

from app.discovery.extraction.rules import (
    ExtractionPlan,
    PlannedEvidence,
    PlannedFinding,
    PlannedQuestion,
    PlannedRequirement,
    PlannedUpdate,
    plan_extraction,
)
from app.discovery.extraction.schema import (
    ExtractedCandidate,
    ExtractedClarification,
    ExtractedContradiction,
    ExtractedQuote,
    ExtractedUpdate,
    ExtractionOutput,
)
from app.discovery.extraction.turn import TurnInput, TurnMessage

__all__ = [
    "ExtractedCandidate",
    "ExtractedClarification",
    "ExtractedContradiction",
    "ExtractedQuote",
    "ExtractedUpdate",
    "ExtractionOutput",
    "ExtractionPlan",
    "PlannedEvidence",
    "PlannedFinding",
    "PlannedQuestion",
    "PlannedRequirement",
    "PlannedUpdate",
    "TurnInput",
    "TurnMessage",
    "plan_extraction",
]
